"""Projected against real: what the timing model said a fed jar would do,
and what the proofing box's camera saw it do, on one graph (the Jars page).

The projection is the ribbon's own: each feed's predicted hours to its peak
(`plan.recent_cycles`) through the model's one curve (`timing.rise_score`).
That curve has a shape and no height, so here it is given one: the jar's
usual peak, the middle one of its past feeds the camera saw peak. With fewer
than `USUAL_FROM` of those the height is not predicted, and the row says so.

The real line is `box.feed_rises`: it starts once the fed level has settled,
and a stretch with no photographs is left as a gap, not drawn across.

**Comparison only.** Nothing here feeds back into the predictions: a camera
peak does not move a plan, an alert or the ribbon.

Same bargain as `ribbon.py` and `charts.py`: this works out coordinates and
words, and `partials/rise_compare.html` draws them.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, tzinfo

from sqlalchemy.orm import Session

from app.models import Jar
from app.services import box, plan, ribbon, timing
from app.services.charts import PlotBox

#: How far back the graph looks, and how far on (the projection of a rise
#: under way runs past now).
BACK = timedelta(hours=48)
AHEAD = timedelta(hours=12)
#: Photographs come every five minutes. Further apart than this and nobody
#: knows what the starter did between: the line stops and starts again.
GAP = timedelta(minutes=16)
#: A peak is called once the level has clearly turned down from it, and it
#: had clearly climbed to it: by this many points, or this share of the peak
#: when that is more. A dome that only sags a point or two has not turned.
TURN_PCT = 5.0
TURN_SHARE = 0.15
#: The height is predicted from this many feeds seen to peak.
USUAL_FROM = 3
#: Within this of the projection is "on time".
ON_TIME = timedelta(minutes=10)

SIZES = ribbon.SIZES
MARGIN_L = 34.0
MARGIN_R = 8.0
HEADER_H = 18.0
ROW_LABEL_H = 38.0
ROW_PLOT_H = 60.0
ROW_GAP_H = 12.0
AXIS_H = 22.0
SAMPLE = timedelta(minutes=10)
#: The scale's top, raised by this when a jar goes over it.
SCALE_TOP = 150.0
SCALE_STEP = 50.0


@dataclass(frozen=True)
class Peak:
    at: datetime
    rise_pct: float


def real_peak(points: Sequence[box.RisePoint], due: datetime | None = None) -> Peak | None:
    """Where the camera saw the starter peak, or None while it cannot be
    said: still climbing, never seen lower before, or not clearly down since.
    With `due` (when it was projected to peak), also None when the camera
    only started looking after that: what it then calls a top may be the way
    down."""
    if len(points) < 3 or (due is not None and points[0].at > due):
        return None
    values = [p.rise_pct for p in points]
    smooth = [statistics.median(values[max(0, i - 2): i + 3]) for i in range(len(values))]
    top = max(smooth)
    at = smooth.index(top)
    turn = max(TURN_PCT, top * TURN_SHARE)
    if min(smooth[: at + 1]) > top - turn or min(smooth[at:]) > top - turn:
        return None
    return Peak(points[at].at, top)


@dataclass(frozen=True)
class Feed:
    """One feed: what was projected, and what was seen."""

    fed_at: datetime
    #: When the jar was fed again; None for its latest feed.
    ends_at: datetime | None
    projected_at: datetime
    peak_h: float
    points: tuple[box.RisePoint, ...]
    peak: Peak | None
    settling: bool = False

    @property
    def pre_empted(self) -> bool:
        """Fed again before it was due to peak: that peak never came."""
        return self.ends_at is not None and self.projected_at > self.ends_at

    @property
    def late(self) -> timedelta | None:
        """How long after the projection it peaked; negative when before."""
        return None if self.peak is None or self.pre_empted else self.peak.at - self.projected_at


def feeds(session: Session, jar: Jar, *, since: datetime, now: datetime) -> list[Feed]:
    """The jar's feeds with anything after `since` in them, oldest first."""
    cycles = {cycle.fed_at: cycle for cycle in plan.recent_cycles(session, jar, since=since, until=now)}
    rises = dict(box.feed_rises(session, jar, since))
    times = sorted(set(cycles) | set(rises))
    found = []
    for i, fed_at in enumerate(times):
        cycle = cycles.get(fed_at)
        if cycle is None:
            continue  # older than the model looks back: nothing was projected
        rise = rises.get(fed_at)
        points = tuple(rise.points) if rise else ()
        found.append(Feed(
            fed_at=fed_at,
            ends_at=times[i + 1] if i + 1 < len(times) else None,
            projected_at=cycle.peak_at,
            peak_h=cycle.peak_h,
            points=points,
            peak=real_peak(points, cycle.peak_at),
            settling=bool(rise and rise.settling),
        ))
    return found


