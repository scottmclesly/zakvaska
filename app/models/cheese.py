"""A batch of fresh cheese or of kefir: what went in, its steps, what was
read off it, and what came out.

Tables of its own, as a brew of kvas has. Its steps are shaped as a bake's
are (`models/steps.py`). There is no recipe behind it: making one again
copies what is here.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Enum, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.data import cheese as words
from app.models.base import Base, created_at_column
from app.models.enums import BakeStatus
from app.models.steps import WrittenStep
from app.models.types import UtcDateTime


class Cheese(Base):
    __tablename__ = "cheese"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: Keys of `app/data/cheese.py`: KINDS and CULTURES.
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    culture: Mapped[str] = mapped_column(String(16), nullable=False)
    #: Milk, in litres, and grams of culture to each.
    litres: Mapped[float] = mapped_column(Float, nullable=False)
    culture_per_l: Mapped[float] = mapped_column(Float, nullable=False)
    #: What one vessel holds, for a batch that needs more than one.
    vessel_l: Mapped[float | None] = mapped_column(Float)

    temp_c: Mapped[float] = mapped_column(Float, nullable=False)
    #: Stands in the proofing box, whose readings are then its temperature.
    in_box: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The baker's own hours; None is the usual ones.
    set_h: Mapped[float | None] = mapped_column(Float)
    drain_h: Mapped[float | None] = mapped_column(Float)
    press_h: Mapped[float | None] = mapped_column(Float)
    #: How hot the curd is warmed, or None when it is not.
    warm_c: Mapped[float | None] = mapped_column(Float)
    pressed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: Percent of the drained curd.
    salt_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    #: Garlic, herbs: whatever else goes in.
    flavour: Mapped[str | None] = mapped_column(String(120))

    #: The drained curd and the whey, once measured.
    curd_g: Mapped[float | None] = mapped_column(Float)
    whey_l: Mapped[float | None] = mapped_column(Float)

    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    status: Mapped[BakeStatus] = mapped_column(
        Enum(BakeStatus, native_enum=False, validate_strings=True, length=16),
        nullable=False, default=BakeStatus.PLANNED,
    )
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    rating: Mapped[int | None] = mapped_column(Integer)
    taste: Mapped[str | None] = mapped_column(String(120))
    texture: Mapped[str | None] = mapped_column(String(120))
    next_time: Mapped[str | None] = mapped_column(Text)
    created_at = created_at_column()

    stage_logs: Mapped[list[CheeseStep]] = relationship(
        back_populates="cheese", cascade="all, delete-orphan", order_by="CheeseStep.seq"
    )
    checks: Mapped[list[CheeseCheck]] = relationship(
        back_populates="cheese", cascade="all, delete-orphan", order_by="CheeseCheck.at"
    )

    @property
    def kind_label(self) -> str:
        return words.KINDS[self.kind].label

    @property
    def label(self) -> str:
        return f"{self.kind_label} {self.id}"

    @property
    def culture_label(self) -> str:
        return words.CULTURES[self.culture].label

    @property
    def at(self) -> datetime:
        return self.started_at or self.created_at

    def step(self, key: str) -> CheeseStep | None:
        return next((one for one in self.stage_logs if one.step_key == key), None)


class CheeseStep(WrittenStep, Base):
    __tablename__ = "cheese_step"

    cheese_id: Mapped[int] = mapped_column(
        ForeignKey("cheese.id", ondelete="CASCADE"), nullable=False, index=True
    )
    cheese: Mapped[Cheese] = relationship(back_populates="stage_logs")


class CheeseCheck(Base):
    """One look at a batch: whatever was read, tasted or seen that time."""

    __tablename__ = "cheese_check"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cheese_id: Mapped[int] = mapped_column(
        ForeignKey("cheese.id", ondelete="CASCADE"), nullable=False, index=True
    )
    at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    #: The step it was in.
    step_key: Mapped[str | None] = mapped_column(String(32))
    temp_c: Mapped[float | None] = mapped_column(Float)
    ph: Mapped[float | None] = mapped_column(Float)
    #: Keys of LOOKS and TASTES.
    look: Mapped[str | None] = mapped_column(String(16))
    taste: Mapped[str | None] = mapped_column(String(16))
    #: Mould, pink or yellow patches, slime, a smell of yeast or ammonia.
    spoiled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    cheese: Mapped[Cheese] = relationship(back_populates="checks")


class CheeseIngredientUse(Base):
    """What a batch took out of the cupboard, as `BakeIngredientUse` is."""

    __tablename__ = "cheese_ingredient_use"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cheese_id: Mapped[int] = mapped_column(
        ForeignKey("cheese.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ingredient_id: Mapped[int] = mapped_column(
        ForeignKey("ingredient.id", ondelete="CASCADE"), nullable=False, index=True
    )
    grams: Mapped[float] = mapped_column(Float, nullable=False)
