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


# --- the whole box --------------------------------------------------------------

DAY = timedelta(hours=24)
#: Its two shapes: on a phone a card of its own; on a computer a low strip
#: along the foot of the photograph.
CARD = {"width": WIDTH, "rise_h": 130, "gap": 22, "temp_h": 56, "top": TOP, "bottom": BOTTOM}
STRIP = {"width": 1000, "rise_h": 74, "gap": 14, "temp_h": 30, "top": 8, "bottom": 20}


@dataclass(frozen=True)
class JarLine:
    name: str
    color: str | None
    #: One polyline a feed: a feed starts the rise again.
    runs: tuple[str, ...]


@dataclass(frozen=True)
class DayChart:
    """A day in the box: every jar's rise over one time axis, and under it
    on the same axis the air. Two plots, because they are two scales."""

    width: int
    height: int
    left: int
    right: int
    rise: tuple[float, float] | None    # top and bottom of each plot
    temp: tuple[float, float] | None
    jars: list[JarLine]
    air: str
    target_y: float | None
    rise_ticks: list[tuple[float, str]]
    temp_ticks: list[tuple[float, float]]
    time_ticks: list[tuple[float, str]]

    @property
    def empty(self) -> bool:
        return self.rise is None and self.temp is None


def _steady(points: list[box.RisePoint]) -> list[tuple[datetime, float]]:
    """Each point the middle one of the five round it, so one misread
    photograph is not a spike."""
    out = []
    for i, point in enumerate(points):
        near = sorted(p.rise_pct for p in points[max(0, i - 2): i + 3])
        out.append((point.at, near[len(near) // 2]))
    return out


def for_box(
    session: Session, jars: list[Jar], now: datetime, tz: tzinfo, target_c: float | None, shape: dict = CARD
) -> DayChart:
    since = now - DAY
    x0, x1 = LEFT, shape["width"] - 12

    def x(at: datetime) -> float:
        return x0 + (x1 - x0) * (at - since) / DAY

    runs: dict[int, list[list[tuple[datetime, float]]]] = {}
    for jar in jars:
        points = box.rise_series(session, jar, since)
        feeds = sorted(session.scalars(
            select(Feeding.fed_at).where(Feeding.jar_id == jar.id, Feeding.fed_at > since, Feeding.fed_at <= now)
        ))
        edges = [since - DAY, *feeds, now + DAY]
        split = [[p for p in points if a <= p.at < b] for a, b in zip(edges, edges[1:], strict=False)]
        runs[jar.id] = [_steady(part) for part in split if len(part) > 1]
    values = [v for parts in runs.values() for part in parts for _, v in part]
    air = box.temperature_series(session, None, since)

    y, rise, temp = float(shape["top"]), None, None
    rise_ticks: list[tuple[float, str]] = []
    temp_ticks: list[tuple[float, float]] = []
    lines: list[JarLine] = []
    if values:
        rise = (y, y + shape["rise_h"])
        high = 50.0 * (int(max(values) // 50) + 1)
        low = 25.0 * (min(values) // 25) if min(values) < -5 else 0.0  # a hair under is not a fall

        def y_rise(v: float) -> float:
            return rise[1] - shape["rise_h"] * (v - low) / (high - low)

        step = 50.0 if high - low <= 200 else 100.0
        rise_ticks = [(y_rise(step * i), f"{step * i:.0f}%") for i in range(int(high // step) + 1)]
        lines = [
            JarLine(jar.name, jar.cap_color, tuple(_line([(x(at), y_rise(v)) for at, v in part]) for part in runs[jar.id]))
            for jar in jars if runs[jar.id]
        ]
        y = rise[1] + shape["gap"]
    target_y = None
    air_line = ""
    if len(air) > 1:
        temp = (y, y + shape["temp_h"])
        seen = [p.celsius for p in air] + ([target_c] if target_c is not None else [])
        low_t, high_t = min(seen) - 1, max(seen) + 1

        def y_temp(v: float) -> float:
            return temp[1] - shape["temp_h"] * (v - low_t) / (high_t - low_t)

        air_line = _line([(x(p.at), y_temp(p.celsius)) for p in air])
        target_y = y_temp(target_c) if target_c is not None else None
        temp_ticks = [(y_temp(v), v) for v in (min(seen), max(seen))] if max(seen) - min(seen) >= 1 else [(y_temp(seen[0]), seen[0])]
        y = temp[1] + shape["gap"]

    ticks = []
    hour = (since.astimezone(tz) + timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
    while hour <= now.astimezone(tz):
        if hour.hour % 6 == 0:
            ticks.append((x(hour), f"{hour:%H:%M}"))
        hour += timedelta(hours=1)
    return DayChart(
        width=shape["width"], height=int(y - shape["gap"] + shape["bottom"]), left=x0, right=x1, rise=rise, temp=temp, jars=lines,
        air=air_line, target_y=target_y, rise_ticks=rise_ticks, temp_ticks=temp_ticks, time_ticks=ticks,
    )
