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
"""

from __future__ import annotations

from sqlalchemy import Boolean, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column

#: What the scale shows of a name.
NAME_MAX = 20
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

    def figures(self) -> dict[str, float]:
        return {name: getattr(self, name) for name in FIGURES}

    def __repr__(self) -> str:
        return f"Ingredient(name={self.name!r}, role={self.role!r})"
