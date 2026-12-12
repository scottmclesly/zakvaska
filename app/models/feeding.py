"""A feeding: starter + flour + water, in grams."""

from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, created_at_column, utcnow
from app.models.types import UtcDateTime

if TYPE_CHECKING:
    from app.models.jar import Jar


SOURCE_MANUAL = "manual"
SOURCE_SCALE = "scale"
#: Written by an AI assistant through the notebook's MCP endpoint
#: (app/services/assistant/). Shown as "by assistant" wherever the feed is.
SOURCE_ASSISTANT = "assistant"


class Feeding(Base):
    __tablename__ = "feeding"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    jar_id: Mapped[int] = mapped_column(
        ForeignKey("jar.id", ondelete="CASCADE"), nullable=False, index=True
    )

    fed_at: Mapped[datetime] = mapped_column(
        UtcDateTime, nullable=False, default=utcnow, index=True
    )

    # Grams throughout (CLAUDE.md). Float, not Integer: kitchen scales do
    # tenths, and 12.5 g of starter is a normal thing to write down.
    starter_g: Mapped[float] = mapped_column(Float, nullable=False)
    flour_g: Mapped[float] = mapped_column(Float, nullable=False)
    water_g: Mapped[float] = mapped_column(Float, nullable=False)

    flour_type: Mapped[str | None] = mapped_column(String(80))

    # Celsius in the database; displayed in the user's unit.
    water_temp_c: Mapped[float | None] = mapped_column(Float)
    ambient_temp_c: Mapped[float | None] = mapped_column(Float)

    notes: Mapped[str | None] = mapped_column(Text)

    # Which water went in (`ingredient.id`), so a supply of it runs down.
    # A plain integer added in place: this table is never rebuilt.
    water_ingredient_id: Mapped[int | None] = mapped_column(Integer)

    # Where the numbers came from: typed into the form ("manual"), weighed
    # at the feeding station ("scale"), or told to an AI assistant
    # ("assistant").
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SOURCE_MANUAL, server_default=SOURCE_MANUAL
    )
    # Who last changed it after it was written, and when: "assistant" for an
    # AI assistant's edit (services/jars.update_feeding). `source` keeps
    # saying how it was first written, so a weighed feed stays weighed.
    edited_by: Mapped[str | None] = mapped_column(String(16))
    edited_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # For a feed weighed at the station: the raw scale readings behind each
    # amount, the jar weight that was taken off them, and what was planned.
    # JSON, written once and only ever read back; null for a typed feed.
    scale_log: Mapped[str | None] = mapped_column(Text)
    # Sent by the form that logged this feed, so the same submission arriving
    # twice (a double tap, a retried request) is one feeding, not two.
    # A unique *index*, not a constraint: SQLite adds an index in place but
    # rebuilds the table for a constraint.
    idempotency_key: Mapped[str | None] = mapped_column(
        String(64), index=True, unique=True
    )

    created_at = created_at_column()

    jar: Mapped[Jar] = relationship(back_populates="feedings")

    @property
    def unverified(self) -> bool:
        """True for a station feed where something went in unchecked: no
        ingredient tag was tapped for it. A typed feed is neither."""
        if not self.scale_log:
            return False
        try:
            return json.loads(self.scale_log).get("unverified") is True
        except (ValueError, AttributeError):
            return False

    @property
    def fresh_jar(self) -> bool:
        """True for a feed that moved the starter into a clean jar.

        Read from `scale_log`, which is the only place it is written: only
        the feeding station knows which way a feed was done.
        """
        if not self.scale_log:
            return False
        try:
            return json.loads(self.scale_log).get("mode") == "clean"
        except (ValueError, AttributeError):
            return False

    def __repr__(self) -> str:
        return (
            f"Feeding(jar_id={self.jar_id!r}, fed_at={self.fed_at!r}, "
            f"{self.starter_g}:{self.flour_g}:{self.water_g})"
        )
