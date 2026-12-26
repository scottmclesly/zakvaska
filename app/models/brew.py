"""A brew of kvas: its ratios, its steps, and what was read off it.

Tables of its own rather than a kind of bake, so a loaf's lists, its
measurements and its stickers never meet a bottle. A `BrewStep` answers to
the same names as a `BakeStageLog`, which is what lets the running sheet,
the Now panel, the day chart and `services/followalong.py` serve both.

The ratios live on the brew itself. There is no recipe behind it: brewing
one again copies them.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Enum, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.data import kvas as words
from app.models.base import Base, created_at_column
from app.models.enums import BakeStatus, BubbleLevel
from app.models.types import UtcDateTime

if TYPE_CHECKING:
    from app.models.jar import Jar


def _enum(python_enum: type) -> Enum:
    return Enum(python_enum, native_enum=False, validate_strings=True, length=16)


class Brew(Base):
    __tablename__ = "brew"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: Keys of `app/data/kvas.py`: STYLES, CULTURES, SOURNESS.
    style: Mapped[str] = mapped_column(String(16), nullable=False)
    culture: Mapped[str] = mapped_column(String(16), nullable=False)
    sourness: Mapped[str] = mapped_column(String(16), nullable=False)
    #: The jar the starter came from. A plain integer, like every new
    #: pointer at `jar`.
    jar_id: Mapped[int | None] = mapped_column(Integer, index=True)

    litres: Mapped[float] = mapped_column(Float, nullable=False)
    #: What came through the strainer, once measured: the sugar and the
    #: culture are weighed for this.
    strained_l: Mapped[float | None] = mapped_column(Float)
    # Grams to a litre.
    grist_per_l: Mapped[float] = mapped_column(Float, nullable=False)
    sugar_per_l: Mapped[float] = mapped_column(Float, nullable=False)
    culture_per_l: Mapped[float] = mapped_column(Float, nullable=False)

    temp_c: Mapped[float] = mapped_column(Float, nullable=False)
    #: Stands in the proofing box, whose readings are then its temperature.
    in_box: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    #: Fresh bread the crusts are dried from, and how hot; None for crusts
    #: that were dry already.
    bread_g: Mapped[float | None] = mapped_column(Float)
    dry_temp_c: Mapped[float | None] = mapped_column(Float)
    #: Rye malt steeped along with the crusts, in all; None for none.
    malt_g: Mapped[float | None] = mapped_column(Float)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    status: Mapped[BakeStatus] = mapped_column(
        _enum(BakeStatus), nullable=False, default=BakeStatus.PLANNED
    )
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    rating: Mapped[int | None] = mapped_column(Integer)
    taste: Mapped[str | None] = mapped_column(String(120))
    fizz: Mapped[str | None] = mapped_column(String(120))
    next_time: Mapped[str | None] = mapped_column(Text)
    created_at = created_at_column()

    jar: Mapped[Jar | None] = relationship(
        primaryjoin="foreign(Brew.jar_id) == Jar.id", viewonly=True
    )
    stage_logs: Mapped[list[BrewStep]] = relationship(
        back_populates="brew", cascade="all, delete-orphan", order_by="BrewStep.seq"
    )
    checks: Mapped[list[BrewCheck]] = relationship(
        back_populates="brew", cascade="all, delete-orphan", order_by="BrewCheck.at"
    )

    @property
    def label(self) -> str:
        return f"Kvas {self.id}"

    @property
    def style_label(self) -> str:
        return words.STYLES[self.style].label

    @property
    def culture_label(self) -> str:
        return words.CULTURES[self.culture].label

    @property
    def sourness_label(self) -> str:
        return words.SOURNESS[self.sourness][0]

    @property
    def at(self) -> datetime:
        return self.started_at or self.created_at

    @property
    def volume_l(self) -> float:
        return self.strained_l or self.litres

    def step(self, key: str) -> BrewStep | None:
        return next((one for one in self.stage_logs if one.step_key == key), None)


class BrewStep(Base):
    __tablename__ = "brew_step"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    brew_id: Mapped[int] = mapped_column(
        ForeignKey("brew.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    step_key: Mapped[str] = mapped_column(String(32), nullable=False)
    planned_min: Mapped[int | None] = mapped_column(Integer)
    planned_temp_c: Mapped[float | None] = mapped_column(Float)
    planned_start: Mapped[datetime | None] = mapped_column(UtcDateTime)
    hands_on: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    must_be_home: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    actual_start: Mapped[datetime | None] = mapped_column(UtcDateTime)
    actual_end: Mapped[datetime | None] = mapped_column(UtcDateTime)
    notes: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(String(16))

    brew: Mapped[Brew] = relationship(back_populates="stage_logs")

    # What only a loaf's step has, so the shared pages can ask.
    hold_until = None
    at_peak = None
    preheat_lead_min = None
    fold_sets = None
    fold_every_min = None
    lid_off_after_min = None

    @property
    def is_running(self) -> bool:
        return self.actual_start is not None and self.actual_end is None

    @property
    def is_done(self) -> bool:
        return self.actual_end is not None

    @property
    def actual_min(self) -> int | None:
        if self.actual_start is None or self.actual_end is None:
            return None
        return round((self.actual_end - self.actual_start).total_seconds() / 60)

    @property
    def planned_end(self) -> datetime | None:
        if self.planned_start is None or self.planned_min is None:
            return None
        return self.planned_start + timedelta(minutes=self.planned_min)

    @property
    def drift_min(self) -> int | None:
        actual = self.actual_min
        if actual is None or self.planned_min is None:
            return None
        return actual - self.planned_min


class BrewCheck(Base):
    """One look at a brew: whatever was read, tasted or felt that time."""

    __tablename__ = "brew_check"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    brew_id: Mapped[int] = mapped_column(
        ForeignKey("brew.id", ondelete="CASCADE"), nullable=False, index=True
    )
    at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    #: The step it was in, so a taste of the ferment is not read as one of
    #: the bottle.
    step_key: Mapped[str | None] = mapped_column(String(32))
    temp_c: Mapped[float | None] = mapped_column(Float)
    ph: Mapped[float | None] = mapped_column(Float)
    #: The vessel and all: only what it loses between two checks is used.
    weight_g: Mapped[float | None] = mapped_column(Float)
    bubbles: Mapped[BubbleLevel | None] = mapped_column(_enum(BubbleLevel))
    #: Keys of TASTES and FEELS.
    taste: Mapped[str | None] = mapped_column(String(16))
    feel: Mapped[str | None] = mapped_column(String(16))
    mould: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    brew: Mapped[Brew] = relationship(back_populates="checks")


class BrewIngredientUse(Base):
    """What a brew took out of the cupboard, as `BakeIngredientUse` is."""

    __tablename__ = "brew_ingredient_use"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    brew_id: Mapped[int] = mapped_column(
        ForeignKey("brew.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ingredient_id: Mapped[int] = mapped_column(
        ForeignKey("ingredient.id", ondelete="CASCADE"), nullable=False, index=True
    )
    grams: Mapped[float] = mapped_column(Float, nullable=False)
