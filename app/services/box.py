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
the frame (`JarRoi`, from the `/box` page).
"""

from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import BoxFrame, BoxReading, Feeding, Jar, JarRoi, Probe, ProbeReading, RiseReading
from app.services import rise_vision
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

    rise_dataset.stamp_frame(session, frame)
    session.add(frame)
    session.flush()
    readings = _read_jars(session, frame, image)
    session.commit()
    prune_frames(session, now)
    return frame, readings


def _read_jars(session: Session, frame: BoxFrame, image: Image.Image) -> list[RiseReading]:
    readings = []
    live_jars = {j.id for j in session.scalars(select(Jar).where(Jar.archived.is_(False)))}
    for roi in session.scalars(select(JarRoi)):
        if roi.jar_id not in live_jars:
            continue
        level = rise_vision.read_level(image, (roi.x, roi.y, roi.w, roi.h))
        if level is None:
            continue
        reading = RiseReading(
            jar_id=roi.jar_id, frame_id=frame.id, taken_at=frame.taken_at,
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

    rise_dataset.restamp(session, frame)  # read with the new boxes, so it records them
    readings = _read_jars(session, frame, image)
    session.commit()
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
    if roi is None:
        roi = JarRoi(jar_id=jar.id, x=x, y=y, w=w, h=h, updated_at=now)
        session.add(roi)
    else:
        roi.x, roi.y, roi.w, roi.h, roi.updated_at = x, y, w, h, now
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


def rise_series(session: Session, jar: Jar, since: datetime) -> list[RisePoint]:
    """How far the starter had risen at each frame since `since`, against
    where it stood in the first trusted frame after the feed before it."""
    readings = list(
        session.scalars(
            select(RiseReading)
            .where(RiseReading.jar_id == jar.id, RiseReading.taken_at >= since - timedelta(days=2))
            .order_by(RiseReading.taken_at)
        )
    )
    feeds = [
        f.fed_at
        for f in session.scalars(
            select(Feeding).where(Feeding.jar_id == jar.id).order_by(Feeding.fed_at)
        )
    ]
    points: list[RisePoint] = []
    baseline: float | None = None
    feed_at: datetime | None = None
    upcoming = list(feeds)
    for reading in readings:
        while upcoming and upcoming[0] <= reading.taken_at:
            feed_at, baseline = upcoming.pop(0), None  # a new feed: a new baseline to find
        if feed_at is None:
            continue  # before any feed there is nothing to rise from
        if baseline is None:
            if reading.confidence < MIN_CONFIDENCE:
                continue
            baseline = reading.level
        rise = rise_vision.rise_percent(reading.level, baseline)
        if rise is not None and reading.taken_at >= since:
            points.append(RisePoint(reading.taken_at, rise, reading.confidence))
    return points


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
