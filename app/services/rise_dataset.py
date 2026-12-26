"""The rise training set: frames kept whole, the truth marked on them, and
the lot handed out as one zip.

The box's reader (`rise_vision.py`) is a rule with thresholds that were
guessed before any real frame existed. To set them, and later to train a
model if a rule is not enough, the frames have to be kept and someone has to
say where the starter's top really was. That is this module.

- **Collecting** (`box_collect`, off by default) keeps every frame whole:
  `BoxFrame.kept` frames are never thinned. Switching it on also keeps every
  frame still on disk, which is every frame of the last three days.
- **Every frame remembers the jars' boxes** (`BoxFrame.rois_json`), so a box
  redrawn tomorrow does not change what last night's frame shows.
- **A label** (`RiseLabel`) is one jar in one frame: the level on
  `RiseReading`'s scale, or null for "can't tell". One per frame and jar; a
  second one replaces the first.
- **What to label next** (`next_item`): right after each feed first, then
  one every half hour through the rise, then where the reader was unsure,
  then the rest. That spreads a few labels over every rise instead of many
  over one.
- **Enough** (`progress`): a rise counts once it has labels in
  `RISE_BUCKETS` different half hours after its feed. `TARGET_RISES` such
  rises a jar is enough to train on; one is enough to tune the rule.
- **The export** (`export_zip`) is frames, a crop of each jar's box, and
  `labels.csv` beside the reader's own reading, so the rule can be scored
  and a model trained without this app.

Nothing here deletes a frame or a label.
"""

from __future__ import annotations

import csv
import io
import json
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import BoxFrame, Feeding, Jar, JarRoi, RiseLabel, RiseReading
from app.services import box
from app.services import settings_store

SETTING = "box_collect"
#: Labels are spread over the rise in steps this long after the feed.
BUCKET = timedelta(minutes=30)
#: A rise is followed this long after its feed; later frames are the rest.
RISE_SPAN = timedelta(hours=16)
#: A rise counts as labelled with labels in this many different buckets.
RISE_BUCKETS = 6
#: Labelled rises a jar needs before a model is worth training.
TARGET_RISES = 10
#: The reader is "right" when within this of the label (share of the jar).
AGREE_WITHIN = 0.05
SOURCES = ("baker", "assistant")


class DatasetError(ValueError):
    """Not something the training set can take."""


# --- collecting -------------------------------------------------------------------


def collecting(session: Session) -> bool:
    return settings_store.get_setting(session, SETTING) == "1"


def set_collecting(session: Session, on: bool, now: datetime) -> int:
    """Switch collecting on or off. Switching on keeps every frame still on
    disk and gives each the jar boxes it was read with. Returns how many
    frames that kept."""
    settings_store.set_setting(session, SETTING, "1" if on else "0")
    kept = 0
    if on:
        current = box.rois(session)
        for frame in session.scalars(select(BoxFrame).where(BoxFrame.kept.is_(False))):
            if not box.frame_file(frame).is_file():
                continue
            frame.kept = True
            kept += 1
            if frame.rois_json is None:
                # A box drawn before the frame was taken is the one it was read with.
                frame.rois_json = _rois_json(
                    [r for r in current.values() if r.updated_at <= frame.taken_at]
                )
    session.commit()
    return kept


def _rois_json(rois: list[JarRoi]) -> str | None:
    if not rois:
        return None
    return json.dumps({str(r.jar_id): [r.x, r.y, r.w, r.h] for r in rois}, sort_keys=True)


def rois_json_of(boxes: dict[int, tuple[float, float, float, float]]) -> str | None:
    if not boxes:
        return None
    return json.dumps({str(k): list(v) for k, v in boxes.items()}, sort_keys=True)


def stamp_frame(session: Session, frame: BoxFrame, boxes=None) -> None:
    """A new frame: remember the boxes it was read with, and keep it whole
    while collecting."""
    frame.rois_json = rois_json_of(boxes) if boxes is not None else _rois_json(list(box.rois(session).values()))
    frame.kept = collecting(session)


def restamp(session: Session, frame: BoxFrame, boxes=None) -> None:
    """The newest frame was read again with boxes just drawn: record those."""
    frame.rois_json = rois_json_of(boxes) if boxes is not None else _rois_json(list(box.rois(session).values()))


def frame_rois(frame: BoxFrame) -> dict[int, tuple[float, float, float, float]]:
    if not frame.rois_json:
        return {}
    try:
        raw = json.loads(frame.rois_json)
        return {int(k): (float(v[0]), float(v[1]), float(v[2]), float(v[3])) for k, v in raw.items()}
    except (ValueError, TypeError, IndexError, KeyError):
        return {}


# --- labels -----------------------------------------------------------------------


