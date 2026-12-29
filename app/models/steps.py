"""One step of something that takes days: a brew's or a cheese's.

It answers to the same names as a `BakeStageLog`, which is what lets the
running sheet, the Now panel, the day chart and `services/followalong.py`
serve all three."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import Boolean, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.types import UtcDateTime


class WrittenStep:
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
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

    # What only a loaf's step has, so the shared pages can ask.
    hold_until = None
    at_peak = None
    preheat_lead_min = None
    fold_sets = None
    fold_every_min = None
    lid_off_after_min = None
    rise_pct = None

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
