"""Sample tubes: a pinch of the dough in a tube in the proofing box, watched.

A rise is done when the dough says so, not when the clock does. The baker
takes a sample as the rise begins, fills a banded tube to its lower band and
stands it in the box; the camera reads it with every photograph
(`services/tube_vision.py`) and this turns the readings into what a bake
needs: whose sample it is, how far it has risen, and the moment it reached
what the step was waiting for.

- **A tube is a place** (`BoxTube`): a box drawn on the photograph, like a
  jar's, with the two bands the camera learnt the last time the tube stood
  empty there. Tubes come and go, so their places are left out of what the
  jar tracker matches (`box_track.look`, `ignore`).
- **A tube with dough in it is read whether or not it was ever seen empty**
  (1.44.0). Bands with no `marks_at` are a working guess: carried over when
  the box was drawn again (`set_place`: the bands are where they are on the
  photograph, whatever box is round them), or made out over the dough
  (`tube_vision._guess`). They are read by, and the first time the tube
  stands empty its real bands take their place. Drawing a box again never
  ends a sample or takes its name.
- **Going in and coming out is seen, never asked.** Dough in a tube that had
  none opens a `TubeSample`; the tube empty or gone on two photographs
  running closes it. So does dough standing well lower after a gap: the tube
  was emptied and refilled between photographs (`_renewed`).
- **Whose it is.** A sample that appears while a step that wants one is
  running, within `LINK_WINDOW` of that step's start, is that step's. One
  nobody was waiting for stays unclaimed until the baker says (the bake's
  page offers it). It is never guessed between two bakes.
- **The rise is against the sample itself**: the lowest it stood in its
  first `BASE_WINDOW`. Nothing is stored as a percentage.
- **The baker can put a level right** (1.46.0, `mark_level`): the tube's
  line on The box page is dragged to the dough's top, as a jar's is, and
  kept as a `TubeLabel`. The readings round it move by as much (`levels`,
  the jars' own `box._corrected`), so the rise and its alert follow. The
  `TubeReading` rows keep what the reader said.
- **Done** (`ready_at`) is the second photograph running at or over the
  step's `rise_pct`, or a sample that has clearly stopped and turned down.
  That moment is what the alert is made from (`AlertKind.RISE_READY`), and
  while a sample is being read the step's clock says nothing at its end
  (`watching`): the timer is the fallback, for a tube that is not there.

A tube stands for its dough only while both are kept as warm as each other.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, tzinfo

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Bake, BakeStageLog, BoxFrame, BoxTube, TubeLabel, TubeReading, TubeSample
from app.models.enums import BakeStatus
from app.services import tube_vision
from app.services.tube_vision import ABSENT, EMPTY, SAMPLE, UNMARKED

Roi = tuple[float, float, float, float]

#: A sample and the step it is for begin within this of each other.
LINK_WINDOW = timedelta(minutes=45)
#: The sample's own start: the lowest it stood this long after going in.
BASE_WINDOW = timedelta(minutes=20)
#: A reading older than this is not "now".
FRESH = timedelta(minutes=20)
#: This many photographs running at the target make it reached; this many
#: without a sample make it gone.
SEEN_TWICE = 2
#: Stopped: it got at least this far, and now stands this much under its
#: highest on two photographs running.
PEAK_FROM, PEAK_DROP = 20.0, 8.0
#: The pace is taken over this long.
PACE_OVER = timedelta(minutes=45)
#: The most a tube's box may cover, so a jar is never drawn as one.
MAX_W = 0.2
#: A sample that belongs to no bake, and whose name says neither dough nor
#: levain, is done when it has doubled: nobody gave it a figure, and doubled
#: is what the upper band is there to show.
ALONE_PCT = 100
#: A tube that read as absent and shows dough again this soon, standing no
#: lower than it did, is the same sample: the tube was nudged, not refilled.
SAME_WITHIN = timedelta(minutes=60)
SAME_DROP = 0.15
#: Dough in a tube that stands this much lower than it did, after a gap, is
#: new dough: the tube was emptied and filled again while nobody was looking.
#: A gap is a photograph that did not show it, or this long with none. Dough
#: falling by itself is seen falling, photograph by photograph.
RENEWED_DROP = 0.25
GAP = timedelta(minutes=8)
#: What a sample that is nobody's is, by the name the baker gave it.
#: Dough climbs slowly between two photographs. Readings further apart than
#: this, and staying so, are the reader having let go of what it took for
#: the top: a mark on one side of that says nothing about the other.
LEVEL_JUMP = 0.2
#: How far from the bands a level can be said to stand, in band units.
LEVEL_LOW, LEVEL_HIGH = -1.0, 3.0

LEVAIN_WORDS = ("levain", "starter", "sponge", "preferment", "poolish")
DOUGH_WORDS = ("dough",)


class TubeError(ValueError):
    """Not a place a tube can stand."""


# --- where the tubes are --------------------------------------------------------


def tubes(session: Session) -> list[BoxTube]:
    return list(session.scalars(select(BoxTube).where(BoxTube.archived.is_(False)).order_by(BoxTube.id)))


def any_tubes(session: Session) -> bool:
    return session.scalars(select(BoxTube.id).where(BoxTube.archived.is_(False)).limit(1)).first() is not None


def places(session: Session) -> list[Roi]:
    return [(t.x, t.y, t.w, t.h) for t in tubes(session)]


def set_place(
    session: Session, tube: BoxTube | None, x: float, y: float, w: float, h: float,
    now: datetime, frame: BoxFrame | None = None,
) -> BoxTube:
    """Say where a tube stands: the lit part of it, from its inside floor to
    above its upper band. With no `tube`, a new one."""
    values = [x, y, w, h]
    if any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in values):
        raise TubeError("A box is four numbers.")
    if not (0 <= x < 1 and 0 <= y < 1 and 0.01 <= w <= MAX_W and h >= 0.1 and x + w <= 1.0001 and y + h <= 1.0001):
        raise TubeError("Draw the box inside the picture, over the tube from its floor to above its upper band.")
    if tube is None:
        count = len(list(session.scalars(select(BoxTube.id))))
        tube = BoxTube(name=f"Tube {count + 1}", x=x, y=y, w=w, h=h)
        session.add(tube)
    else:
        _carry_marks(tube, y, h)
        tube.x, tube.y, tube.w, tube.h = x, y, w, h
    tube.frame_id = frame.id if frame is not None else None
    session.commit()
    reread_latest(session)
    return tube


def _carry_marks(tube: BoxTube, y: float, h: float) -> None:
    """The bands were measured in the old box, and they are where they are
    on the photograph: say them in the new one. They are a working guess
    from here (`marks_at` None), so the empty tube teaches them again, but a
    tube with dough in it goes on being read. Bands the new box does not
    hold are forgotten."""
    if tube.zero is None or tube.full is None:
        return
    zero = (tube.y + tube.zero * tube.h - y) / h
    full = (tube.y + tube.full * tube.h - y) / h
    thick = (tube.thick or 0.03) * tube.h / h
    tube.marks_at = None
    if 0 <= full - thick and full < zero <= 1:
        tube.zero, tube.full, tube.thick = round(zero, 4), round(full, 4), round(thick, 4)
    else:
        tube.zero = tube.full = tube.thick = None


def follow_reference(session: Session, frame: BoxFrame, camera: tuple[float, float] | None = None) -> None:
    """The jars' boxes are about to be drawn on `frame`, which makes it the
    photograph every later one is matched to. A tube's box is said where
    the camera stood for the old one, so it moves by as far as the camera
    stands from there on this photograph, and stays over its tube. Only
    when the camera's place on it is known: `camera`, else what the frame
    was matched at."""
    from app.services import box_track

    if camera is not None:
        dx, dy = camera
    else:
        try:
            track = json.loads(frame.track_json or "{}")
            dx, dy = (float(v) for v in (track.get("camera") or (0, 0)))
            score = track.get("score")
        except (ValueError, TypeError):
            return
        if score is None or score > box_track.CAMERA_OK:
            return
    if not dx and not dy:
        return
    for tube in tubes(session):
        x, y = tube.x + dx, tube.y + dy
        if 0 <= x and x + tube.w <= 1 and 0 <= y and y + tube.h <= 1:
            tube.x, tube.y, tube.frame_id = round(x, 4), round(y, 4), frame.id
    session.flush()


def remove(session: Session, tube: BoxTube, now: datetime) -> None:
    """Take a tube's place away. What it read is kept."""
    tube.archived = True
    for sample in session.scalars(select(TubeSample).where(TubeSample.tube_id == tube.id, TubeSample.removed_at.is_(None))):
        sample.removed_at = now
    session.commit()


