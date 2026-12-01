"""What the kitchen scale said, as the counter node heard it.

One row per event the bridge posts: a weight, or the tare button. The time
that counts is `received_at`, the server's own clock in UTC. The node has no
wall clock: `device_ts_ms` is its milliseconds since it was switched on, kept
only so two events from one boot can be put in order and spaced apart.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow
from app.models.types import UtcDateTime

WEIGHT = "weight"
TARE = "tare"
KINDS = (WEIGHT, TARE)


class ScaleEvent(Base):
    __tablename__ = "scale_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: "weight" or "tare".
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    #: Grams, as every weight is stored. Null on a tare. May be negative:
    #: a bowl lifted off a tared scale reads below zero.
    grams: Mapped[float | None] = mapped_column(Float)
    #: Whether the scale had settled when it said so.
    stable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    #: Which node sent it, if it said.
    device: Mapped[str | None] = mapped_column(String(64))
    #: The node's milliseconds since boot. Not a time of day.
    device_ts_ms: Mapped[int | None] = mapped_column(Integer)
    received_at: Mapped[datetime] = mapped_column(
        UtcDateTime, default=utcnow, nullable=False, index=True
    )