def label(
    session: Session, frame: BoxFrame, jar_id: int, level: float | None, now: datetime,
    source: str = "baker",
) -> RiseLabel:
    """Say where the starter's top was in `jar_id` in `frame` (None: can't tell)."""
    if source not in SOURCES:
        raise DatasetError("Unknown source.")
    if jar_id not in frame_rois(frame):
        raise DatasetError("That jar has no box on that frame.")
    if level is not None and not (0.0 <= level <= 1.0):
        raise DatasetError("A level is between the jar's floor (0) and the top of its box (1).")
    row = session.scalars(
        select(RiseLabel).where(RiseLabel.frame_id == frame.id, RiseLabel.jar_id == jar_id)
    ).first()
    if row is None:
        row = RiseLabel(frame_id=frame.id, jar_id=jar_id)
        session.add(row)
    row.level = None if level is None else round(level, 4)
    row.source, row.labelled_at = source, now
    frame.kept = True  # a mark is no use without its photograph
    session.commit()
    return row


def label_for(session: Session, frame_id: int, jar_id: int) -> RiseLabel | None:
    return session.scalars(
        select(RiseLabel).where(RiseLabel.frame_id == frame_id, RiseLabel.jar_id == jar_id)
    ).first()


def reading_for(session: Session, frame_id: int, jar_id: int) -> RiseReading | None:
    return session.scalars(
        select(RiseReading).where(RiseReading.frame_id == frame_id, RiseReading.jar_id == jar_id)
    ).first()


# --- what to label next ---------------------------------------------------------------


@dataclass
class Item:
    """One jar in one frame, and where it sits in its jar's rise."""

    frame: BoxFrame
    jar_id: int
    fed_at: datetime | None
    roi: tuple[float, float, float, float]

    @property
    def since_feed(self) -> timedelta | None:
        return None if self.fed_at is None else self.frame.taken_at - self.fed_at

    @property
    def bucket(self) -> int | None:
        since = self.since_feed
        if since is None or since > RISE_SPAN:
            return None
        return int(since / BUCKET)


def _feeds(session: Session) -> dict[int, list[datetime]]:
    feeds: dict[int, list[datetime]] = {}
    for jar_id, fed_at in session.execute(select(Feeding.jar_id, Feeding.fed_at).order_by(Feeding.fed_at)):
        feeds.setdefault(jar_id, []).append(fed_at)
    return feeds


def _feed_before(feeds: list[datetime], at: datetime) -> datetime | None:
    before = None
    for fed_at in feeds:
        if fed_at > at:
            break
        before = fed_at
    return before


def items(session: Session, *, unusual: bool = False) -> list[Item]:
    """Every jar in every kept frame, oldest first. A frame where the box did
    not look normal (`BoxFrame.unusual`) is left out unless `unusual`, or
    unless it was marked before it was found so: the crop and the mark on it
    still agree, and a mark is the baker's work. One the baker left out
    himself stays out."""
    live = {j.id for j in session.scalars(select(Jar).where(Jar.archived.is_(False)))}
    feeds = _feeds(session)
    marked = {f for (f,) in session.execute(select(RiseLabel.frame_id))}
    out = []
    query = select(BoxFrame).where(BoxFrame.kept.is_(True)).order_by(BoxFrame.taken_at)
    for frame in session.scalars(query):
        if not unusual and frame.unusual is not None and (
            frame.id not in marked or frame.unusual == "baker"
        ):
            continue
        for jar_id, roi in sorted(frame_rois(frame).items()):
            if jar_id in live:
                out.append(Item(frame, jar_id, _feed_before(feeds.get(jar_id, []), frame.taken_at), roi))
    return out


def _labels(session: Session) -> dict[tuple[int, int], RiseLabel]:
    return {(r.frame_id, r.jar_id): r for r in session.scalars(select(RiseLabel))}


def next_item(
    session: Session, *, jar_id: int | None = None, skip: set[tuple[int, int]] | None = None,
) -> Item | None:
    """The jar and frame most worth labelling now."""
    skip = skip or set()
    labels = _labels(session)
    confidence = {
        (r.frame_id, r.jar_id): r.confidence
        for r in session.scalars(select(RiseReading).where(RiseReading.frame_id.is_not(None)))
    }
    every = items(session)
    covered: set[tuple[int, datetime, int]] = set()
    for item in every:
        if (item.frame.id, item.jar_id) in labels and item.bucket is not None and item.fed_at:
            covered.add((item.jar_id, item.fed_at, item.bucket))

    def rank(item: Item) -> tuple:
        key = (item.frame.id, item.jar_id)
        bucket = item.bucket
        if bucket is not None and item.fed_at and (item.jar_id, item.fed_at, bucket) not in covered:
            # An uncovered half hour of a rise: the newest rise first, its
            # earliest half hour first.
            return (0, -item.fed_at.timestamp(), bucket, item.frame.taken_at.timestamp())
        if confidence.get(key, 1.0) < box.MIN_CONFIDENCE:
            return (1, 0, 0, -item.frame.taken_at.timestamp())
        return (2, 0, 0, -item.frame.taken_at.timestamp())

    todo = [
        i for i in every
        if (i.frame.id, i.jar_id) not in labels and (i.frame.id, i.jar_id) not in skip
        and (jar_id is None or i.jar_id == jar_id)
    ]
    if not todo:
        return None
    best = min(todo, key=rank)
    if best.fed_at and best.bucket is not None:
        # The first frame of that half hour, so labels sit at even steps.
        for item in todo:
            if (item.jar_id == best.jar_id and item.fed_at == best.fed_at
                    and item.bucket == best.bucket):
                return item
    return best


