"""An ingredient: what is in a bag, a bin or a bottle.

Three things hang off it. An NFC tag stuck to its container, so tapping the
flour says "flour" (`nfc_uid`; a jar's tag says which *starter*, this says
which *stuff*). The scale's own food menu, which is this list, in this
order, sent to the scale whenever it changes. And what a jar expects to be
fed, which is how the feeding station can tell bread flour from rye before
it goes in.

The name is at most 20 characters because that is what the scale shows. The
eleven figures are nutrition per 100 g, there because the scale's menu
carries them; nothing in the notebook uses them.

It is also a **supply**: one row per product, not per bag. The tag is a
reusable fob that moves from one bag of a product to the next, so buying a
new bag is a stock event (`IngredientStockEvent`) and never touches the tag.
`product_name` is the long name for everywhere but the scale. What is on
hand is worked out, never stored: `app/services/supplies.py`.
"""

from __future__ import annotations

import json
from datetime import date, datetime

from sqlalchemy import Boolean, Date, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column, utcnow
from app.models.types import UtcDateTime

#: What the scale shows of a name.
NAME_MAX = 20
#: The long name, for everywhere that is not the scale's screen.
PRODUCT_NAME_MAX = 120
#: The eleven figures, in the order the scale takes them.
FIGURES = (
    "calories", "protein", "fat", "saturated_fat", "trans_fat", "carbs",
    "fiber", "sugars", "cholesterol", "sodium", "iron",
)


class Ingredient(Base):
    __tablename__ = "ingredient"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(NAME_MAX), nullable=False, unique=True)
    # flour, water, levain, salt, sweetener, fat or other: the same words as
    # a recipe ingredient's role.
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="other")
    # Its place in the list, which is its place on the scale.
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # The tag on its container: lower-case hex, as the reader gives it.
    nfc_uid: Mapped[str | None] = mapped_column(String(32), index=True, unique=True)
    calories: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    protein: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    fat: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    saturated_fat: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    trans_fat: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    carbs: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    fiber: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sugars: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cholesterol: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sodium: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    iron: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at = created_at_column()

    # --- the product, as a supply ---
    product_name: Mapped[str | None] = mapped_column(String(PRODUCT_NAME_MAX))
    brand: Mapped[str | None] = mapped_column(String(80))
    # Digits only, a 12-digit UPC-A kept as its 13-digit EAN form
    # (`supplies.normalise_barcode`), so one product is one barcode.
    barcode: Mapped[str | None] = mapped_column(String(14), index=True, unique=True)
    # Net weight of one package, which is what "bought one" adds.
    package_g: Mapped[float | None] = mapped_column(Float)
    notes: Mapped[str | None] = mapped_column(Text)
    # Its picture (`photo.id`). A plain integer, like every new pointer.
    photo_id: Mapped[int | None] = mapped_column(Integer)
    # The colour the feeding station paints it in, "#rrggbb". None is the
    # default for its kind (`app/data/station.py`, `station.look_of`).
    colour: Mapped[str | None] = mapped_column(String(7))
    # What is worth knowing about it, by role (`supplies.SPEC_FIELDS`). JSON.
    specs: Mapped[str | None] = mapped_column(Text)
    # Where its details were looked up, and the answer exactly as it came,
    # so the same barcode is never looked up twice.
    lookup_source: Mapped[str | None] = mapped_column(String(32))
    lookup_json: Mapped[str | None] = mapped_column(Text)
    # Low when this many days are left, or this many grams.
    reorder_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=7, server_default="7"
    )
    reorder_min_g: Mapped[float | None] = mapped_column(Float)
    # What the fob looks like ("red fob"), to tell one from another.
    tag_label: Mapped[str | None] = mapped_column(String(24))

    @property
    def title(self) -> str:
        """What to call it anywhere there is room."""
        return self.product_name or self.name

    @property
    def spec(self) -> dict[str, str]:
        try:
            read = json.loads(self.specs) if self.specs else {}
        except ValueError:
            return {}
        return read if isinstance(read, dict) else {}

    def figures(self) -> dict[str, float]:
        return {name: getattr(self, name) for name in FIGURES}

    def __repr__(self) -> str:
        return f"Ingredient(name={self.name!r}, role={self.role!r})"


PURCHASE, COUNT, ADJUST = "purchase", "count", "adjust"
STOCK_KINDS = (PURCHASE, COUNT, ADJUST)


class IngredientStockEvent(Base):
    """Stock coming in, or being put right. What goes *out* is not here: it
    is read from the feedings and bakes already in the notebook.

    A `purchase` adds `grams`. A `count` says "there is this much left" and
    is where the sum starts again. An `adjust` is a signed correction: minus
    for a spill, plus for a bag found at the back of the cupboard.
    """

    __tablename__ = "ingredient_stock_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ingredient_id: Mapped[int] = mapped_column(
        ForeignKey("ingredient.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    grams: Mapped[float] = mapped_column(Float, nullable=False)
    packages: Mapped[float | None] = mapped_column(Float)
    price: Mapped[float | None] = mapped_column(Float)
    store: Mapped[str | None] = mapped_column(String(80))
    best_by: Mapped[date | None] = mapped_column(Date)
    at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, default=utcnow, index=True)
    note: Mapped[str | None] = mapped_column(Text)
    created_at = created_at_column()

    def __repr__(self) -> str:
        return f"IngredientStockEvent({self.kind} {self.grams} g of {self.ingredient_id})"
