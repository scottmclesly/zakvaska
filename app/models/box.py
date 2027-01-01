"""The proofing box: its thermometers, its camera, and what they saw.

Station 2 is a box the jars live in, with a node of its own: an air
temperature and humidity sensor, five probe thermometers, a camera looking
at the jars against a light pad, and a heater on a smart plug. This is what
of all that is written down.

- `Probe` is one DS18B20, known by the address burned into it (`rom`), with
  the offset found for it in an ice bath and, if it is stuck to a jar, which.
- `BoxReading` is the air in the box at one moment; `ProbeReading` is each
  probe at that moment, **as the probe gave it**. The offset is applied when
  a reading is used, so calibrating a probe later corrects its past too.
- `BoxFrame` is one photograph, kept as a file under the data directory.
- `JarRoi` is where a jar is in the picture: a box drawn round the inside of
  it, as fractions of the frame, so a change of resolution moves nothing.
- `RiseReading` is how high the starter stood in a jar in one frame, as a
  fraction of that box, bottom to top. Percent rise is worked out against
  the first reading after a feed, when it is asked for.
- `RiseLabel` is where a person (or the assistant) says the starter's top
  really was in one jar in one frame: the truth a reader is tuned and a
  model is trained against (`services/rise_dataset.py`).

- `BoxTube` is a sample tube's place in the picture and the two bands the
  camera learnt on it; `TubeReading` what one photograph showed there, and
  `TubeSample` one stay of a sample in the tube, and whose dough it is
  (`services/tubes.py`).

Readings arrive every half minute and are kept every five (see
`services/box.py`); the frames are thinned as they age. None of the ids here
are database foreign keys to `jar`, for the reason in CLAUDE.md.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, created_at_column, utcnow
from app.models.types import UtcDateTime


class Probe(Base):
    __tablename__ = "probe"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # The DS18B20's own 64-bit address, as sixteen lower-case hex digits.
    rom: Mapped[str] = mapped_column(String(16), nullable=False, unique=True)
    label: Mapped[str | None] = mapped_column(String(40))
    # The jar it is taped to, if it is; null for one hanging in the air.
    jar_id: Mapped[int | None] = mapped_column(Integer, index=True)
    # Added to what the probe says. Found in an ice bath: 0 - what it read.
    offset_c: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    calibrated_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at = created_at_column()

    def corrected(self, raw_c: float) -> float:
        return raw_c + self.offset_c


class BoxReading(Base):
    __tablename__ = "box_reading"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    taken_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=utcnow, index=True
    )
    device: Mapped[str | None] = mapped_column(String(64))
    air_c: Mapped[float | None] = mapped_column(Float)
    rh_pct: Mapped[float | None] = mapped_column(Float)

    probes: Mapped[list[ProbeReading]] = relationship(
        back_populates="reading", cascade="all, delete-orphan"
    )


class ProbeReading(Base):
    __tablename__ = "probe_reading"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    box_reading_id: Mapped[int] = mapped_column(
        ForeignKey("box_reading.id", ondelete="CASCADE"), nullable=False, index=True
    )
    probe_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    # Uncorrected: see the module docstring.
    celsius: Mapped[float] = mapped_column(Float, nullable=False)

    reading: Mapped[BoxReading] = relationship(back_populates="probes")


class BoxFrame(Base):
    __tablename__ = "box_frame"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    taken_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=utcnow, index=True
    )
    device: Mapped[str | None] = mapped_column(String(64))
    # Relative to the box directory in the data dir: "20261201/143000.jpg".
    path: Mapped[str] = mapped_column(String(120), nullable=False)
    width: Mapped[int] = mapped_column(Integer, nullable=False)
    height: Mapped[int] = mapped_column(Integer, nullable=False)
    # Kept for the training set: never thinned (services/rise_dataset.py).
    kept: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Where every jar's box was when it was taken, as JSON {jar_id: [x, y, w, h]},
    # so a box redrawn later does not change what an old frame shows.
    rois_json: Mapped[str | None] = mapped_column(Text)
    # Null when the box looked normal; else why not (services/box_track.py:
    # dark, moved, busy, baker). Such a frame is read for nothing and is not
    # in the training set's queue.
    unusual: Mapped[str | None] = mapped_column(String(16))
    # Who said so: "auto" or "baker". "baker" with no reason is the baker
    # saying a frame the app left out was normal after all.
    unusual_by: Mapped[str | None] = mapped_column(String(16))
    # How the jars were found: {"camera": [dx, dy], "score": .., "busy": ..}.
    track_json: Mapped[str | None] = mapped_column(Text)


class JarRoi(Base):
    __tablename__ = "jar_roi"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jar_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    # Fractions of the frame, origin top left. The box is the *inside* of
    # the jar: its bottom edge is the jar's floor, its top the rim.
    x: Mapped[float] = mapped_column(Float, nullable=False)
    y: Mapped[float] = mapped_column(Float, nullable=False)
    w: Mapped[float] = mapped_column(Float, nullable=False)
    h: Mapped[float] = mapped_column(Float, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, default=utcnow)
    # The photograph the box was drawn on: what later ones are matched to
    # (services/box_track.py). A plain integer, like every pointer at a frame.
    frame_id: Mapped[int | None] = mapped_column(Integer)


class RiseReading(Base):
    __tablename__ = "rise_reading"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jar_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    # The frame it was read from, while that frame is still kept.
    frame_id: Mapped[int | None] = mapped_column(Integer)
    taken_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, index=True)
    # How far up the jar's box the starter's top stands: 0 the floor, 1 the rim.
    level: Mapped[float] = mapped_column(Float, nullable=False)
    # 0 to 1: how clean the edge was. A smeared or fogged jar reads low.
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    # Where the black feeding band is, on the same scale, if one was seen.
    band: Mapped[float | None] = mapped_column(Float)


class RiseLabel(Base):
    __tablename__ = "rise_label"
    __table_args__ = (UniqueConstraint("frame_id", "jar_id", name="uq_rise_label_frame_jar"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    frame_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    jar_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    # Where the starter's top really was, on RiseReading's scale; null when
    # whoever looked could not tell (fogged, hidden, jar out of its box).
    level: Mapped[float | None] = mapped_column(Float)
    # "baker" or "assistant".
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="baker")
    labelled_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, default=utcnow)


class BoxTube(Base):
    """A sample tube, by where it stands in the box's photograph."""

    __tablename__ = "box_tube"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    # Fractions of the frame: the lit part of the tube, from its inside
    # floor to above its upper band.
    x: Mapped[float] = mapped_column(Float, nullable=False)
    y: Mapped[float] = mapped_column(Float, nullable=False)
    w: Mapped[float] = mapped_column(Float, nullable=False)
    h: Mapped[float] = mapped_column(Float, nullable=False)
    # The photograph the box was drawn on, as a jar's is.
    frame_id: Mapped[int | None] = mapped_column(Integer)
    # The two bands, learnt the last time the tube stood empty in view
    # (`tube_vision.Marks`): shares of the box from its top. Null until then.
    zero: Mapped[float | None] = mapped_column(Float)
    full: Mapped[float | None] = mapped_column(Float)
    thick: Mapped[float | None] = mapped_column(Float)
    marks_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at = created_at_column()


