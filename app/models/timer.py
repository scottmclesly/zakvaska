"""A kitchen timer: anything worth being called back for that is not a step
of a bake or a feed. Started on the home page's clock (services/timers.py).

`ends_at` is real time, so a daylight-saving change does not move it. A
timer is over when `stopped_at` is set: stopped early, or answered after it
rang. The row stays, like everything else in the notebook.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, created_at_column
from app.models.types import UtcDateTime


class Timer(Base):
    __tablename__ = "timer"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(60), nullable=False)
    minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    ends_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, index=True)
    stopped_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    created_at = created_at_column()

    def __repr__(self) -> str:
        return f"Timer(id={self.id!r}, label={self.label!r}, ends_at={self.ends_at!r})"
