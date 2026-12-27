"""A brew of kvas: its ratios, its steps, and what was read off it.

Tables of its own rather than a kind of bake, so a loaf's lists, its
measurements and its stickers never meet a bottle. Its steps are shaped as a
bake's are (`models/steps.py`).

The ratios live on the brew itself. There is no recipe behind it: brewing
one again copies them.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Boolean, Enum, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.data import kvas as words
from app.models.base import Base, created_at_column
from app.models.enums import BakeStatus, BubbleLevel
from app.models.steps import WrittenStep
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
    #: The brew this one was poured into, where the two are followed as one.
    #: A plain integer, as every pointer added to a table in place is.
    joined_id: Mapped[int | None] = mapped_column(Integer)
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
    joined: Mapped[Brew | None] = relationship(
        primaryjoin="foreign(Brew.joined_id) == remote(Brew.id)", viewonly=True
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

    @property
    def is_written(self) -> bool:
        """Whether anything is written down of how it turned out."""
        return bool(self.rating or self.taste or self.fizz or self.next_time)

    def step(self, key: str) -> BrewStep | None:
        return next((one for one in self.stage_logs if one.step_key == key), None)


class BrewStep(WrittenStep, Base):
    __tablename__ = "brew_step"

    brew_id: Mapped[int] = mapped_column(
        ForeignKey("brew.id", ondelete="CASCADE"), nullable=False, index=True
    )
    brew: Mapped[Brew] = relationship(back_populates="stage_logs")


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
