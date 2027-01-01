"""The proofing box: taking down what its node sends, and reading it back.

Three things arrive (see `app/routes/box.py`): the air and probe
temperatures every half minute, a photograph every five minutes, and
nothing else. This keeps them, thins them, and turns them into what the
jar's page draws: how far each starter has risen since it was fed, and how
warm it was.

How much is kept:

- **Readings** go into memory every time (`box_live`, for the heater and the
  ice bath) and into the notebook once every five minutes. Half a minute is
  how often a heater needs to know; nobody needs a year of it.
- **Frames** are files under the data directory (`Settings.box_dir`). Every
  frame is kept for three days, then one an hour for thirty days, then none:
  at five minutes a frame the camera fills a gigabyte in a few weeks. What
  each frame *said* (`RiseReading`) is a few numbers and is kept for good.
  A frame kept for the training set (`BoxFrame.kept`, see
  `services/rise_dataset.py`) is never thinned.
  Frames are not part of an export, for the same reason.

A jar's level only means something once the jar has a box drawn round it on
the frame (`JarRoi`, from the `/box` page). After that each new frame is
matched to the one the boxes were drawn on (`services/box_track.py`): the
boxes follow a nudged camera and a jar put back a little off, and a frame
where the box does not look normal (`BoxFrame.unusual`) is read for nothing.
"""

from __future__ import annotations

import io
import json
import math
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import BoxFrame, BoxReading, Feeding, Jar, JarRoi, Probe, ProbeReading, RiseReading
from app.services import box_track, rise_vision
from app.services.box_live import live

#: One reading in this long is written down; the rest are only held live.
KEEP_EVERY = timedelta(minutes=5)
#: Frames: all of them for this long, then one an hour for this long.
KEEP_ALL_FRAMES = timedelta(days=3)
KEEP_HOURLY_FRAMES = timedelta(days=30)
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PROBES = 16
#: A reading the reader was this unsure of is not used as a baseline.
MIN_CONFIDENCE = 0.3
#: An ice bath: the probe must sit within this of freezing, and hold this
#: still over this long, before its offset is believed.
ICE_WINDOW = timedelta(minutes=3)
ICE_SAMPLES = 4
ICE_SPREAD_C = 0.25
ICE_NEAR_C = 3.0

_ROM = re.compile(r"^[0-9a-f]{16}$")


class BoxError(ValueError):
    """Not something the box can take, or do."""


