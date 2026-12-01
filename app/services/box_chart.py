"""The box's chart for one jar: rise from the camera, with how warm it was.

Coordinates are worked out here and the partial draws them as inline SVG,
like every other chart in the app (see `charts.py`). One plot: time along
the bottom, percent rise up the left, temperature up the right, and a line
down the plot at each feed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Feeding, Jar
from app.services import box

WIDTH, HEIGHT = 640, 240
LEFT, RIGHT, TOP, BOTTOM = 44, 44, 12, 28
SPAN = timedelta(hours=36)


@dataclass(frozen=True)
class BoxChart:
    width: int
    height: int
    plot: tuple[int, int, int, int]            # left, top, right, bottom of the plot
    rise: str                                   # polyline points, or "" with none
    jar_temp: str
    air_temp: str
    feeds: list[float]                          # x of each feed's line
    rise_ticks: list[tuple[float, str]]         # y, label: left axis
    temp_ticks: list[tuple[float, float]]       # y, Celsius: right axis (the template words it)
    time_ticks: list[tuple[float, str]]         # x, label
    last_rise: float | None
    peak_rise: float | None

    @property
    def empty(self) -> bool:
        return not (self.rise or self.jar_temp or self.air_temp)


def _line(points: list[tuple[float, float]]) -> str:
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in points)


def for_jar(session: Session, jar: Jar, now: datetime, tz: tzinfo) -> BoxChart | None:
    """The chart, or None when the box has nothing to say about this jar."""
    since = now - SPAN
    rise = box.rise_series(session, jar, since)
    jar_temp = box.temperature_series(session, jar, since)
    air = box.temperature_series(session, None, since) if (rise or jar_temp) else []
    if not rise and not jar_temp:
        return None

    x0, x1 = LEFT, WIDTH - RIGHT
    y0, y1 = TOP, HEIGHT - BOTTOM
    span = SPAN.total_seconds()

    def x(at: datetime) -> float:
        return x0 + (x1 - x0) * (at - since).total_seconds() / span

    # Rise: from a little under zero to a round number over the peak.
    top_rise = max([p.rise_pct for p in rise] + [50.0])
    top_rise = 50.0 * (int(top_rise // 50) + 1)
    low_rise = min([p.rise_pct for p in rise] + [0.0])
    low_rise = -25.0 * (int(-low_rise // 25) + (1 if low_rise < 0 else 0))

    def y_rise(value: float) -> float:
        return y1 - (y1 - y0) * (value - low_rise) / (top_rise - low_rise)

    temps = [p.celsius for p in jar_temp + air]
    low_t = (int(min(temps)) // 2) * 2 - 2 if temps else 18
    high_t = (int(max(temps)) // 2) * 2 + 4 if temps else 30

    def y_temp(value: float) -> float:
        return y1 - (y1 - y0) * (value - low_t) / (high_t - low_t)

    feeds = [
        x(f.fed_at)
        for f in session.scalars(
            select(Feeding).where(Feeding.jar_id == jar.id, Feeding.fed_at >= since, Feeding.fed_at <= now)
        )
    ]
    # Marks on round numbers: every 25 on a short scale, every 50 or 100 on a tall one.
    step = 25.0 if top_rise - low_rise <= 100 else 50.0 if top_rise - low_rise <= 250 else 100.0
    rise_marks = [v for v in (step * i for i in range(-8, 40)) if low_rise <= v <= top_rise]
    time_ticks = []
    first = (since.astimezone(tz) + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    hour = first
    while hour <= now.astimezone(tz):
        if hour.hour % 6 == 0:
            time_ticks.append((x(hour), f"{hour:%H:%M}" if hour.hour else f"{hour:%a}"))
        hour += timedelta(hours=1)
    return BoxChart(
        width=WIDTH,
        height=HEIGHT,
        plot=(x0, y0, x1, y1),
        rise=_line([(x(p.at), y_rise(p.rise_pct)) for p in rise]),
        jar_temp=_line([(x(p.at), y_temp(p.celsius)) for p in jar_temp]),
        air_temp=_line([(x(p.at), y_temp(p.celsius)) for p in air]),
        feeds=feeds,
        rise_ticks=[(y_rise(v), f"{v:.0f}%") for v in rise_marks],
        temp_ticks=[(y_temp(t), float(t)) for t in range(int(low_t), int(high_t) + 1, max(2, (int(high_t) - int(low_t)) // 4))],
        time_ticks=time_ticks,
        last_rise=rise[-1].rise_pct if rise else None,
        peak_rise=max(p.rise_pct for p in rise) if rise else None,
    )