def item_for(session: Session, frame: BoxFrame, jar_id: int) -> Item | None:
    roi = frame_rois(frame).get(jar_id)
    if roi is None:
        return None
    return Item(frame, jar_id, _feed_before(_feeds(session).get(jar_id, []), frame.taken_at), roi)


# --- how far along ---------------------------------------------------------------------


@dataclass
class JarProgress:
    jar: Jar
    frames: int = 0
    labelled: int = 0
    unreadable: int = 0
    rises: int = 0
    rule_checked: int = 0
    rule_agrees: int = 0

    @property
    def ready(self) -> bool:
        return self.rises >= TARGET_RISES

    @property
    def rule_score(self) -> int | None:
        """Per cent of labelled frames the reader got within AGREE_WITHIN."""
        return round(100 * self.rule_agrees / self.rule_checked) if self.rule_checked else None


@dataclass
class Progress:
    collecting: bool
    kept_frames: int
    since: datetime | None
    jars: list[JarProgress] = field(default_factory=list)
    target_rises: int = TARGET_RISES
    #: Kept photographs left out because the box did not look normal, by why.
    left_out: dict[str, int] = field(default_factory=dict)

    @property
    def labelled(self) -> int:
        return sum(j.labelled for j in self.jars)

    @property
    def ready(self) -> bool:
        return bool(self.jars) and all(j.ready for j in self.jars)


def progress(session: Session) -> Progress:
    every = items(session)
    labels = _labels(session)
    readings = {
        (r.frame_id, r.jar_id): r
        for r in session.scalars(select(RiseReading).where(RiseReading.frame_id.is_not(None)))
    }
    jars = {j.id: j for j in session.scalars(select(Jar).where(Jar.archived.is_(False)))}
    per: dict[int, JarProgress] = {}
    buckets: dict[tuple[int, datetime], set[int]] = {}
    for item in every:
        p = per.setdefault(item.jar_id, JarProgress(jars[item.jar_id]))
        p.frames += 1
        row = labels.get((item.frame.id, item.jar_id))
        if row is None:
            continue
        p.labelled += 1
        if row.level is None:
            p.unreadable += 1
            continue
        if item.bucket is not None and item.fed_at:
            buckets.setdefault((item.jar_id, item.fed_at), set()).add(item.bucket)
        reading = readings.get((item.frame.id, item.jar_id))
        if reading is not None:
            p.rule_checked += 1
            p.rule_agrees += abs(reading.level - row.level) <= AGREE_WITHIN
    for (jar_id, _), seen in buckets.items():
        if len(seen) >= RISE_BUCKETS:
            per[jar_id].rises += 1
    since = session.scalar(select(BoxFrame.taken_at).where(BoxFrame.kept.is_(True)).order_by(BoxFrame.taken_at).limit(1))
    kept = len({i.frame.id for i in every})
    left_out: dict[str, int] = {}
    in_set = {i.frame.id for i in every}
    for frame_id, reason in session.execute(
        select(BoxFrame.id, BoxFrame.unusual).where(BoxFrame.kept.is_(True), BoxFrame.unusual.is_not(None))
    ):
        if frame_id not in in_set:
            left_out[reason] = left_out.get(reason, 0) + 1
    return Progress(
        collecting=collecting(session), kept_frames=kept, since=since,
        jars=sorted(per.values(), key=lambda p: p.jar.name), left_out=left_out,
    )


# --- pictures ------------------------------------------------------------------------------


def crop(frame: BoxFrame, roi: tuple[float, float, float, float], height: int = 480) -> Image.Image:
    """The inside of one jar's box, scaled to `height`: its bottom edge is
    level 0, its top level 1."""
    image = Image.open(box.frame_file(frame))
    image.load()
    x, y, w, h = roi
    width, full = image.size
    piece = image.convert("RGB").crop(
        (round(x * width), round(y * full), round((x + w) * width), round((y + h) * full))
    )
    scale = height / max(piece.height, 1)
    return piece.resize((max(1, round(piece.width * scale)), height), Image.Resampling.LANCZOS)