def usual_peak(history: Sequence[Feed]) -> float | None:
    """The height a jar usually peaks at: the middle one of the feeds seen to
    peak. None with fewer than `USUAL_FROM`: then the height is not predicted."""
    seen = [feed.peak.rise_pct for feed in history if feed.peak is not None]
    return statistics.median(seen) if len(seen) >= USUAL_FROM else None


# --- Words -------------------------------------------------------------------


def span_words(span: timedelta) -> str:
    minutes = round(abs(span).total_seconds() / 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    return f"{hours} h {rest} min" if rest else f"{hours} h"


def _clock(at: datetime, now: datetime, tz: tzinfo) -> str:
    local = at.astimezone(tz)
    day = "" if local.date() == now.astimezone(tz).date() else f"{local:%a} "
    return f"{day}{local:%H:%M}"


def words(feed: Feed, now: datetime, tz: tzinfo) -> str:
    """The difference, said: "projected 04:00, peaked 04:50, 50 min later"."""
    said = [f"projected {_clock(feed.projected_at, now, tz)}"]
    if feed.pre_empted:
        said.append("fed again before that")
    elif feed.peak is not None:
        said.append(f"peaked {_clock(feed.peak.at, now, tz)}")
        late = feed.late
        said.append("on time" if abs(late) <= ON_TIME else f"{span_words(late)} {'later' if late > timedelta(0) else 'earlier'}")
    elif feed.settling:
        said.append("settling")
    elif not feed.points:
        said.append("not seen by the box")
    elif feed.ends_at is not None:
        said.append("no clear peak seen")
    elif now - feed.points[-1].at > box.RISE_FRESH:
        said.append("not read now")
    else:
        values = [p.rise_pct for p in feed.points]
        rising = values[-1] >= max(values) - TURN_PCT
        said.append(f"{'still rising, ' if rising else ''}{round(values[-1])}% now")
    return ", ".join(said)


# --- Laid out ----------------------------------------------------------------


@dataclass(frozen=True)
class DrawnFeed:
    feed: Feed
    x: float
    in_window: bool
    #: The projection, dashed: "x,y x,y ...". Empty when none of it shows.
    projected: str
    #: Its peak's open circle, or None when off the picture or never reached.
    projected_peak: tuple[float, float] | None
    #: The camera's line, one polyline per unbroken stretch.
    runs: tuple[str, ...]
    #: The real peak's filled dot.
    peak: tuple[float, float] | None
    words: str


@dataclass(frozen=True)
class Row:
    jar: Jar
    top: float       # of the plot band
    bottom: float    # the 0% line
    label_y: float
    words_y: float
    feeds: tuple[DrawnFeed, ...]
    #: (y, "50%") down the left edge.
    scale: tuple[tuple[float, str], ...]
    words: str
    #: The height the projection is drawn to, or None: not predicted (it is
    #: then drawn to 100%, and the words say so).
    usual: float | None
    seen_peaks: int


@dataclass(frozen=True)
class Compare:
    rows: tuple[Row, ...]
    ticks: tuple[ribbon.Tick, ...]
    start: datetime
    end: datetime
    now: datetime
    now_x: float
    plot: PlotBox
    viewbox: str
    axis_y: float
    width: float = SIZES[0]
    sizes: tuple["Compare", ...] = ()

    @property
    def span_h(self) -> float:
        return (self.end - self.start).total_seconds() / 3600

    @property
    def unpredicted(self) -> bool:
        return any(row.usual is None for row in self.rows)


def _calm(values: Sequence[float], ended: bool) -> list[float]:
    """The middle one of each three, so one misread photograph is not a
    spike. The newest reading of a rise under way stays as it is; the last
    of one that was ended by a feed is often the jar being lifted out."""
    last = len(values) - 1
    if last < 2:
        return list(values)
    calm = [values[0]] + [sorted(values[i - 1: i + 2])[1] for i in range(1, last)]
    return calm + [sorted(values[-3:])[1] if ended else values[-1]]


def _points(found: Sequence[tuple[float, float]]) -> str:
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in found)


