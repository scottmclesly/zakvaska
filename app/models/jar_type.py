"""A kind of jar, and what it weighs empty.

The feeding station works out what is *in* a jar by taking the jar's own
weight off the scale's reading, so it has to know that weight. Jars of one
kind weigh about the same, which is what a type is for: weigh one 40 oz
wide-mouth and the next one starts from a good guess. A jar can still carry
its own figure (`Jar.empty_g`), which wins.
"""

from __future__ import annotations

from sqlalchemy import Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column


class JarType(Base):
    __tablename__ = "jar_type"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    # Grams, with whatever the jar wears on the scale during a feed (its
    # silicone base, not its cloth cover). Null until one has been weighed.
    empty_g: Mapped[float | None] = mapped_column(Float)
    created_at = created_at_column()

    def __repr__(self) -> str:
        return f"JarType(name={self.name!r}, empty_g={self.empty_g!r})"


class JarFeedFlour(Base):
    """One flour in a jar's usual feed, in the order it goes in.

    Most jars have one row. A jar fed on a blend has one per flour, and the
    feeding station weighs them one after another.
    """

    __tablename__ = "jar_feed_flour"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jar_id: Mapped[int] = mapped_column(
        ForeignKey("jar.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    flour_type: Mapped[str] = mapped_column(String(80), nullable=False)
    grams: Mapped[float] = mapped_column(Float, nullable=False)
    # Which ingredient this is (`ingredient.id`), so its tag can be checked
    # when it goes in. Null means "whichever ingredient has this name".
    ingredient_id: Mapped[int | None] = mapped_column(Integer)

    def __repr__(self) -> str:
        return f"JarFeedFlour(jar_id={self.jar_id!r}, {self.flour_type!r}, {self.grams})"