def crop_jpeg(frame: BoxFrame, roi: tuple[float, float, float, float]) -> bytes:
    out = io.BytesIO()
    crop(frame, roi).save(out, format="JPEG", quality=90)
    return out.getvalue()


# --- the export -------------------------------------------------------------------------


COLUMNS = [
    "frame_id", "file", "crop", "taken_at_utc", "jar_id", "jar_name", "roi_x", "roi_y", "roi_w", "roi_h",
    "label_level", "label_unreadable", "label_source", "rule_level", "rule_confidence", "rule_band",
    "fed_at_utc", "minutes_since_feed", "box_state",
]

README = """Zakvaska rise training set
==========================

frames/<frame_id>.jpg   the box camera's photograph, as taken
crops/<frame>_<jar>.jpg the inside of one jar's box, scaled to 480 px high:
                        its bottom edge is level 0, its top level 1
labels.csv              one row per jar per frame (see below)
feeds.csv               every feed of the jars in the set

labels.csv
  label_level       where a person said the starter's top was, 0..1 up the
                    jar's box; empty when unlabelled
  label_unreadable  1 when the person looked and could not tell
  rule_level, rule_confidence, rule_band
                    what Zakvaska's own reader (rise_vision.py) said
  roi_x..roi_h      the jar's box as fractions of the frame, origin top left
  minutes_since_feed  from that jar's feed before the frame
  box_state         empty when the box looked normal; else why it did not
                    (dark, moved, busy, baker). Those rows are labelled ones
                    only, kept so no label is lost; leave them out to train.

Times are UTC. A crop's level is (480 - y) / 480 for a pixel row y.
"""


def export_zip(session: Session, now: datetime, *, unlabelled: bool = False) -> Path:
    """Write the set to a temporary zip and return its path (the caller
    removes it). Only labelled frames, unless `unlabelled`."""
    labels = _labels(session)
    jars = {j.id: j.name for j in session.scalars(select(Jar))}
    readings = {
        (r.frame_id, r.jar_id): r
        for r in session.scalars(select(RiseReading).where(RiseReading.frame_id.is_not(None)))
    }
    chosen = [
        i for i in items(session, unusual=True)
        if (i.frame.unusual is None and unlabelled) or (i.frame.id, i.jar_id) in labels
    ]
    handle = tempfile.NamedTemporaryFile(prefix="zakvaska-rise-set-", suffix=".zip", delete=False)
    handle.close()
    path = Path(handle.name)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("README.txt", README)
        rows = io.StringIO()
        writer = csv.writer(rows)
        writer.writerow(COLUMNS)
        written: set[int] = set()
        for item in chosen:
            frame = item.frame
            try:
                source = box.frame_file(frame)
                if not source.is_file():
                    continue
                crop_name = f"crops/{frame.id}_{item.jar_id}.jpg"
                archive.writestr(crop_name, crop_jpeg(frame, item.roi))
            except (OSError, box.BoxError):
                continue
            if frame.id not in written:
                archive.write(source, f"frames/{frame.id}.jpg")
                written.add(frame.id)
            row = labels.get((frame.id, item.jar_id))
            reading = readings.get((frame.id, item.jar_id))
            since = item.since_feed
            writer.writerow([
                frame.id, f"frames/{frame.id}.jpg", crop_name, frame.taken_at.isoformat(),
                item.jar_id, jars.get(item.jar_id, ""), *[round(v, 4) for v in item.roi],
                "" if row is None or row.level is None else row.level,
                1 if row is not None and row.level is None else 0,
                "" if row is None else row.source,
                "" if reading is None else reading.level,
                "" if reading is None else reading.confidence,
                "" if reading is None or reading.band is None else reading.band,
                "" if item.fed_at is None else item.fed_at.isoformat(),
                "" if since is None else round(since.total_seconds() / 60, 1),
                frame.unusual or "",
            ])
        archive.writestr("labels.csv", rows.getvalue())
        feeds = io.StringIO()
        fw = csv.writer(feeds)
        fw.writerow(["jar_id", "jar_name", "fed_at_utc", "starter_g", "flour_g", "water_g"])
        in_set = {i.jar_id for i in chosen}
        for feed in session.scalars(select(Feeding).where(Feeding.jar_id.in_(in_set)).order_by(Feeding.fed_at)):
            fw.writerow([feed.jar_id, jars.get(feed.jar_id, ""), feed.fed_at.isoformat(),
                         feed.starter_g, feed.flour_g, feed.water_g])
        archive.writestr("feeds.csv", feeds.getvalue())
        archive.writestr("manifest.json", json.dumps({
            "made_at_utc": now.isoformat(), "frames": len(written),
            "rows": len(chosen), "labelled": sum(1 for i in chosen if (i.frame.id, i.jar_id) in labels),
        }, indent=2))
    return path