def _marks(tube: BoxTube) -> tube_vision.Marks | None:
    if tube.zero is None or tube.full is None:
        return None
    return tube_vision.Marks(zero=tube.zero, full=tube.full, thick=tube.thick or 0.03)


def _spacing(session: Session, tube: BoxTube) -> float | None:
    """How far apart the bands stand on a tube whose own are properly known,
    as a share of this tube's box: what a tube never seen empty is first
    read by. The tubes are of a kind, and the baker bands them alike."""
    spans = sorted(
        (other.zero - other.full) * other.h for other in tubes(session)
        if other.id != tube.id and other.marks_at is not None and other.zero is not None and other.full is not None
    )
    return spans[len(spans) // 2] / tube.h if spans else None


def _see(session: Session, tube: BoxTube, image: Image.Image, shift: tuple[float, float]) -> tube_vision.Seen | None:
    """One tube off one photograph, and its bands kept when it shows them."""
    roi = (tube.x + shift[0], tube.y + shift[1], tube.w, tube.h)
    marks = _marks(tube)
    seen = tube_vision.find(
        image, roi, marks, spacing=_spacing(session, tube) if marks is None else None,
        sure=tube.marks_at is not None,
    )
    return seen


# --- reading a photograph ---------------------------------------------------------


def _written(tube: BoxTube, frame: BoxFrame, seen: tube_vision.Seen, shift: tuple[float, float]) -> TubeReading:
    """What was seen, as a row: the level, and where on the photograph the
    two edges it was measured between stood."""
    zero = seen.zero if seen.zero is not None else seen.marks.zero if seen.marks else None
    full = seen.full if seen.full is not None else seen.marks.full if seen.marks else None
    top = tube.y + shift[1]
    return TubeReading(
        tube_id=tube.id, frame_id=frame.id, taken_at=frame.taken_at,
        state=seen.state, level=seen.level, confidence=seen.confidence,
        zero_y=None if zero is None else round(top + zero * tube.h, 5),
        full_y=None if full is None else round(top + full * tube.h, 5),
    )


def read_frame(
    session: Session, frame: BoxFrame, image: Image.Image, shift: tuple[float, float] = (0.0, 0.0),
) -> list[TubeReading]:
    """Read every tube off one photograph, and follow what went in or out.
    `shift` is how far the camera stands from where the boxes were drawn."""
    readings = []
    for tube in tubes(session):
        seen = _see(session, tube, image, shift)
        if seen is None:
            continue
        if seen.marks is not None:
            tube.zero, tube.full, tube.thick = seen.marks.zero, seen.marks.full, seen.marks.thick
            # A guess over dough is read by, and is not yet the tube's own.
            tube.marks_at = None if seen.guessed else frame.taken_at
        if seen.state != SAMPLE and open_sample(session, tube.id) is None and _last_state(session, tube.id) == seen.state:
            continue  # standing as it stood: nothing new to write down
        reading = _written(tube, frame, seen, shift)
        session.add(reading)
        session.flush()
        readings.append(reading)
        _follow(session, tube, reading)
    link_waiting(session, frame.taken_at)
    return readings


def _last_state(session: Session, tube_id: int) -> str | None:
    return session.scalars(
        select(TubeReading.state).where(TubeReading.tube_id == tube_id)
        .order_by(TubeReading.taken_at.desc(), TubeReading.id.desc()).limit(1)
    ).first()


def reread_latest(session: Session) -> None:
    """A tube's box was just drawn: read the newest photograph again, so the
    page says at once what the camera makes of it."""
    from app.services import box  # it reads this module

    frame = box.latest_frame(session)
    if frame is None or frame.unusual:
        return
    try:
        image = Image.open(box.frame_file(frame))
        image.load()
    except (OSError, box.BoxError):
        return
    for reading in session.scalars(select(TubeReading).where(TubeReading.frame_id == frame.id)):
        session.delete(reading)
    session.flush()
    read_frame(session, frame, image, _camera(frame))
    # A sample this photograph opened through the old box, and which the new
    # box does not show, goes with the reading that made it; one that is
    # still there, or that somebody has named or claimed, stays as it is.
    for sample in list(session.scalars(select(TubeSample).where(
        TubeSample.placed_at == frame.taken_at, TubeSample.bake_id.is_(None),
        TubeSample.stage_log_id.is_(None), TubeSample.label.is_(None),
    ))):
        if _last_state(session, sample.tube_id) != SAMPLE:
            session.delete(sample)
    session.commit()


def _camera(frame: BoxFrame) -> tuple[float, float]:
    """How far the camera stood, on this photograph, from where the boxes
    were drawn."""
    try:
        dx, dy = json.loads(frame.track_json or "{}").get("camera") or (0, 0)
        return float(dx), float(dy)
    except (ValueError, TypeError):
        return 0.0, 0.0


def reread_since(session: Session, tube: BoxTube, since: datetime) -> int:
    """Read one tube again off every photograph kept since `since`, in place
    of what was written down then: for a box that was drawn wrong, or bands
    that could not be read at the time. The samples are left as they are:
    who went in and when is not this function's to change. Returns how many
    photographs were read."""
    from app.services import box  # it reads this module

    for reading in session.scalars(select(TubeReading).where(
        TubeReading.tube_id == tube.id, TubeReading.taken_at >= since,
    )):
        session.delete(reading)
    session.flush()
    count = 0
    for frame in session.scalars(
        select(BoxFrame).where(BoxFrame.taken_at >= since, BoxFrame.unusual.is_(None)).order_by(BoxFrame.taken_at)
    ):
        try:
            image = Image.open(box.frame_file(frame))
            image.load()
        except (OSError, box.BoxError):
            continue
        camera = _camera(frame)
        seen = _see(session, tube, image, camera)
        if seen is None:
            continue
        if seen.marks is not None:
            tube.zero, tube.full, tube.thick = seen.marks.zero, seen.marks.full, seen.marks.thick
            tube.marks_at = None if seen.guessed else frame.taken_at
        session.add(_written(tube, frame, seen, camera))
        count += 1
    session.flush()
    return count


def open_sample(session: Session, tube_id: int) -> TubeSample | None:
    return session.scalars(
        select(TubeSample).where(TubeSample.tube_id == tube_id, TubeSample.removed_at.is_(None))
        .order_by(TubeSample.placed_at.desc()).limit(1)
    ).first()


def _follow(session: Session, tube: BoxTube, reading: TubeReading) -> None:
    sample = open_sample(session, tube.id)
    if reading.state == SAMPLE:
        if sample is not None and _renewed(session, sample, reading):
            session.add(TubeSample(tube_id=tube.id, placed_at=reading.taken_at))
            session.flush()
            return
        if sample is None:
            back = _same_again(session, tube, reading)
            if back is not None:
                back.removed_at = None
            else:
                session.add(TubeSample(tube_id=tube.id, placed_at=reading.taken_at))
            session.flush()
        return
    if sample is None or reading.state not in (EMPTY, ABSENT):
        return
    last = list(session.scalars(
        select(TubeReading).where(TubeReading.tube_id == tube.id, TubeReading.taken_at <= reading.taken_at)
        .order_by(TubeReading.taken_at.desc()).limit(SEEN_TWICE)
    ))
    if len(last) >= SEEN_TWICE and all(r.state in (EMPTY, ABSENT) for r in last):
        sample.removed_at = last[-1].taken_at


def _renewed(session: Session, sample: TubeSample, reading: TubeReading) -> bool:
    """Whether this is new dough in a tube whose sample was never seen to
    leave: it stands well under where the old one stood, and there was a gap
    to refill it in. If so the old sample is closed, where the gap began."""
    if reading.level is None:
        return False
    before = session.scalars(
        select(TubeReading).where(
            TubeReading.tube_id == sample.tube_id, TubeReading.state == SAMPLE, TubeReading.level.is_not(None),
            TubeReading.taken_at >= sample.placed_at, TubeReading.taken_at < reading.taken_at,
        ).order_by(TubeReading.taken_at.desc(), TubeReading.id.desc()).limit(1)
    ).first()
    if before is None or reading.level > before.level - RENEWED_DROP:
        return False
    unseen = session.scalars(
        select(TubeReading.taken_at).where(
            TubeReading.tube_id == sample.tube_id, TubeReading.state.in_((EMPTY, ABSENT)),
            TubeReading.taken_at > before.taken_at, TubeReading.taken_at < reading.taken_at,
        ).order_by(TubeReading.taken_at).limit(1)
    ).first()
    if unseen is None and reading.taken_at - before.taken_at <= GAP:
        return False
    sample.removed_at = unseen or reading.taken_at
    session.flush()
    return True


def _same_again(session: Session, tube: BoxTube, reading: TubeReading) -> TubeSample | None:
    """The sample this tube held a little while ago, if this is it again: it
    was never seen empty in between, and the dough stands no lower."""
    last = session.scalars(
        select(TubeSample).where(TubeSample.tube_id == tube.id, TubeSample.removed_at.is_not(None))
        .order_by(TubeSample.placed_at.desc()).limit(1)
    ).first()
    if last is None or reading.level is None or reading.taken_at - last.removed_at > SAME_WITHIN:
        return None
    since = list(session.scalars(
        select(TubeReading).where(
            TubeReading.tube_id == tube.id, TubeReading.taken_at >= last.removed_at,
            TubeReading.taken_at < reading.taken_at,
        )
    ))
    if any(r.state == EMPTY for r in since):
        return None
    before = session.scalars(
        select(TubeReading.level).where(
            TubeReading.tube_id == tube.id, TubeReading.state == SAMPLE,
            TubeReading.taken_at >= last.placed_at, TubeReading.taken_at < last.removed_at,
        ).order_by(TubeReading.taken_at.desc()).limit(1)
    ).first()
    if before is None or reading.level < before - SAME_DROP:
        return None
    return last


# --- whose sample it is -------------------------------------------------------------


def _live_bakes(session: Session) -> list[Bake]:
    return list(session.scalars(
        select(Bake).where(Bake.status == BakeStatus.IN_PROGRESS, Bake.archived.is_(False))
    ))


def _own(session: Session, log_id: int) -> TubeSample | None:
    return session.scalars(
        select(TubeSample).where(TubeSample.stage_log_id == log_id).order_by(TubeSample.placed_at.desc()).limit(1)
    ).first()


def sample_for(session: Session, log) -> TubeSample | None:
    """The sample that speaks for this step: its own, else one taken at an
    earlier step of the same bake that is still in the box."""
    if getattr(log, "bake_id", None) is None:
        return None
    own = _own(session, log.id)
    if own is not None:
        return own
    return session.scalars(
        select(TubeSample).where(TubeSample.bake_id == log.bake_id, TubeSample.removed_at.is_(None))
        .order_by(TubeSample.placed_at.desc()).limit(1)
    ).first()


def waiting_steps(session: Session) -> list[BakeStageLog]:
    """Running steps that want a sample and have none, newest first."""
    found = [
        log for bake in _live_bakes(session) for log in bake.stage_logs
        if log.rise_pct and log.is_running and sample_for(session, log) is None
    ]
    return sorted(found, key=lambda log: log.actual_start, reverse=True)


def unclaimed(session: Session) -> list[TubeSample]:
    return list(session.scalars(
        select(TubeSample).where(TubeSample.removed_at.is_(None), TubeSample.stage_log_id.is_(None))
        .order_by(TubeSample.placed_at)
    ))


def link_waiting(session: Session, now: datetime) -> int:
    """Give each unclaimed sample to the one step that was waiting for it.
    Two samples and one step, or one sample and two steps: nobody is given
    anything, and the bake's page asks."""
    samples = [s for s in unclaimed(session) if now - s.placed_at <= LINK_WINDOW]
    steps = waiting_steps(session)
    linked = 0
    for sample in samples:
        near = [log for log in steps if abs(log.actual_start - sample.placed_at) <= LINK_WINDOW]
        if len(near) != 1 or len(samples) != 1:
            continue
        claim(session, sample, near[0], by="auto")
        steps.remove(near[0])
        linked += 1
    return linked


def claim(session: Session, sample: TubeSample, log: BakeStageLog, by: str = "baker") -> None:
    sample.stage_log_id, sample.bake_id, sample.linked_by = log.id, log.bake_id, by
    session.flush()


# --- how far it has risen -------------------------------------------------------------


@dataclass(frozen=True)
class Point:
    at: datetime
    pct: float


@dataclass
class Rise:
    sample: TubeSample
    tube: BoxTube | None
    points: list[Point] = field(default_factory=list)
    target: int | None = None
    #: The second photograph running at the target, or the one that showed
    #: it had stopped.
    ready_at: datetime | None = None
    #: Why: "target" or "peak".
    ready_by: str | None = None
    fresh: bool = False
    #: Percent an hour, lately; None when it cannot be said.
    pace: float | None = None
    #: When it reaches the target at that pace.
    eta: datetime | None = None

    @property
    def now_pct(self) -> float | None:
        return self.points[-1].pct if self.points else None

    @property
    def high_pct(self) -> float | None:
        return max(p.pct for p in self.points) if self.points else None

    @property
    def last_at(self) -> datetime | None:
        return self.points[-1].at if self.points else None


def levels(session: Session, sample: TubeSample) -> list:
    """The sample's readings with the baker's marks in them (`box.Level`):
    a mark moves the readings round it by as much as it moved its own, as a
    jar's does."""
    from app.services import box  # it reads this module

    stmt = select(TubeReading).where(
        TubeReading.tube_id == sample.tube_id, TubeReading.taken_at >= sample.placed_at,
        TubeReading.state == SAMPLE, TubeReading.level.is_not(None),
    ).order_by(TubeReading.taken_at)
    if sample.removed_at is not None:
        stmt = stmt.where(TubeReading.taken_at < sample.removed_at)
    readings = list(session.scalars(stmt))
    marked = {
        label.frame_id: label.level
        for label in session.scalars(select(TubeLabel).where(TubeLabel.tube_id == sample.tube_id))
    }
    return box._corrected(readings, marked, jump=LEVEL_JUMP, low=LEVEL_LOW, high=LEVEL_HIGH)


def points(session: Session, sample: TubeSample) -> list[Point]:
    readings = levels(session, sample)
    if not readings:
        return []
    early = [r.level for r in readings if r.taken_at - sample.placed_at <= BASE_WINDOW]
    base = min(early or [readings[0].level])
    return [Point(r.taken_at, tube_vision.rise_percent(r.level, base)) for r in readings]


def mark_level(session: Session, frame: BoxFrame, tube: BoxTube, level: float, now: datetime) -> TubeLabel:
    """The baker says where the dough's top is in `tube` on `frame`, in band
    units. Only a photograph the tube was read on with dough in it can be
    marked: there is nothing else for the mark to put right."""
    if not isinstance(level, (int, float)) or not math.isfinite(level) or not LEVEL_LOW <= level <= LEVEL_HIGH:
        raise TubeError("A level is measured between the tube's two bands: 0 at the lower, 1 at the upper.")
    read = session.scalars(select(TubeReading).where(
        TubeReading.frame_id == frame.id, TubeReading.tube_id == tube.id, TubeReading.state == SAMPLE,
    )).first()
    if read is None:
        raise TubeError("That tube was not read with dough in it on that photograph.")
    label = session.scalars(
        select(TubeLabel).where(TubeLabel.frame_id == frame.id, TubeLabel.tube_id == tube.id)
    ).first()
    if label is None:
        label = TubeLabel(frame_id=frame.id, tube_id=tube.id)
        session.add(label)
    label.level, label.labelled_at = round(level, 4), now
    session.commit()
    return label


def _ready(found: list[Point], target: int | None) -> tuple[datetime, str] | None:
    high = None
    for i, p in enumerate(found):
        if target and i >= SEEN_TWICE - 1 and all(q.pct >= target for q in found[i - SEEN_TWICE + 1:i + 1]):
            return p.at, "target"
        if high is not None and high >= PEAK_FROM and i >= 1 and all(
            q.pct <= high - PEAK_DROP for q in found[i - 1:i + 1]
        ):
            return p.at, "peak"
        high = p.pct if high is None else max(high, p.pct)
    return None


def rise_of(session: Session, sample: TubeSample, target: int | None, now: datetime) -> Rise:
    found = points(session, sample)
    rise = Rise(sample=sample, tube=session.get(BoxTube, sample.tube_id), points=found, target=target)
    ready = _ready(found, target)
    if ready:
        rise.ready_at, rise.ready_by = ready
    if found:
        rise.fresh = sample.is_open and now - found[-1].at <= FRESH
        back = [p for p in found if found[-1].at - p.at <= PACE_OVER]
        hours = (back[-1].at - back[0].at).total_seconds() / 3600
        if len(back) >= 3 and hours >= 0.25:
            rise.pace = round((back[-1].pct - back[0].pct) / hours, 1)
            if target and not ready and rise.pace > 1 and rise.fresh:
                rise.eta = found[-1].at + timedelta(hours=(target - found[-1].pct) / rise.pace)
    return rise


def ready_moments(session: Session, log: BakeStageLog) -> tuple[datetime, ...]:
    """When this step's sample said the rise was done: at most one moment,
    and none once the step is finished or before it has begun."""
    if not log.rise_pct or not log.is_running:
        return ()
    sample = sample_for(session, log)
    if sample is None:
        return ()
    ready = _ready(points(session, sample), log.rise_pct)
    if ready is None or ready[0] < log.actual_start:
        return ()
    return (ready[0],)


def watching(session: Session, log: BakeStageLog, now: datetime) -> bool:
    """Whether a sample is being read for this running step: its clock then
    says nothing at its end, because the dough is doing the saying."""
    if not log.rise_pct or not log.is_running:
        return False
    sample = sample_for(session, log)
    if sample is None or not sample.is_open:
        return False
    found = points(session, sample)
    return bool(found) and now - found[-1].at <= FRESH


def said(rise: Rise, log, following: str | None) -> str:
    """The one line a risen sample puts in front of the baker."""
    pct = rise.now_pct if rise.ready_by == "peak" else max(rise.now_pct or 0, rise.target or 0)
    then = f": {following} now" if following else ""
    if rise.ready_by == "peak":
        return f"{log.name} — the sample has stopped rising, at {rise.high_pct:.0f}%{then}"
    return f"{log.name} — the sample has risen {pct:.0f}%{then}"


def name_sample(session: Session, tube: BoxTube, label: str) -> TubeSample:
    """What is in the tube now, in the baker's words. Blank takes it back."""
    sample = open_sample(session, tube.id)
    if sample is None:
        raise TubeError(f"{tube.name} has no sample in it to name.")
    sample.label = " ".join(label.split())[:60] or None
    session.flush()
    return sample


def called(session: Session, sample: TubeSample) -> str:
    """The sample by its own name, else by its tube's."""
    if sample.label:
        return sample.label
    tube = session.get(BoxTube, sample.tube_id)
    return tube.name if tube is not None else "A sample tube"


def alone_pct(session: Session, sample: TubeSample) -> int:
    """The rise a sample that is nobody's is done at, by what the baker
    called it: a dough at the bulk ferment's figure, a levain at the
    levain's (the same two settings a bake's steps take), and one with no
    name, or a name that says neither, when it has doubled."""
    from app.services import settings_store

    words = (sample.label or "").lower()
    if any(word in words for word in LEVAIN_WORDS):
        return settings_store.sample_levain_pct(session) or ALONE_PCT
    if any(word in words for word in DOUGH_WORDS):
        return settings_store.sample_bulk_pct(session) or ALONE_PCT
    return ALONE_PCT


def target_of(session: Session, sample: TubeSample) -> int:
    """The rise this sample is done at: its step's, or its own when it is
    nobody's."""
    log = session.get(BakeStageLog, sample.stage_log_id) if sample.stage_log_id else None
    return (log.rise_pct if log is not None else None) or alone_pct(session, sample)


def said_alone(session: Session, sample: TubeSample, at: datetime) -> str:
    """The one line a sample that is nobody's puts in front of the baker."""
    name = called(session, sample)
    target = alone_pct(session, sample)
    rise = rise_of(session, sample, target, at)
    if rise.ready_by == "peak":
        return f"{name} — the sample has stopped rising, at {rise.high_pct:.0f}%"
    if target == 100:
        return f"{name} — the sample has doubled"
    return f"{name} — the sample has risen {target}%"


def reconcile_alerts(session: Session, now: datetime, result) -> None:
    """A sample that belongs to no bake alerts by itself: once, when it has
    risen what its name asks (`alone_pct`) or clearly stopped rising. Nobody sets it up; the tube having
    dough in it is the asking. A sample taken out takes its alert with it."""
    from app.models import Alert
    from app.models.enums import AlertKind

    for alert in session.scalars(select(Alert).where(
        Alert.tube_sample_id.is_not(None), Alert.acknowledged_at.is_(None),
    )):
        sample = session.get(TubeSample, alert.tube_sample_id)
        if sample is None or not sample.is_open:
            alert.acknowledged_at = now
    for sample in session.scalars(select(TubeSample).where(
        TubeSample.removed_at.is_(None), TubeSample.stage_log_id.is_(None), TubeSample.bake_id.is_(None),
    )):
        ready = _ready(points(session, sample), alone_pct(session, sample))
        if ready is None:
            continue
        if session.scalars(select(Alert.id).where(Alert.tube_sample_id == sample.id)).first() is not None:
            continue
        alert = Alert(tube_sample_id=sample.id, kind=AlertKind.RISE_READY, due_at=ready[0], fired_at=now)
        session.add(alert)
        session.flush()
        result.created.append(alert)
        result.fired.append(alert)


def following(log: BakeStageLog) -> str | None:
    """The next step of the bake, by name, as the thing to do now."""
    later = [one for one in log.bake.stage_logs if one.seq > log.seq and not one.is_done]
    return later[0].name if later else None


# --- what the bake's page draws -----------------------------------------------------


@dataclass(frozen=True)
class Chart:
    width: int
    height: int
    plot: tuple[int, int, int, int]
    line: str
    target_y: float | None
    ready_x: float | None
    rise_ticks: list[tuple[float, str]]
    time_ticks: list[tuple[float, str]]
    steps: list[tuple[float, str]]      # x, name: where each step of the bake began


@dataclass
class Card:
    rise: Rise
    log: BakeStageLog | None
    chart: Chart | None
    #: 0..1 up the drawn tube: where the dough stands and where done is.
    fill: float = 0.0
    mark: float | None = None
    #: The two bands on the same scale: the fill line and double.
    zero: float = 0.5
    double: float = 1.0
    words: str = ""
    state: str = "rising"     # rising, ready, stale, gone


@dataclass
class BakeTubes:
    cards: list[Card] = field(default_factory=list)
    #: The step that wants a sample and has none.
    ask: BakeStageLog | None = None
    #: A tube standing empty, to fill.
    free: list[BoxTube] = field(default_factory=list)
    #: Samples in the box nobody has claimed.
    loose: list[tuple[TubeSample, BoxTube | None]] = field(default_factory=list)

    @property
    def any(self) -> bool:
        return bool(self.cards or self.ask)


WIDTH, HEIGHT = 640, 200
LEFT, RIGHT, TOP, BOTTOM = 44, 14, 12, 26


def _chart(rise: Rise, bake: Bake, now: datetime, tz: tzinfo) -> Chart | None:
    if len(rise.points) < 2:
        return None
    start = rise.sample.placed_at
    end = max(rise.sample.removed_at or now, rise.points[-1].at, start + timedelta(hours=1))
    span = (end - start).total_seconds()
    x0, x1, y0, y1 = LEFT, WIDTH - RIGHT, TOP, HEIGHT - BOTTOM
    top = max([p.pct for p in rise.points] + [float(rise.target or 0) * 1.15, 50.0])
    top = 25.0 * math.ceil(top / 25)
    low = min([p.pct for p in rise.points] + [0.0])
    low = -25.0 * math.ceil(-low / 25) if low < 0 else 0.0

    def x(at: datetime) -> float:
        return x0 + (x1 - x0) * (at - start).total_seconds() / span

    def y(value: float) -> float:
        return y1 - (y1 - y0) * (value - low) / (top - low)

    step = 25.0 if top - low <= 150 else 50.0
    hours = max(1, round(span / 3600 / 5))
    ticks = []
    mark = (start.astimezone(tz) + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    while mark <= end.astimezone(tz):
        if mark.hour % hours == 0:
            ticks.append((x(mark), f"{mark:%H:%M}"))
        mark += timedelta(hours=1)
    return Chart(
        width=WIDTH, height=HEIGHT, plot=(x0, y0, x1, y1),
        line=" ".join(f"{x(p.at):.1f},{y(p.pct):.1f}" for p in rise.points),
        target_y=y(rise.target) if rise.target else None,
        ready_x=x(rise.ready_at) if rise.ready_at else None,
        rise_ticks=[(y(v), f"{v:.0f}%") for v in (low + step * i for i in range(40)) if v <= top],
        time_ticks=ticks,
        steps=[
            (x(log.actual_start), log.name) for log in bake.stage_logs
            if log.actual_start is not None and start < log.actual_start < end
        ],
    )


def _card(session: Session, sample: TubeSample, bake: Bake, now: datetime, tz: tzinfo) -> Card:
    logs = {log.id: log for log in bake.stage_logs}
    log = logs.get(sample.stage_log_id)
    # The step it is judged by: the one running now if that wants a rise,
    # else the one it was taken at.
    running = next((one for one in bake.stage_logs if one.is_running and one.rise_pct), None)
    judged = running if running is not None and sample.is_open else log
    target = judged.rise_pct if judged is not None else None
    rise = rise_of(session, sample, target, now)
    top = max(float(target or 100) * 1.25, (rise.high_pct or 0) * 1.05, 125.0)
    card = Card(rise=rise, log=judged, chart=_chart(rise, bake, now, tz))
    card.zero, card.double = 100 / (100 + top), 200 / (100 + top)
    card.fill = max(0.04, min(1.0, (100 + (rise.now_pct or 0)) / (100 + top)))
    card.mark = (100 + target) / (100 + top) if target else None
    name = rise.tube.name if rise.tube else "The tube"
    if not sample.is_open:
        card.state, card.words = "gone", f"{name} came out of the box."
    elif rise.now_pct is None:
        card.state, card.words = "stale", f"{name} is in the box; the camera has not read it yet."
    elif rise.ready_at and judged is not None and judged.is_running:
        card.state = "ready"
        card.words = said(rise, judged, following(judged))
    elif not rise.fresh:
        card.state, card.words = "stale", f"{name} has not been read lately."
    else:
        card.words = f"Risen {rise.now_pct:.0f}%" + (f", done at {target}%" if target else "")
    return card


def for_bake(session: Session, bake: Bake, now: datetime, tz: tzinfo) -> BakeTubes | None:
    """Everything the bake's page says about its samples; None when there
    are no tubes and this bake never had one."""
    samples = list(session.scalars(
        select(TubeSample).where(TubeSample.bake_id == bake.id).order_by(TubeSample.placed_at)
    ))
    if not samples and not any_tubes(session):
        return None
    view = BakeTubes(cards=[_card(session, s, bake, now, tz) for s in samples])
    if bake.status is BakeStatus.IN_PROGRESS:
        view.ask = next(
            (log for log in bake.stage_logs
             if log.rise_pct and log.is_running and sample_for(session, log) is None), None,
        )
    if view.ask is not None:
        by_id = {t.id: t for t in tubes(session)}
        view.loose = [(s, by_id.get(s.tube_id)) for s in unclaimed(session)]
        for tube in by_id.values():
            last = session.scalars(
                select(TubeReading).where(TubeReading.tube_id == tube.id)
                .order_by(TubeReading.taken_at.desc()).limit(1)
            ).first()
            if open_sample(session, tube.id) is None and (last is None or last.state != SAMPLE):
                view.free.append(tube)
    return view if view.any else None


# --- what the box's set-up page draws ------------------------------------------------


@dataclass(frozen=True)
class Standing:
    tube: BoxTube
    state: str | None            # the newest reading's, None when never read
    level: float | None
    words: str
    #: The sample in it now, if any: it can be named.
    sample: TubeSample | None = None


_WORDS = {
    EMPTY: "empty, both bands seen",
    ABSENT: "not in its place",
    UNMARKED: "something is there, but its bands cannot be made out",
    None: "not read yet",
}


def standing(session: Session) -> list[Standing]:
    out = []
    for tube in tubes(session):
        last = session.scalars(
            select(TubeReading).where(TubeReading.tube_id == tube.id).order_by(TubeReading.taken_at.desc()).limit(1)
        ).first()
        state = last.state if last is not None else None
        if state == SAMPLE:
            words = f"a sample, {last.level * 100:.0f}% of the way between the bands"
            if tube.marks_at is None:
                words += " (bands worked out over the dough, until it stands empty)"
        elif state == ABSENT and tube.zero is None:
            words = "nothing seen in its place yet"
        else:
            words = _WORDS.get(state, state or "")
        out.append(Standing(tube, state, last.level if last else None, words, open_sample(session, tube.id)))
    return out


# --- on the box's own page ----------------------------------------------------------


@dataclass(frozen=True)
class OnPhoto:
    """A tube as The box page draws it: where its two bands are on the
    photograph, where the dough's top is, and how far it has risen."""

    tube: BoxTube
    #: Pixels of the photograph.
    x: float
    w: float
    #: None for a tube whose bands cannot be made out yet.
    zero_y: float | None
    full_y: float | None
    level_y: float | None
    state: str | None
    rise: Rise | None
    bake: Bake | None
    #: What is in it, when the baker has said.
    label: str | None = None
    #: The dough's top in band units, the baker's marks in it; and whether
    #: this photograph is one the line can be dragged on (`mark_level`).
    level: float | None = None
    can_mark: bool = False
    #: How far the line can be dragged: the foot and the top of the box.
    low: float = 0.0
    high: float = 1.0

    @property
    def mid(self) -> float:
        return self.x + self.w / 2

    @property
    def span(self) -> float:
        return round(self.zero_y - self.full_y, 1)


def on_photo(session: Session, frame: BoxFrame, now: datetime) -> list[OnPhoto]:
    """Every place that holds a tube, left to right, on this photograph. A
    place with no tube in it is not drawn; one whose tube cannot be read yet
    is, without its lines, so the page can say so."""
    dx, dy = _camera(frame)
    out = []
    for tube in tubes(session):
        last = session.scalars(
            select(TubeReading).where(TubeReading.tube_id == tube.id, TubeReading.taken_at <= frame.taken_at)
            .order_by(TubeReading.taken_at.desc(), TubeReading.id.desc()).limit(1)
        ).first()
        sample = open_sample(session, tube.id)
        if sample is None and (last is None or last.state == ABSENT):
            continue
        top, height = (tube.y + dy) * frame.height, tube.h * frame.height
        if last is not None and last.zero_y is not None and last.full_y is not None:
            # Where the reading itself found the two edges: a tube stands a
            # little off its marks, and the reader allowed for it.
            zero_y, full_y = last.zero_y * frame.height, last.full_y * frame.height
        elif tube.zero is not None and tube.full is not None:
            zero_y, full_y = top + tube.zero * height, top + tube.full * height
        else:
            zero_y = full_y = None
        marked = zero_y is not None and zero_y > full_y
        rise = bake = None
        level = last.level if last is not None and last.state == SAMPLE else None
        if sample is not None:
            rise = rise_of(session, sample, target_of(session, sample), now)
            bake = session.get(Bake, sample.bake_id) if sample.bake_id else None
            if level is not None:
                level = next(
                    (one.level for one in levels(session, sample) if one.taken_at == last.taken_at), level,
                )
        span = zero_y - full_y if marked else None
        out.append(OnPhoto(
            tube=tube, x=(tube.x + dx) * frame.width, w=tube.w * frame.width,
            zero_y=round(zero_y, 1) if marked else None, full_y=round(full_y, 1) if marked else None,
            level_y=round(zero_y - level * span, 1) if marked and level is not None else None,
            state=last.state if last is not None else None, rise=rise, bake=bake,
            label=sample.label if sample is not None else None,
            level=level,
            can_mark=marked and level is not None and sample is not None and last.frame_id == frame.id,
            low=round(max((zero_y - (top + height)) / span, LEVEL_LOW), 4) if marked else 0.0,
            high=round(min((zero_y - top) / span, LEVEL_HIGH), 4) if marked else 1.0,
        ))
    return sorted(out, key=lambda one: one.x)