#: About how wide one character of the words runs, in chart units.
WORD_W = 5.9


def _row_words(jar_feeds: Sequence[Feed], usual: float | None, now: datetime, tz: tzinfo, room: float) -> str:
    """The latest feed's difference, then as much more as the row has room
    for: a line that ran past the card's edge was cut off mid-word."""
    if not jar_feeds:
        return "never fed"
    latest = jar_feeds[-1]
    said = [words(latest, now, tz)]
    # Just fed, there is nothing to compare yet: say how the last one went.
    if latest.peak is None and len(jar_feeds) > 1 and jar_feeds[-2].late is not None:
        late = jar_feeds[-2].late
        said.append("last feed peaked " + (
            "on time" if abs(late) <= ON_TIME else f"{span_words(late)} {'later' if late > timedelta(0) else 'earlier'}"
        ))
    if usual is None:
        said.append("height not predicted yet")
    while len(said) > 1 and len(" · ".join(said)) * WORD_W > room:
        said.pop()
    return " · ".join(said)


def _at(
    width: float, data: Sequence[tuple[Jar, list[Feed], float | None, int]],
    *, start: datetime, end: datetime, now: datetime, tz: tzinfo,
) -> Compare:
    row_h = ROW_LABEL_H + ROW_PLOT_H + ROW_GAP_H
    plot = PlotBox(MARGIN_L, HEADER_H, width - MARGIN_L - MARGIN_R, row_h * len(data))
    span = (end - start).total_seconds()

    def x_for(at: datetime) -> float:
        return plot.x + (at - start).total_seconds() / span * plot.w

    rows = []
    for slot, (jar, jar_feeds, usual, seen) in enumerate(data):
        top = plot.y + slot * row_h + ROW_LABEL_H
        bottom = top + ROW_PLOT_H
        height = usual if usual is not None else 100.0
        highest = max([height] + [p.rise_pct for feed in jar_feeds for p in feed.points if p.at >= start])
        scale_top = max(SCALE_TOP, SCALE_STEP * -(-highest // SCALE_STEP))

        def y_for(pct: float, bottom=bottom, scale_top=scale_top) -> float:
            return bottom - min(max(pct, 0.0), scale_top) / scale_top * ROW_PLOT_H

        drawn = []
        for feed in jar_feeds:
            over = feed.fed_at + timedelta(hours=feed.peak_h * timing.PAST_TO)
            until = min(over, feed.ends_at or over, end)
            at, line = max(feed.fed_at, start), []
            while at < until:
                hours = (at - feed.fed_at).total_seconds() / 3600
                line.append((x_for(at), y_for(height * timing.rise_score(hours / feed.peak_h))))
                at += SAMPLE
            if line and until > start:
                hours = (until - feed.fed_at).total_seconds() / 3600
                line.append((x_for(until), y_for(height * timing.rise_score(hours / feed.peak_h))))
            runs, run, last = [], [], None
            for point, pct in zip(feed.points, _calm([p.rise_pct for p in feed.points], feed.ends_at is not None), strict=True):
                if point.at < start or point.at > end:
                    continue
                if last is not None and point.at - last > GAP and run:
                    runs.append(run)
                    run = []
                run.append((x_for(point.at), y_for(pct)))
                last = point.at
            if run:
                runs.append(run)
            circle = None
            if not feed.pre_empted and start <= feed.projected_at <= end:
                circle = (x_for(feed.projected_at), y_for(height))
            dot = None
            if feed.peak is not None and start <= feed.peak.at <= end:
                dot = (x_for(feed.peak.at), y_for(feed.peak.rise_pct))
            drawn.append(DrawnFeed(
                feed=feed, x=x_for(max(feed.fed_at, start)), in_window=feed.fed_at >= start,
                projected=_points(line) if len(line) > 1 else "",
                projected_peak=circle,
                runs=tuple(_points(one) for one in runs if len(one) > 1),
                peak=dot, words=words(feed, now, tz),
            ))
        marks = [0.0, 50.0, 100.0, 150.0] if scale_top <= 150 else [0.0, scale_top / 2, scale_top]
        rows.append(Row(
            jar=jar, top=top, bottom=bottom, label_y=top - ROW_LABEL_H + 14, words_y=top - ROW_LABEL_H + 29,
            feeds=tuple(drawn),
            scale=tuple((y_for(v), f"{round(v)}%") for v in marks),
            words=_row_words(jar_feeds, usual, now, tz, room=plot.w),
            usual=usual, seen_peaks=seen,
        ))
    axis_y = plot.bottom
    return Compare(
        rows=tuple(rows),
        ticks=ribbon._ticks(start, end, tz, x_for, ribbon._max_ticks(width)),
        start=start, end=end, now=now, now_x=x_for(now), plot=plot,
        viewbox=f"0 0 {width:.0f} {axis_y + AXIS_H:.0f}", axis_y=axis_y, width=width,
    )


def compare(session: Session, jars: Sequence[Jar], *, now: datetime, tz: tzinfo) -> Compare | None:
    """Every jar the box has read since `BACK`, one row each on one time
    axis. None when there is none: no box, or nothing photographed lately."""
    start, end = now - BACK, now + AHEAD
    data = []
    for jar in jars:
        history = feeds(session, jar, since=datetime.min.replace(tzinfo=now.tzinfo), now=now)
        shown = [f for f in history if (f.ends_at or end) > start]
        if not any(p.at >= start for f in shown for p in f.points) and not any(f.settling for f in shown):
            continue
        data.append((jar, shown, usual_peak(history), sum(1 for f in history if f.peak is not None)))
    if not data:
        return None
    drawn = tuple(_at(width, data, start=start, end=end, now=now, tz=tz) for width in SIZES)
    return replace(drawn[0], sizes=drawn)


# --- How far off -------------------------------------------------------------


@dataclass(frozen=True)
class Accuracy:
    """Across the feeds the camera saw peak: how far the projection was out."""

    jar: Jar
    feeds: tuple[Feed, ...]      # those with a real peak to set against it
    usual: float | None

    @property
    def lates(self) -> list[timedelta]:
        return [feed.late for feed in self.feeds if feed.late is not None]

    @property
    def median_late(self) -> timedelta | None:
        lates = self.lates
        return timedelta(seconds=statistics.median(one.total_seconds() for one in lates)) if lates else None


def accuracy(session: Session, jars: Sequence[Jar], now: datetime) -> list[Accuracy]:
    found = []
    for jar in jars:
        history = feeds(session, jar, since=datetime.min.replace(tzinfo=now.tzinfo), now=now)
        found.append(Accuracy(jar, tuple(f for f in history if f.late is not None), usual_peak(history)))
    return found