def _number(value: Any, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and low <= value <= high else None


# --- readings -----------------------------------------------------------------


def record_reading(session: Session, payload: Any, now: datetime) -> BoxReading | None:
    """Take one report from the node. Always held live; written down if the
    last one written is five minutes old. Returns the row if it was kept."""
    if not isinstance(payload, dict):
        raise BoxError("The body must be one JSON object.")
    air = rh = None
    if payload.get("air_c") is not None:
        air = _number(payload["air_c"], -20, 60)
        if air is None:
            raise BoxError('"air_c" must be a temperature in Celsius.')
    if payload.get("rh") is not None:
        rh = _number(payload["rh"], 0, 100)
        if rh is None:
            raise BoxError('"rh" must be a percentage.')
    raw_probes = payload.get("probes") or {}
    if not isinstance(raw_probes, dict) or len(raw_probes) > MAX_PROBES:
        raise BoxError('"probes" must map up to sixteen probe addresses to temperatures.')
    probes: dict[str, float] = {}
    for rom, value in raw_probes.items():
        celsius = _number(value, -40, 125)
        if not isinstance(rom, str) or not _ROM.match(rom.lower()) or celsius is None:
            raise BoxError("A probe is sixteen hex digits and a temperature in Celsius.")
        probes[rom.lower()] = celsius
    device = payload.get("device")
    device = device[:64] if isinstance(device, str) and device.strip() else None
    if air is None and rh is None and not probes:
        raise BoxError("There is no reading in that.")

    known = {p.rom: p for p in session.scalars(select(Probe))}
    for rom in probes:
        if rom not in known:
            # First seen: it gets a name a person can change.
            known[rom] = Probe(rom=rom, label=f"Probe {len(known) + 1}")
            session.add(known[rom])
    session.flush()
    live.record(now, air_c=air, rh_pct=rh, probes=probes, device=device)

    last = session.scalar(select(BoxReading.taken_at).order_by(BoxReading.taken_at.desc()).limit(1))
    if last is not None and now - last < KEEP_EVERY:
        session.commit()  # a probe seen for the first time is still worth keeping
        return None
    reading = BoxReading(taken_at=now, device=device, air_c=air, rh_pct=rh)
    reading.probes = [ProbeReading(probe_id=known[rom].id, celsius=c) for rom, c in probes.items()]
    session.add(reading)
    session.commit()
    return reading


def probes(session: Session) -> list[Probe]:
    return list(session.scalars(select(Probe).where(Probe.archived.is_(False)).order_by(Probe.id)))


# --- the ice bath -------------------------------------------------------------


@dataclass(frozen=True)
class IceBath:
    """What a probe is reading now, and whether that is fit to calibrate on."""

    raw_c: float | None     # the mean of its recent readings, uncorrected
    samples: int
    steady: bool
    near_freezing: bool

    @property
    def ready(self) -> bool:
        return self.steady and self.near_freezing

    @property
    def offset_c(self) -> float | None:
        """What would be added to this probe from now on: ice is 0 °C."""
        return round(-self.raw_c, 3) if self.raw_c is not None and self.ready else None


def ice_bath(probe: Probe, now: datetime) -> IceBath:
    recent = live.recent(probe.rom, now, ICE_WINDOW)
    if not recent:
        return IceBath(None, 0, False, False)
    values = [s.value for s in recent]
    mean = sum(values) / len(values)
    steady = len(values) >= ICE_SAMPLES and max(values) - min(values) <= ICE_SPREAD_C
    return IceBath(round(mean, 3), len(values), steady, abs(mean) <= ICE_NEAR_C)


def calibrate(session: Session, probe: Probe, now: datetime) -> float:
    """Set the probe's offset from the ice bath it is sitting in. Raises
    BoxError if it is not sitting steadily in one."""
    bath = ice_bath(probe, now)
    if bath.raw_c is None:
        raise BoxError("That probe is not reporting.")
    if not bath.near_freezing:
        raise BoxError("That probe is not in ice: it reads too far from freezing.")
    if not bath.steady:
        raise BoxError("That probe has not settled yet. Give it a few minutes in the ice.")
    probe.offset_c = bath.offset_c or 0.0
    probe.calibrated_at = now
    session.commit()
    return probe.offset_c


def clear_calibration(session: Session, probe: Probe) -> None:
    probe.offset_c, probe.calibrated_at = 0.0, None
    session.commit()


# --- frames -------------------------------------------------------------------


def frame_file(frame: BoxFrame) -> Path:
    base = get_settings().box_dir.resolve()
    path = (base / frame.path).resolve()
    if base not in path.parents:
        raise BoxError("That frame is not in the box's folder.")
    return path


def take_photo(
    session: Session, data: bytes, now: datetime, device: str | None = None
) -> tuple[BoxFrame, list[RiseReading]] | None:
    """A photograph from the box. It is kept and read (`store_frame`), unless
    the camera is being aimed (`box_live.aim`): then one comes every few
    seconds with hands in it, and it is only shown. None when not kept."""
    from app.services import box_live

    if data[:2] == b"\xff\xd8" and len(data) <= MAX_IMAGE_BYTES:
        box_live.view.put(data, now)
    if box_live.aim.on(now):
        return None
    return store_frame(session, data, now, device)


def store_frame(
    session: Session, data: bytes, now: datetime, device: str | None = None
) -> tuple[BoxFrame, list[RiseReading]]:
    """Keep one photograph and read every jar's level off it."""
    if not data:
        raise BoxError("There is no image in that.")
    if len(data) > MAX_IMAGE_BYTES:
        raise BoxError("That image is too large.")
    try:
        with Image.open(io.BytesIO(data)) as probe_image:
            probe_image.verify()
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as exc:  # noqa: BLE001 - Pillow raises many things for a bad file
        raise BoxError("That is not an image this can read.") from exc
    if image.format != "JPEG":
        raise BoxError("The box sends JPEG.")

    relative = f"{now:%Y%m%d}/{now:%H%M%S}.jpg"
    target = get_settings().box_dir / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    frame = BoxFrame(
        taken_at=now, device=(device or None), path=relative,
        width=image.size[0], height=image.size[1],
    )
    from app.services import rise_dataset  # it reads this module

    seen = _look(session, image, before=now)
    swap = _swap_to_follow(session, seen)
    settled = None if swap else _settled_after_feed(session, image, seen, now)
    if swap:
        seen = box_track.Look(boxes=_relabelled(seen.boxes, swap), score=0.0, busy=0.0, followed=swap)
    elif settled is not None:
        seen, camera = settled
    rise_dataset.stamp_frame(session, frame, seen.boxes)
    _mark(frame, seen)
    session.add(frame)
    session.flush()
    if swap:
        _follow(session, frame, seen.boxes, now)
    elif settled is not None:
        from app.services import tubes  # it reads this module

        tubes.follow_reference(session, frame, camera)
        _follow(session, frame, seen.boxes, now)
    readings = [] if frame.unusual else _read_jars(session, frame, image, seen.boxes)
    _read_tubes(session, frame, image, seen)
    session.commit()
    prune_frames(session, now)
    return frame, readings


# --- following the jars ----------------------------------------------------------

#: Matching images of the frames boxes were drawn on, by file and time. Small.
_REFERENCES: dict[str, Image.Image] = {}


def _reference(session: Session, frame_id: int | None) -> Image.Image | None:
    if frame_id is None:
        return None
    frame = session.get(BoxFrame, frame_id)
    if frame is None:
        return None
    try:
        path = frame_file(frame)
    except BoxError:
        return None
    try:
        key = f"{path}:{frame.id}:{path.stat().st_mtime_ns}"
    except OSError:
        return None
    if key not in _REFERENCES:
        try:
            with Image.open(path) as picture:
                if len(_REFERENCES) > 8:
                    _REFERENCES.clear()
                _REFERENCES[key] = box_track.small(picture)
        except OSError:
            return None
    return _REFERENCES.get(key)


def drawn_boxes(session: Session) -> tuple[dict[int, tuple[float, float, float, float]], int | None]:
    """The live jars' boxes as drawn, and the frame most of them were drawn on."""
    live_jars = {j.id for j in session.scalars(select(Jar).where(Jar.archived.is_(False)))}
    drawn = {r.jar_id: (r.x, r.y, r.w, r.h) for r in rois(session).values() if r.jar_id in live_jars}
    on = [r.frame_id for r in rois(session).values() if r.jar_id in live_jars and r.frame_id is not None]
    return drawn, (max(set(on), key=on.count) if on else None)


def _last_camera(session: Session, before: datetime) -> tuple[float, float]:
    frame = session.scalars(
        select(BoxFrame).where(BoxFrame.taken_at < before, BoxFrame.track_json.is_not(None))
        .order_by(BoxFrame.taken_at.desc()).limit(1)
    ).first()
    try:
        camera = json.loads(frame.track_json)["camera"] if frame else None
        return (float(camera[0]), float(camera[1])) if camera else (0.0, 0.0)
    except (ValueError, TypeError, KeyError, IndexError):
        return (0.0, 0.0)


def _look(session: Session, image: Image.Image, before: datetime) -> box_track.Look:
    from app.services import tubes  # it reads this module's frames

    drawn, on = drawn_boxes(session)
    return box_track.look(
        image, drawn, _reference(session, on), _last_camera(session, before), _colours(session, drawn),
        ignore=tubes.places(session),
    )


def _read_tubes(session: Session, frame: BoxFrame, image: Image.Image, seen: box_track.Look) -> None:
    """The sample tubes, off a photograph the jars were read from. One that
    is not normal says nothing about them either: a hand in the box is not
    a tube taken out."""
    from app.services import tubes

    if not frame.unusual:
        tubes.read_frame(session, frame, image, seen.camera)


def _colours(session: Session, drawn: dict) -> dict[int, str | None]:
    """Each boxed jar's own colour, to check the right jar is in its box."""
    return {jar.id: jar.cap_color for jar in session.scalars(select(Jar).where(Jar.id.in_(list(drawn))))}


#: A swap is followed when this many photographs in a row show the same one.
SWAP_SEEN = 2


def _swap_to_follow(session: Session, seen: box_track.Look) -> dict[int, int] | None:
    """Jars that changed places, when the photograph before showed the same
    swap: one photograph alone may be a hand in the box."""
    if seen.unusual != box_track.MISPLACED:
        return None
    drawn, _ = drawn_boxes(session)
    swap = box_track.swap_of(seen.misplaced, _colours(session, drawn), seen.bands)
    if not swap or not all(place in seen.boxes for place in swap):
        return None
    before = list(session.scalars(select(BoxFrame).order_by(BoxFrame.taken_at.desc()).limit(SWAP_SEEN - 1)))
    if len(before) < SWAP_SEEN - 1:
        return None
    for frame in before:
        if frame.unusual != box_track.MISPLACED or not frame.track_json:
            return None
        try:
            earlier = {int(k): int(v) for k, v in (json.loads(frame.track_json).get("misplaced") or {}).items()}
        except (ValueError, TypeError, AttributeError):
            return None
        if earlier != seen.misplaced:
            return None
    return swap


#: A view left out since a feed is taken as the new normal up to this long
#: after the feed, and from this many photographs running that show it.
SETTLE_WITHIN = timedelta(hours=12)
SETTLE_GAP = timedelta(minutes=12)
#: Three, because two is how long a jar is out while the next one is fed: on
#: three of the five feeds of 28 to 31 Dec 2026 two photographs running
#: showed the same view with a jar on the counter, and never three.
SETTLE_SEEN = 3


def _settled_after_feed(
    session: Session, image: Image.Image, seen: box_track.Look, now: datetime,
) -> tuple[box_track.Look, tuple[float, float]] | None:
    """The view after a feed, once it has stopped changing: the new normal.

    A feed puts the jars back a little off and moves what hangs round them,
    so the view may never again match the photograph the boxes were drawn
    on (31 Dec 2026: 29.6 against a limit of 26, every photograph left out
    and no jar read until the boxes were drawn again by hand). Nobody is to
    be asked that (Scott, 2026-12-30: "Make it automatic"). So a photograph
    left out as moved or busy is taken as the normal one, and as the one
    later photographs are matched to, when

    - the view was last normal no later than `HANDLED` after a feed of a
      jar in the box, and no feed is under way at the station;
    - the photographs before it, `SETTLE_SEEN` with this one, were left out
      too, were taken since that feed and show the same view
      (`box_track.still`): nothing is still in hand;
    - a jar stands in a box (one reads a level), and no jar's colour shows
      under another jar's box.

    The boxes stay where they stood on the last normal photograph. Returns
    what this photograph is then, and how far the camera stood on that last
    normal one, for the tubes' boxes to follow."""
    from app.services import station  # the station knows nothing of the box

    if seen.unusual not in (box_track.MOVED, box_track.BUSY_REASON) or station.current() is not None:
        return None
    drawn, _ = drawn_boxes(session)
    if not drawn:
        return None
    fed = session.scalar(
        select(Feeding.fed_at).where(Feeding.jar_id.in_(list(drawn)), Feeding.fed_at <= now)
        .order_by(Feeding.fed_at.desc()).limit(1)
    )
    if fed is None or now - fed > SETTLE_WITHIN:
        return None
    normal = session.scalars(
        select(BoxFrame).where(BoxFrame.taken_at < now, BoxFrame.unusual.is_(None))
        .order_by(BoxFrame.taken_at.desc()).limit(1)
    ).first()
    if normal is None or normal.taken_at > fed + HANDLED:
        return None  # it was normal well after the feed: this is something else
    earlier = list(session.scalars(
        select(BoxFrame).where(BoxFrame.taken_at < now).order_by(BoxFrame.taken_at.desc()).limit(SETTLE_SEEN - 1)
    ))
    if len(earlier) < SETTLE_SEEN - 1:
        return None
    this, after = box_track.small(image), now
    for before in earlier:
        if (
            before.taken_at < fed or after - before.taken_at > SETTLE_GAP or before.unusual_by == "baker"
            or before.unusual not in (box_track.MOVED, box_track.BUSY_REASON)
        ):
            return None
        try:
            with Image.open(frame_file(before)) as picture:
                if not box_track.still(box_track.small(picture), this):
                    return None
        except (OSError, BoxError):
            return None
        after = before.taken_at
    try:
        camera = tuple(float(v) for v in json.loads(normal.track_json or "{}").get("camera") or (0.0, 0.0))
    except (ValueError, TypeError):
        camera = (0.0, 0.0)
    boxes = {}
    for jar_id, roi in drawn.items():
        moved = box_track._moved(roi, camera)  # noqa: SLF001 - the tracker's own way of moving a box
        boxes[jar_id] = moved if moved is not None else roi
    standing = box_track.bands(image, boxes, _colours(session, drawn))
    if box_track.misplaced(standing):
        return None  # jars in each other's places: that is the swap's to follow
    read = [rise_vision.read_level(image, roi) for roi in boxes.values()]
    if not any(level is not None and level.confidence >= MIN_CONFIDENCE for level in read):
        return None  # the jars are not back
    return box_track.Look(boxes=boxes, score=0.0, busy=0.0, bands=standing, settled=True), camera


def _relabelled(boxes: dict, swap: dict[int, int]) -> dict:
    out = dict(boxes)
    for place, jar_id in swap.items():
        out[jar_id] = boxes[place]
    return out


def _follow(session: Session, frame: BoxFrame, boxes: dict, now: datetime) -> None:
    """The jars changed places: each jar's box is where it stands now, on
    this photograph, which later ones are matched to."""
    for roi in rois(session).values():
        if roi.jar_id in boxes:
            roi.x, roi.y, roi.w, roi.h = boxes[roi.jar_id]
            roi.updated_at, roi.frame_id = now, frame.id


def followed_swap(session: Session) -> tuple[BoxFrame, dict[int, int]] | None:
    """The swap the boxes as they stand followed, and the photograph it was
    seen on, if they were last set by following one."""
    _, on = drawn_boxes(session)
    frame = session.get(BoxFrame, on) if on is not None else None
    if frame is None or not frame.track_json:
        return None
    try:
        swap = {int(k): int(v) for k, v in (json.loads(frame.track_json).get("followed") or {}).items()}
    except (ValueError, TypeError, AttributeError):
        return None
    return (frame, swap) if swap else None


def _mark(frame: BoxFrame, seen: box_track.Look) -> None:
    if frame.unusual_by == "baker":
        return  # the baker has said; the app does not say otherwise
    frame.unusual = seen.unusual
    frame.unusual_by = "auto" if seen.unusual else None
    frame.track_json = json.dumps(seen.track())


def set_unusual(session: Session, frame: BoxFrame, unusual: bool) -> None:
    """The baker says this frame was, or was not, the box as normal."""
    frame.unusual = box_track.BAKER if unusual else None
    frame.unusual_by = "baker"
    session.execute(delete(RiseReading).where(RiseReading.frame_id == frame.id))
    if not unusual:
        from app.services import rise_dataset  # it reads this module

        try:
            image = Image.open(frame_file(frame))
            image.load()
            _read_jars(session, frame, image, rise_dataset.frame_rois(frame))
        except (OSError, BoxError):
            pass
    session.commit()
    if not unusual and frame.id == getattr(latest_frame(session), "id", None):
        from app.services import tubes

        tubes.reread_latest(session)  # it was read for nothing while it was left out


def take_as_drawn(session: Session, frame: BoxFrame, now: datetime) -> int:
    """"The box is like this now": the boxes as this frame found them become
    the drawn ones, and this frame what later ones are matched to."""
    from app.services import rise_dataset  # it reads this module

    boxes = rise_dataset.frame_rois(frame)
    current = rois(session)
    for jar_id, (x, y, w, h) in boxes.items():
        roi = current.get(jar_id)
        if roi is not None:
            roi.x, roi.y, roi.w, roi.h, roi.updated_at, roi.frame_id = x, y, w, h, now, frame.id
    frame.unusual = None
    frame.unusual_by = None
    session.commit()
    reread_latest(session)
    return len(boxes)


# --- checking old frames again --------------------------------------------------------

_recheck_lock = threading.Lock()
recheck_state: dict[str, Any] = {"running": False, "done": 0, "total": 0, "left_out": 0}


def recheck(session: Session, since: datetime | None = None) -> dict[str, int]:
    """Go through the kept frames taken since the boxes were drawn and say
    again which were normal, reading the normal ones again. A frame the
    baker has spoken for, and the boxes of a labelled frame, are left as
    they are: a label is a level in the box it was given in."""
    from app.models import RiseLabel
    from app.services import rise_dataset  # it reads this module

    drawn, on = drawn_boxes(session)
    reference = _reference(session, on)
    colours = _colours(session, drawn)
    from app.services import tubes

    tube_places = tubes.places(session)
    start = since
    if start is None and on is not None:
        ref_frame = session.get(BoxFrame, on)
        start = ref_frame.taken_at if ref_frame else None
    query = select(BoxFrame).where(BoxFrame.kept.is_(True)).order_by(BoxFrame.taken_at)
    if start is not None:
        query = query.where(BoxFrame.taken_at >= start)
    frames = list(session.scalars(query))
    labelled = {f for (f,) in session.execute(select(RiseLabel.frame_id))}
    recheck_state.update(done=0, total=len(frames), left_out=0)
    camera = (0.0, 0.0)
    for frame in frames:
        try:
            with Image.open(frame_file(frame)) as picture:
                picture.load()
                seen = box_track.look(picture, drawn, reference, camera, colours, ignore=tube_places)
                if seen.unusual != box_track.DARK and seen.score is not None and seen.score <= box_track.CAMERA_OK:
                    camera = seen.camera
                if frame.id not in labelled:
                    frame.rois_json = rise_dataset.rois_json_of(seen.boxes)
                _mark(frame, seen)
                session.execute(delete(RiseReading).where(RiseReading.frame_id == frame.id))
                if not frame.unusual:
                    _read_jars(session, frame, picture, rise_dataset.frame_rois(frame))
        except (OSError, BoxError):
            pass
        recheck_state["done"] += 1
        recheck_state["left_out"] += bool(frame.unusual)
        if recheck_state["done"] % 50 == 0:
            session.commit()
    session.commit()
    return {"frames": len(frames), "left_out": recheck_state["left_out"]}


def _recheck_thread() -> None:
    from app.db import get_sessionmaker

    try:
        with get_sessionmaker()() as session:
            recheck(session)
    finally:
        recheck_state["running"] = False
        _recheck_lock.release()


def spawn(target) -> None:
    threading.Thread(target=target, name="box-recheck", daemon=True).start()


def start_recheck() -> bool:
    """Check the kept frames again in the background. False if already at it."""
    if not _recheck_lock.acquire(blocking=False):
        return False
    recheck_state.update(running=True, done=0, total=0, left_out=0)
    spawn(_recheck_thread)
    return True


def _read_jars(
    session: Session, frame: BoxFrame, image: Image.Image, boxes: dict[int, tuple[float, float, float, float]],
) -> list[RiseReading]:
    readings = []
    live_jars = {j.id for j in session.scalars(select(Jar).where(Jar.archived.is_(False)))}
    for jar_id, roi in boxes.items():
        if jar_id not in live_jars:
            continue
        level = rise_vision.read_level(image, roi)
        if level is None:
            continue
        reading = RiseReading(
            jar_id=jar_id, frame_id=frame.id, taken_at=frame.taken_at,
            level=level.level, confidence=level.confidence, band=level.band,
        )
        session.add(reading)
        readings.append(reading)
    return readings


def reread_latest(session: Session) -> list[RiseReading]:
    """A jar's box was just drawn or moved: read the newest frame again, so
    the page shows at once where the level is taken to be."""
    frame = latest_frame(session)
    if frame is None:
        return []
    try:
        image = Image.open(frame_file(frame))
        image.load()
    except (OSError, BoxError):
        return []
    session.execute(delete(RiseReading).where(RiseReading.frame_id == frame.id))
    from app.services import rise_dataset  # it reads this module

    seen = _look(session, image, before=frame.taken_at)
    rise_dataset.restamp(session, frame, seen.boxes)  # read with the new boxes, so it records them
    frame.unusual_by = None  # the boxes were just drawn on it: it is the normal
    _mark(frame, seen)
    readings = [] if frame.unusual else _read_jars(session, frame, image, seen.boxes)
    session.commit()
    # A photograph left out as it came, and normal now that the boxes are
    # drawn on it, was never read for the tubes: they are read with the jars.
    from app.services import tubes

    tubes.reread_latest(session)
    return readings


def latest_frame(session: Session) -> BoxFrame | None:
    return session.scalars(select(BoxFrame).order_by(BoxFrame.taken_at.desc()).limit(1)).first()


def prune_frames(session: Session, now: datetime) -> int:
    """Thin the frames as they age. Returns how many were let go."""
    gone = 0
    kept_hours: set[str] = set()
    old = session.scalars(
        select(BoxFrame)
        .where(BoxFrame.taken_at < now - KEEP_ALL_FRAMES, BoxFrame.kept.is_(False))
        .order_by(BoxFrame.taken_at)
    )
    for frame in list(old):
        hour = f"{frame.taken_at:%Y%m%d%H}"
        if now - frame.taken_at <= KEEP_HOURLY_FRAMES and hour not in kept_hours:
            kept_hours.add(hour)
            continue
        try:
            frame_file(frame).unlink(missing_ok=True)
        except (OSError, BoxError):
            pass
        for reading in session.scalars(select(RiseReading).where(RiseReading.frame_id == frame.id)):
            reading.frame_id = None  # what it said is kept; the picture is not
        session.delete(frame)
        gone += 1
    if gone:
        session.commit()
    return gone


# --- where the jars are -------------------------------------------------------


def rois(session: Session) -> dict[int, JarRoi]:
    return {roi.jar_id: roi for roi in session.scalars(select(JarRoi))}


def set_roi(session: Session, jar: Jar, x: float, y: float, w: float, h: float, now: datetime) -> JarRoi:
    """Say where `jar` is in the frame: the inside of it, as fractions."""
    values = [x, y, w, h]
    if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        raise BoxError("A box is four numbers.")
    if not (0 <= x < 1 and 0 <= y < 1 and w >= 0.02 and h >= 0.05 and x + w <= 1.0001 and y + h <= 1.0001):
        raise BoxError("Draw the box inside the picture, round the inside of the jar.")
    roi = rois(session).get(jar.id)
    latest = latest_frame(session)
    on = latest.id if latest is not None else None  # the page draws on the newest frame
    # Whether this makes the newest frame the one later frames are matched to.
    moved_on = latest is not None and any(other.frame_id != on for other in rois(session).values())
    if roi is None:
        roi = JarRoi(jar_id=jar.id, x=x, y=y, w=w, h=h, updated_at=now, frame_id=on)
        session.add(roi)
    else:
        roi.x, roi.y, roi.w, roi.h, roi.updated_at, roi.frame_id = x, y, w, h, now, on
    if latest is not None:
        # Every jar's box is now as it stands on this frame: what it showed is
        # what later frames are matched to.
        from app.services import rise_dataset, tubes  # they read this module

        if moved_on:
            tubes.follow_reference(session, latest)
        boxes = rise_dataset.frame_rois(latest)
        for other in rois(session).values():
            if other.jar_id != jar.id and other.frame_id != on:
                other.x, other.y, other.w, other.h = boxes.get(other.jar_id, (other.x, other.y, other.w, other.h))
                other.frame_id = on
    session.commit()
    reread_latest(session)
    return roi


def clear_roi(session: Session, jar: Jar) -> None:
    session.execute(delete(JarRoi).where(JarRoi.jar_id == jar.id))
    session.commit()


# --- what the jar's page draws ---------------------------------------------------


@dataclass(frozen=True)
class RisePoint:
    at: datetime
    rise_pct: float
    confidence: float


#: Fed starter is all still in the jar, so it cannot stand lower than it was
#: fed. A level this far under the lowest seen so far is not a fall: some was
#: taken out, or something stands in front of the jar.
TAKEN_OUT = 0.8
#: The first level after a feed is the smear the feed left on the glass, not
#: the starter, when the starter later proves to stand this far under it...
SMEARED = 1.1
#: ...and it is still the smear until the level read moves by this much.
MOVED_OFF = 0.02
#: Jars are still being handled this long after the first photograph since a
#: feed. A level left behind for good within it was never the starter: it was
#: the jar's empty place, or a hand.
SETTLING = timedelta(hours=1)
#: The level a jar was fed at is known once this many photographs running
#: agree on it to within `STEADY` of the jar, or the baker has marked it.
#: Until then the jar may be on the counter, half back in its place, or behind
#: a hand, and whatever is read is not what it rose from (Old Rye, 28 Dec
#: 2026: photographed 37 s after its feed with the jar on the scale, its
#: empty place read 0.108, the starter was at 0.339, and it "rose" 213%).
SETTLED_AFTER = 3
STEADY = 0.03


@dataclass(frozen=True)
class RiseSince:
    """One feed's rise, read as a whole (`_one_rise`)."""

    points: list[RisePoint]
    #: Since when the jar has held less than it was fed, if it does now.
    low_since: datetime | None = None
    #: The level the rise is measured from, and the photograph it was read on.
    floor: float | None = None
    floor_frame: int | None = None
    #: Fed, photographed, and the level it was fed at not yet known
    #: (`_settled`): there is no rise to show, and no zero either.
    settling: bool = False


@dataclass(frozen=True)
class Level:
    """A reading with the baker's corrections in it (`_corrected`). The row
    itself always keeps what the reader said."""

    taken_at: datetime
    level: float
    confidence: float
    frame_id: int | None
    #: The baker put this one where it is.
    marked: bool = False


#: Starter moves slowly between two photographs. Levels further apart than
#: this, and staying so, are the reader having taken something else for its top.
JUMP = 0.08


def _corrected(
    readings: list, marked: dict[int, float], *, jump: float = JUMP, low: float = 0.0, high: float = 1.0,
) -> list[Level]:
    """The readings after one feed, put right by the levels the baker marked.

    A reader that is off is off the same way until it lets go of what it
    mistook for the top. So a mark moves the readings round it too, by as much
    as it moved its own, back and on to where the reader jumps; between two
    marks the correction goes evenly from one to the other.

    A tube's readings are put right the same way (`tubes.levels`), on their
    own scale: `jump`, `low` and `high` are in the readings' units."""
    stretches: list[list[RiseReading]] = [[]]
    alone: list[list[RiseReading]] = []
    for i, reading in enumerate(readings):
        stretch = stretches[-1]
        if stretch and all(abs(r.level - stretch[-1].level) > jump for r in readings[i: i + 3]):
            stretches.append([reading])
        elif stretch and abs(reading.level - stretch[-1].level) > jump:
            alone.append([reading])  # one misread: a mark on it is about it only
        else:
            stretch.append(reading)
    levels = []
    for stretch in stretches + alone:
        known = [(r.taken_at, marked[r.frame_id] - r.level) for r in stretch if r.frame_id in marked]
        for r in stretch:
            off = 0.0
            if known:
                before = max((k for k in known if k[0] <= r.taken_at), default=known[0])
                after = min((k for k in known if k[0] >= r.taken_at), default=known[-1])
                share = (r.taken_at - before[0]) / (after[0] - before[0]) if after[0] > before[0] else 0.0
                off = before[1] + (after[1] - before[1]) * min(max(share, 0.0), 1.0)
            levels.append(Level(
                r.taken_at, min(max(r.level + off, low), high),
                1.0 if r.frame_id in marked else r.confidence, r.frame_id, r.frame_id in marked,
            ))
    return sorted(levels, key=lambda one: one.taken_at)


def _settled(readings: list[RiseReading] | list[Level]) -> int | None:
    """Which reading the fed level starts at, or None while it is not known.

    Two things are never the starter in the hour after a feed's first
    photograph. A level left behind by a jump: starter does not move `JUMP`
    of the jar between two photographs, so what stood before the jump was the
    jar's empty place, a hand or a smear, whether it read low or high. One
    photograph that jumps and comes straight back is a misread and ends
    nothing. And a level nothing has agreed with yet."""
    start, was = 0, readings[0].level
    for i in range(1, len(readings)):
        if readings[i].taken_at - readings[0].taken_at >= SETTLING:
            break
        level = readings[i].level
        if abs(level - was) <= JUMP:
            was = level
        elif i + 1 == len(readings) or abs(readings[i + 1].level - level) <= STEADY:
            start, was = i, level  # it stays there (or nothing says otherwise yet)
    for i in range(start, len(readings)):
        if getattr(readings[i], "marked", False):
            return i
        run = [r.level for r in readings[i: i + SETTLED_AFTER]]
        if len(run) == SETTLED_AFTER and max(run) - min(run) <= STEADY:
            return i
    # Never steady in a whole hour is a restless reader, not a jar in hand.
    return start if readings[-1].taken_at - readings[start].taken_at >= SETTLING else None


def _one_rise(readings: list[RiseReading] | list[Level]) -> RiseSince:
    """The rise after one feed, from its readings in order.

    What it rose from is the lowest the starter has stood since its level
    settled (`_settled`), not the first level read: right after a feed the
    jar is still in hand, and once it is back the wall above the starter is
    smeared, and the smear reads as starter until the starter climbs past it
    or it dries (Old Rye, 23 Dec 2026: "fed at" 0.51 of the jar, really 0.37,
    so every later level came out negative). Nothing here is ever under zero."""
    trusted = [i for i, r in enumerate(readings) if r.confidence >= MIN_CONFIDENCE]
    if not trusted:
        return RiseSince([])
    readings = readings[trusted[0]:]
    begins = _settled(readings)
    if begins is None:
        return RiseSince([], settling=True)
    readings = readings[begins:]
    last = len(readings) - 1
    levels = []
    for i in range(last + 1):  # the middle one of five: one misread is not a level
        reach = min(2, i, last - i)
        near = sorted(r.level for r in readings[i - reach: i + reach + 1])
        levels.append(near[reach])
    floor = first = levels[0]
    held = []
    low: list[RiseReading] = []
    for reading, level in zip(readings, levels, strict=True):
        if level < floor * TAKEN_OUT:
            low.append(reading)
            continue
        low = []
        floor = min(floor, level)
        held.append((reading, level))
    # Three photographs running, or it was one bad one.
    if len(low) >= 3 and low[0].taken_at - readings[0].taken_at < SETTLING:
        # Old Rye, 25 Dec 2026: photographed two minutes after its feed with
        # the jar still on the counter, and the gap read as a jar 0.82 full.
        return _one_rise([r for r in readings if r.taken_at >= low[0].taken_at])
    low_since = low[0].taken_at if len(low) >= 3 else None
    if first > floor * SMEARED:
        clear = next((i for i, (_, level) in enumerate(held) if abs(level - first) > MOVED_OFF), 0)
        held = held[clear:]
    points = []
    for reading, level in held:
        rise = rise_vision.rise_percent(max(level, floor), floor)
        if rise is not None:
            points.append(RisePoint(reading.taken_at, rise, reading.confidence))
    stood = next(reading for reading, level in held if level == floor) if any(v == floor for _, v in held) else None
    return RiseSince(points, low_since, floor, stood.frame_id if stood is not None else None)


def _rises(session: Session, jar: Jar, since: datetime) -> list[RiseSince]:
    """Every feed's rise with anything after `since` in it, oldest first,
    each read from its own feed however long ago that was."""
    return [_one_rise(part) for part in _levels(session, jar, since)]


def feed_rises(session: Session, jar: Jar, since: datetime) -> list[tuple[datetime, RiseSince]]:
    """The same, each beside the time of the feed it followed."""
    return list(zip(_fed(session, jar, since), _rises(session, jar, since), strict=True))


def _fed(session: Session, jar: Jar, since: datetime) -> list[datetime]:
    """The feeds with anything after `since` in them: the last one before
    it, and every one after."""
    fed = [
        at for at in session.scalars(
            select(Feeding.fed_at).where(Feeding.jar_id == jar.id).order_by(Feeding.fed_at)
        )
    ]
    before = [at for at in fed if at <= since]
    return before[-1:] + fed[len(before):]


def _levels(session: Session, jar: Jar, since: datetime) -> list[list[Level]]:
    """The levels after each of those feeds, the baker's marks in them."""
    from app.models import RiseLabel

    fed = _fed(session, jar, since)
    if not fed:
        return []
    readings = session.scalars(
        select(RiseReading)
        .where(RiseReading.jar_id == jar.id, RiseReading.taken_at >= fed[0])
        .order_by(RiseReading.taken_at)
    )
    parts: list[list[RiseReading]] = [[] for _ in fed]
    at = 0
    for reading in readings:
        while at + 1 < len(fed) and fed[at + 1] <= reading.taken_at:
            at += 1
        parts[at].append(reading)
    marked = {
        label.frame_id: label.level for label in session.scalars(
            select(RiseLabel).where(RiseLabel.jar_id == jar.id, RiseLabel.level.is_not(None))
        )
    }
    return [_corrected(part, marked) for part in parts]


@dataclass(frozen=True)
class LevelMark:
    """Where one jar's starter is taken to stand, for drawing on the
    photograph, so that a wrong level is seen and put right there."""

    jar: Jar
    x: float  # the inside of the jar, in the photograph's pixels
    y: float
    w: float
    h: float
    level: float
    #: The level its rise is measured from, and the photograph that shows it.
    fed: float | None
    fed_frame: int | None
    #: Just fed, and that level not known yet: no line for it, and no rise.
    settling: bool = False

    def at(self, level: float) -> float:
        return round(self.y + (1 - level) * self.h, 2)


def level_marks(session: Session, frame: BoxFrame, jars: list[Jar], now: datetime) -> list[LevelMark]:
    """One for each jar read on this photograph."""
    from app.services import rise_dataset  # it imports this module

    boxes = rise_dataset.frame_rois(frame)
    marks = []
    for jar in jars:
        if jar.id not in boxes:
            continue
        parts = _levels(session, jar, now)
        part = parts[-1] if parts else []
        level = next((one.level for one in reversed(part) if one.frame_id == frame.id), None)
        if level is None:
            continue
        rise = _one_rise(part)
        x, y, w, h = boxes[jar.id]
        there = session.get(BoxFrame, rise.floor_frame) if rise.floor_frame is not None else None
        marks.append(LevelMark(
            jar, x * frame.width, y * frame.height, w * frame.width, h * frame.height, level, rise.floor,
            there.id if there is not None and jar.id in rise_dataset.frame_rois(there) else None,
            rise.settling,
        ))
    return marks


def rise_series(session: Session, jar: Jar, since: datetime) -> list[RisePoint]:
    """How far the starter had risen at each frame since `since`, over where
    it stood when it was fed."""
    return [p for rise in _rises(session, jar, since) for p in rise.points if p.at >= since]


def low_since(session: Session, jar: Jar, now: datetime) -> datetime | None:
    """Since when the jar has held less than it was fed, going by the box:
    some was taken out and not written down. None when it does not, or when
    the box has not read it lately."""
    seen = session.scalar(
        select(RiseReading.taken_at).where(RiseReading.jar_id == jar.id)
        .order_by(RiseReading.taken_at.desc()).limit(1)
    )
    if seen is None or now - seen > RISE_FRESH:
        return None
    rises = _rises(session, jar, now)
    return rises[-1].low_since if rises else None


#: Jars that were just fed are out of the box, on their way back, or back a
#: little off, for this long after the last feed. A photograph that does not
#: match in that time is what a feed looks like, not a question for the baker.
HANDLED = timedelta(minutes=30)


def handled(session: Session, now: datetime) -> bool:
    """The jars are in hand: a feed is under way at the station, or a jar the
    box knows was fed within `HANDLED`. The feed is the signal; nobody has to
    be asked whether the view moved."""
    from app.services import station  # the station knows nothing of the box

    if station.current() is not None:
        return True
    known = [roi.jar_id for roi in rois(session).values()]
    if not known:
        return False
    fed = session.scalar(
        select(Feeding.fed_at).where(Feeding.jar_id.in_(known), Feeding.fed_at <= now)
        .order_by(Feeding.fed_at.desc()).limit(1)
    )
    return fed is not None and now - fed <= HANDLED


def expected(session: Session, frame: BoxFrame | None, now: datetime) -> bool:
    """This photograph was left out, by the app, for what a feed does to the
    view (jars out, set back off their places, a hand), while the jars were
    in hand. Not the light off, and never what the baker said."""
    return (
        frame is not None and frame.unusual in (box_track.MOVED, box_track.BUSY_REASON, box_track.MISPLACED)
        and frame.unusual_by != "baker" and handled(session, now)
    )


def settling(session: Session, jar: Jar, now: datetime) -> bool:
    """Just fed, and the level it was fed at not yet known: the pages say so
    in place of a rise. Either the jar has been read since and the readings
    do not agree yet, or it was fed within `HANDLED` and has not been read at
    all. Not a jar the box has merely not read lately; that is "not read"."""
    fed_at = session.scalar(
        select(Feeding.fed_at).where(Feeding.jar_id == jar.id, Feeding.fed_at <= now)
        .order_by(Feeding.fed_at.desc()).limit(1)
    )
    if fed_at is None:
        return False
    seen = session.scalar(
        select(RiseReading.taken_at).where(RiseReading.jar_id == jar.id, RiseReading.taken_at >= fed_at)
        .order_by(RiseReading.taken_at.desc()).limit(1)
    )
    if seen is None:
        return now - fed_at <= HANDLED and jar.id in rois(session)
    if now - seen > RISE_FRESH:
        return False
    rises = _rises(session, jar, now)
    return bool(rises) and rises[-1].settling


#: A level read longer ago than this is not where the starter stands now.
RISE_FRESH = timedelta(minutes=30)
#: This far under its highest since the feed, a starter has fallen back.
FALLEN_BY_PCT = 10.0


@dataclass(frozen=True)
class RiseNow:
    """Where a jar's starter stands, as the box last read it."""

    at: datetime
    rise_pct: float
    peak_pct: float
    peak_at: datetime
    unsure: bool
    #: The rise since the feed as a polyline in a 240 by 52 box, and the
    #: height in it of the level the starter was fed at.
    curve: str = ""
    floor_y: float = 0.0

    @property
    def fallen(self) -> bool:
        return self.peak_pct - self.rise_pct > FALLEN_BY_PCT


def rise_now(session: Session, jar: Jar, now: datetime) -> RiseNow | None:
    """The jar's rise since its last feed, or None when the box has not read
    it lately (out of the box, photographs left out) or has nothing to
    measure from yet."""
    seen = session.scalar(
        select(RiseReading.taken_at).where(RiseReading.jar_id == jar.id)
        .order_by(RiseReading.taken_at.desc()).limit(1)
    )
    if seen is None or now - seen > RISE_FRESH:
        return None
    fed_at = session.scalar(
        select(Feeding.fed_at).where(Feeding.jar_id == jar.id, Feeding.fed_at <= now)
        .order_by(Feeding.fed_at.desc()).limit(1)
    )
    # From the feed itself, however long ago: what it rose from was read then.
    if fed_at is None:
        return None
    rises = _rises(session, jar, fed_at)
    if not rises or rises[-1].low_since is not None:
        return None
    points = rises[-1].points
    if not points or now - points[-1].at > RISE_FRESH:
        return None
    last = points[-1]
    peak = max(points, key=lambda p: p.rise_pct)
    curve, floor_y = _small_curve(points, fed_at)
    return RiseNow(
        at=last.at,
        rise_pct=last.rise_pct,
        peak_pct=peak.rise_pct,
        peak_at=peak.at,
        unsure=last.confidence < MIN_CONFIDENCE,
        curve=curve,
        floor_y=floor_y,
    )


def _small_curve(points: list[RisePoint], fed_at: datetime) -> tuple[str, float]:
    """At most sixty or so marks, each the middle one of its stretch, so one
    misread photograph does not spike it. The last is always there."""
    if len(points) < 3:
        return "", 0.0
    size = max(1, math.ceil(len(points) / 60))
    marks = []
    for i in range(0, len(points), size):
        stretch = sorted(points[i : i + size], key=lambda p: p.rise_pct)
        marks.append((points[min(i + size, len(points)) - 1].at, stretch[len(stretch) // 2].rise_pct))
    marks[-1] = (points[-1].at, points[-1].rise_pct)
    low = min(0.0, *(v for _, v in marks))
    high = max(50.0, *(v for _, v in marks))
    span = max((points[-1].at - fed_at).total_seconds(), 1.0)

    def y(value: float) -> float:
        return round(49 - 46 * (value - low) / (high - low), 1)

    return " ".join(f"{(at - fed_at).total_seconds() / span * 240:.1f},{y(v)}" for at, v in marks), y(0.0)


#: With no photograph for this long the box is drawn as gone quiet.
PHOTO_FRESH = timedelta(minutes=20)


@dataclass(frozen=True)
class Glance:
    """The box as the shelf draws it: its newest photograph and its air."""

    frame: BoxFrame | None
    photo_fresh: bool
    air_c: float | None  # None: nothing is measuring it, and the page says so
    unread: str | None = None  # why the newest photograph gave no levels
    #: The part of the photograph the window shows, in its pixels: the jars
    #: and a little round them, not the walls. x, y, width, height.
    view: tuple[float, float, float, float] | None = None


#: Round the jars' boxes, as a share of the space they take up.
VIEW_MARGIN = 0.05
#: On the box's own page the photograph is the page: this share of the jars'
#: width is kept clear at each side for the gauges, and the view is this much
#: taller than wide, more than any window shows, so the width always fits and
#: the jars' level zone stays in the middle, with room for the cards over it
#: and the chart under it. Past the photograph box/index.html fills in.
WIDE_SIDE, WIDE_TALL = 0.16, 1.3
#: Width over height of the drawn window (partials/box_art.html). The box
#: stays a box: a row of jars is wider than this, so what is over and under
#: them shows too (Scott, 2026-12-25).
VIEW_ASPECT = 4 / 3


def _jars_in(session: Session, frame: BoxFrame) -> tuple[float, float, float, float] | None:
    """Where the jars are in this photograph, left, top, width and height in
    its pixels: their boxes as they were found in it. A jar not found is where
    its box was drawn, moved as the camera did. None with no boxes drawn yet."""
    from app.services import rise_dataset  # it imports this module

    fw, fh = frame.width, frame.height
    drawn = rois(session)
    if not drawn:
        return None
    found = rise_dataset.frame_rois(frame)
    try:
        dx, dy = json.loads(frame.track_json or "{}").get("camera") or (0, 0)
    except ValueError:
        dx, dy = 0, 0
    boxes = [
        found.get(jar_id) or (roi.x + dx, roi.y + dy, roi.w, roi.h)
        for jar_id, roi in drawn.items()
    ]
    left = min(x for x, _, _, _ in boxes) * fw
    top = min(y for _, y, _, _ in boxes) * fh
    width = max(x + w for x, _, w, _ in boxes) * fw - left
    height = max(y + h for _, y, _, h in boxes) * fh - top
    return left, top, width, height


def _view(session: Session, frame: BoxFrame) -> tuple[float, float, float, float]:
    """The part of the photograph the shelf's window shows: the jars and a
    little round them, or all of it when no boxes are drawn."""
    fw, fh = frame.width, frame.height
    jars = _jars_in(session, frame)
    if jars is None:
        return (0, 0, fw, fh)
    left, top, width, height = jars
    left, top = left - width * VIEW_MARGIN, top - height * VIEW_MARGIN
    right, bottom = left + width * (1 + 2 * VIEW_MARGIN), top + height * (1 + 2 * VIEW_MARGIN)
    left, top, right, bottom = max(left, 0), max(top, 0), min(right, fw), min(bottom, fh)
    if right - left < 1 or bottom - top < 1:
        return (0, 0, fw, fh)

    # To the window's shape, by showing more and never less.
    width, height = right - left, bottom - top
    wide = min(max(width, height * VIEW_ASPECT), fw)
    high = min(max(height, width / VIEW_ASPECT), fh)
    left = min(max(left - (wide - width) / 2, 0), fw - wide)
    top = min(max(top - (high - height) / 2, 0), fh - high)
    return (round(left, 1), round(top, 1), round(wide, 1), round(high, 1))


def wide_view(session: Session, frame: BoxFrame) -> tuple[float, float, float, float]:
    """What the box's page shows of it, centred on where the levels are.
    It runs past the photograph on every side (WIDE_SIDE, WIDE_TALL)."""
    x, _, w, _ = _view(session, frame)
    jars = _jars_in(session, frame)
    middle = jars[1] + jars[3] / 2 if jars else frame.height / 2
    side = w * WIDE_SIDE
    x, w = x - side, w + 2 * side
    high = w * WIDE_TALL
    return (round(x, 1), round(middle - high / 2, 1), round(w, 1), round(high, 1))


def seen(session: Session) -> bool:
    """Whether a box has ever reported to this notebook."""
    return latest_frame(session) is not None or bool(probes(session))


def glance(session: Session, now: datetime) -> Glance | None:
    if not seen(session):
        return None
    frame = latest_frame(session)
    air = live.air(now)
    return Glance(
        frame=frame,
        photo_fresh=frame is not None and now - frame.taken_at <= PHOTO_FRESH,
        air_c=air.value if air else None,
        unread=(
            None if not frame or not frame.unusual
            else "just fed" if expected(session, frame, now)
            else box_track.REASONS.get(frame.unusual, frame.unusual)
        ),
        view=_view(session, frame) if frame else None,
    )


@dataclass(frozen=True)
class TempPoint:
    at: datetime
    celsius: float


def temperature_series(session: Session, jar: Jar | None, since: datetime) -> list[TempPoint]:
    """The jar's own probe, corrected; with `jar` None, the air in the box."""
    if jar is None:
        rows = session.execute(
            select(BoxReading.taken_at, BoxReading.air_c)
            .where(BoxReading.taken_at >= since, BoxReading.air_c.is_not(None))
            .order_by(BoxReading.taken_at)
        )
        return [TempPoint(at, c) for at, c in rows]
    on_jar = {p.id: p for p in probes(session) if p.jar_id == jar.id}
    if not on_jar:
        return []
    rows = session.execute(
        select(BoxReading.taken_at, ProbeReading.probe_id, ProbeReading.celsius)
        .join(ProbeReading, ProbeReading.box_reading_id == BoxReading.id)
        .where(BoxReading.taken_at >= since, ProbeReading.probe_id.in_(on_jar))
        .order_by(BoxReading.taken_at)
    )
    by_time: dict[datetime, list[float]] = {}
    for at, probe_id, celsius in rows:
        by_time.setdefault(at, []).append(on_jar[probe_id].corrected(celsius))
    return [TempPoint(at, sum(v) / len(v)) for at, v in by_time.items()]
