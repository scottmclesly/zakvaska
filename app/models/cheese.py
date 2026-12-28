"""The cheeses of the recipe book, and a batch of cheese or kefir: what went
in, its steps, what was read off it, and what came out.

Tables of its own, as a brew of kvas has. Its steps are shaped as a bake's
are (`models/steps.py`). A batch copies the figures of the recipe version it
was made from, so what it was made to is always on the batch itself.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Enum, Float, ForeignKey, Integer, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.data import cheese as words
from app.models.base import Base, created_at_column
from app.models.enums import BakeStatus
from app.models.steps import WrittenStep
from app.models.types import UtcDateTime


class Reads:
    """What the figures say between them, the same for a recipe's version, a
    batch and the planner's `Mix`."""

    @property
    def method(self) -> str:
        """How the milk is set: `words.SOUR`, `RENNET` or `ACID`."""
        if self.rennet:
            return words.RENNET
        return words.ACID if self.culture == words.NONE and self.acid else words.SOUR

    @property
    def coagulant(self) -> str:
        """The key in `words.COAGULANTS` of what sets it."""
        return {words.RENNET: "rennet", words.ACID: self.acid}.get(self.method, self.culture)

    @property
    def coagulant_label(self) -> str:
        return words.COAGULANTS[self.coagulant].label

    @property
    def kind_label(self) -> str:
        return words.KINDS[self.kind].label

    @property
    def milk_label(self) -> str:
        return words.MILKS.get(self.milk or "", "Milk")

    @property
    def shape(self) -> str:
        """How the finished cheese is drawn (partials/cheese_type.html)."""
        if self.kind == words.KEFIR:
            return "glass"
        if self.finish:
            return {"stretch": "ball", "cream": "creamed"}[self.finish]
        if self.method == words.ACID:
            return "block" if self.pressed else "basket"
        if self.pressed:
            if self.method == words.SOUR:
                return "wheel"
            return "round" if self.warm_c and self.warm_c > 40 else "log"
        return "curds"


class Figures(Reads):
    """What a cheese is made to: a recipe's version and a batch alike."""

    #: Keys of `app/data/cheese.py`: KINDS, CULTURES (or "none") and MILKS.
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    culture: Mapped[str] = mapped_column(String(16), nullable=False)
    milk: Mapped[str | None] = mapped_column(String(16))
    #: Milk, in litres, and grams of culture to each.
    litres: Mapped[float] = mapped_column(Float, nullable=False)
    culture_per_l: Mapped[float] = mapped_column(Float, nullable=False)
    #: Set by rennet. How much is the packet's to say, never the recipe's.
    rennet: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    #: A key of ACIDS, and grams of it to a litre.
    acid: Mapped[str | None] = mapped_column(String(16))
    acid_per_l: Mapped[float | None] = mapped_column(Float)

    #: Where the milk sets; what it is heated to for an acid.
    temp_c: Mapped[float] = mapped_column(Float, nullable=False)
    #: Where the rennet goes in, if that is cooler.
    add_c: Mapped[float | None] = mapped_column(Float)
    #: Minutes held at `temp_c` before the acid.
    hold_min: Mapped[int | None] = mapped_column(Integer)
    # The baker's own hours; None is the usual ones.
    set_h: Mapped[float | None] = mapped_column(Float)
    drain_h: Mapped[float | None] = mapped_column(Float)
    press_h: Mapped[float | None] = mapped_column(Float)
    #: How hot the curd is warmed, or None when it is not, and for how long.
    warm_c: Mapped[float | None] = mapped_column(Float)
    warm_min: Mapped[int | None] = mapped_column(Integer)
    #: Minutes the warmed curd then cools in its whey, or None when it is
    #: ladled out warm.
    cool_min: Mapped[int | None] = mapped_column(Integer)
    pressed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    #: Percent of the drained curd, or else grams to a litre of milk.
    salt_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    salt_per_l: Mapped[float | None] = mapped_column(Float)
    #: Garlic, herbs: whatever else goes in.
    flavour: Mapped[str | None] = mapped_column(String(120))
    #: A key of FINISHES, and grams of cream to a litre of milk.
    finish: Mapped[str | None] = mapped_column(String(16))
    cream_per_l: Mapped[float | None] = mapped_column(Float)
    #: Days in the fridge, where that is not the usual.
    keeps_days: Mapped[int | None] = mapped_column(Integer)


class CheeseRecipe(Base):
    """A cheese in the recipe book. Apart from the breads' own tables on
    purpose: it is amounts to a volume of milk, never baker's percentages,
    and nothing that plans or compares bread can meet it."""

    __tablename__ = "cheese_recipe"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: Which one of `app/data/cheese_recipes.py` it began as, if any.
    key: Mapped[str | None] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    about: Mapped[str | None] = mapped_column(Text)
    #: 1 easy to 3 hard.
    difficulty: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    source: Mapped[str | None] = mapped_column(String(200))
    source_ref: Mapped[str | None] = mapped_column(String(300))
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at = created_at_column()

    versions: Mapped[list[CheeseRecipeVersion]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan", order_by="CheeseRecipeVersion.version"
    )

    @property
    def latest(self) -> CheeseRecipeVersion:
        return self.versions[-1]


class CheeseRecipeVersion(Figures, Base):
    __tablename__ = "cheese_recipe_version"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[int] = mapped_column(
        ForeignKey("cheese_recipe.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at = created_at_column()

    recipe: Mapped[CheeseRecipe] = relationship(back_populates="versions")

    @property
    def label(self) -> str:
        return f"v{self.version}"


class Cheese(Figures, Base):
    __tablename__ = "cheese"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: The version it was made from, and the batch it was made again from.
    #: Plain integers, as every pointer added to a table in place is.
    recipe_version_id: Mapped[int | None] = mapped_column(Integer, index=True)
    from_id: Mapped[int | None] = mapped_column(Integer)
    #: What one vessel holds, for a batch that needs more than one.
    vessel_l: Mapped[float | None] = mapped_column(Float)
    #: Litres one tablet of the rennet used sets.
    tablet_l: Mapped[float | None] = mapped_column(Float)
    #: Stands in the proofing box, whose readings are then its temperature.
    in_box: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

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
    recipe_version: Mapped[CheeseRecipeVersion | None] = relationship(
        primaryjoin="foreign(Cheese.recipe_version_id) == CheeseRecipeVersion.id", viewonly=True
    )
    checks: Mapped[list[CheeseCheck]] = relationship(
        back_populates="cheese", cascade="all, delete-orphan", order_by="CheeseCheck.at"
    )

    @property
    def label(self) -> str:
        made = self.recipe_version
        return f"{made.recipe.name if made else self.kind_label} {self.id}"

    @property
    def at(self) -> datetime:
        return self.started_at or self.created_at

    @property
    def is_written(self) -> bool:
        """Whether anything is written down of how it turned out."""
        return bool(self.rating or self.taste or self.texture or self.next_time)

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