class TubeReading(Base):
    __tablename__ = "tube_reading"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tube_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    frame_id: Mapped[int | None] = mapped_column(Integer)
    taken_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, index=True)
    # empty, sample, absent or unmarked (`services/tube_vision.py`).
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    # For a sample, in band units: 0 the fill line, 1 double. As read: the
    # rise is worked out against the sample's own first levels when asked.
    level: Mapped[float | None] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    # Where the two edges the level was measured between stood on this
    # photograph, as fractions of its height: the fill line and double. The
    # tube's marks moved to where its upper band really was, so these are
    # what the page draws. Null when no edges were in it (and before 1.46.0).
    zero_y: Mapped[float | None] = mapped_column(Float)
    full_y: Mapped[float | None] = mapped_column(Float)


class TubeLabel(Base):
    """Where the dough's top really was in one tube on one photograph, by
    the baker: the tube's line on The box page, dragged. A jar's `RiseLabel`
    for a tube. The `TubeReading` keeps what the reader said."""

    __tablename__ = "tube_label"
    __table_args__ = (UniqueConstraint("frame_id", "tube_id", name="uq_tube_label_frame_tube"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    frame_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    tube_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    # In band units, like `TubeReading.level`.
    level: Mapped[float] = mapped_column(Float, nullable=False)
    labelled_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, default=utcnow)


class TubeSample(Base):
    """One stay of a sample in a tube: from the photograph that first showed
    dough in it to the one that showed it gone."""

    __tablename__ = "tube_sample"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tube_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    placed_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, index=True)
    removed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # Whose dough it is: the step of a bake it was taken at. Plain integers.
    # Null for a sample nobody has claimed.
    bake_id: Mapped[int | None] = mapped_column(Integer, index=True)
    stage_log_id: Mapped[int | None] = mapped_column(Integer, index=True)
    # Who said whose it is: "auto" (the step that was waiting) or "baker".
    linked_by: Mapped[str | None] = mapped_column(String(16))
    # What the baker calls what is in it ("Wheat levain"). It is the
    # sample's, not the tube's: it goes when the sample is taken out.
    label: Mapped[str | None] = mapped_column(String(60))

    @property
    def is_open(self) -> bool:
        return self.removed_at is None
