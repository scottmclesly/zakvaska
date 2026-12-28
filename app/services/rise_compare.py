"""Projected against real: what the timing model said a fed jar would do,
and what the proofing box's camera saw it do, on the one graph: the feeding
ribbon ("Rise projection" on the Jars page, and the jar's own page).

The projection is the ribbon's own: each feed's predicted hours to its peak
(`plan.recent_cycles`) through the model's one curve (`timing.rise_score`).
That curve has a shape and no height, so here it is given one: the jar's
usual peak, the middle one of its past feeds the camera saw peak. With fewer
than `USUAL_FROM` of those the height is not predicted, and the row says so.

The real line is `box.feed_rises`: it starts once the fed level has settled,
and a stretch with no photographs is left as a gap, not drawn across.

**Comparison only.** Nothing here feeds back into the predictions: a camera
peak does not move a plan, an alert or the ribbon.

This module finds the marks and the words; `ribbon.py` lays them out with
everything else on the ribbon (`RibbonSeries.seen`), so there is one card
and one time axis, and the two are read against each other.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, tzinfo

from sqlalchemy.orm import Session

from app.models import Jar
from app.services import box, plan
from app.services import ribbon as ribbon_service

#: How far back the ribbon looks once the box has something to show on it:
#: a prediction can only be set against a rise that has already happened.
BACK_H = 24.0
#: A jar only just fed has nothing to compare yet, so the window opens on
#: the feed before, to show that whole rise against its projection: as far
#: back as this, and no further.
BACK_MOST_H = 60.0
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


# --- On the ribbon -----------------------------------------------------------


def _calm(values: Sequence[float], ended: bool) -> list[float]:
    """The middle one of each three, so one misread photograph is not a
    spike. The newest reading of a rise under way stays as it is; the last
    of one that was ended by a feed is often the jar being lifted out."""
    last = len(values) - 1
    if last < 2:
        return list(values)
    calm = [values[0]] + [sorted(values[i - 1: i + 2])[1] for i in range(1, last)]
    return calm + [sorted(values[-3:])[1] if ended else values[-1]]


def _late_words(late: timedelta) -> str:
    return "on time" if abs(late) <= ON_TIME else f"{span_words(late)} {'later' if late > timedelta(0) else 'earlier'}"


def said(history: Sequence[Feed], usual: float | None, now: datetime, tz: tzinfo) -> list[str]:
    """The difference in words for beside the jar's name, longest first; the
    ribbon writes the first that fits. Just fed, there is nothing to compare
    yet, so the longer ones add how the last feed went."""
    if not history:
        return []
    latest = history[-1]
    full = words(latest, now, tz)
    more = [full]
    if latest.peak is None and len(history) > 1 and history[-2].late is not None:
        more.append("last feed peaked " + _late_words(history[-2].late))
    if usual is None:
        more.append("height not predicted yet")
    found = [" · ".join(more[:n]) for n in range(len(more), 0, -1)]
    short = full.split(", ", 1)[1] if latest.peak is None else f"peaked {_late_words(latest.late)}" if latest.late is not None else full
    return found + ([short] if short != full else [])


def onto(session: Session, jar: Jar, series: ribbon_service.RibbonSeries, start: datetime, now: datetime, tz: tzinfo):
    """`series` with what the box's camera saw of this jar since `start`
    added to it. The series is otherwise as the plan made it."""
    history = feeds(session, jar, since=datetime.min.replace(tzinfo=UTC), now=now)
    if not any(feed.points or feed.settling for feed in history):
        return series
    usual = usual_peak(history)
    runs, peaks = [], []
    for feed in history:
        if (feed.ends_at or now) < start:
            continue
        run, last = [], None
        calm = _calm([p.rise_pct for p in feed.points], feed.ends_at is not None)
        for point, pct in zip(feed.points, calm, strict=True):
            if last is not None and point.at - last > GAP and run:
                runs.append(run)
                run = []
            run.append(ribbon_service.SeenMark(point.at, pct))
            last = point.at
        if run:
            runs.append(run)
        if feed.peak is not None:
            peaks.append(ribbon_service.SeenMark(
                feed.peak.at, feed.peak.rise_pct,
                f"{jar.name}: {words(feed, now, tz)} ({round(feed.peak.rise_pct)}%)",
            ))
    return replace(
        series, seen=tuple(tuple(run) for run in runs), seen_peaks=tuple(peaks),
        seen_top=usual if usual is not None else 100.0, said=tuple(said(history, usual, now, tz)),
    )


def back_hours(session: Session, jars: Sequence[Jar], now: datetime) -> float:
    """How far back the ribbon opens: `BACK_H`, or to just before the feed
    before last of the jars the box reads, when that is within `BACK_MOST_H`."""
    back = BACK_H
    for jar in jars:
        fed = box._fed(session, jar, now - timedelta(hours=BACK_MOST_H))
        within = [at for at in fed[:-1] if now - at <= timedelta(hours=BACK_MOST_H - 1)]
        if within and jar.id in box.rois(session):
            back = max(back, (now - within[-1]).total_seconds() / 3600 + 1.0)
    return back


def ribbon(session: Session, jars: Sequence[Jar], *, now: datetime, tz: tzinfo):
    """`plan.build_ribbon`, with the camera's rise laid over each jar's
    prediction and, when there is any, the last `BACK_H` hours in view.
    Returns what that does: (ribbon, {jar_id: JarPlan})."""
    watched = box.seen(session) and any(jar.id in box.rois(session) for jar in jars)
    if not watched:
        return plan.build_ribbon(session, jars, now=now, tz=tz)
    return plan.build_ribbon(
        session, jars, now=now, tz=tz, look_back_h=back_hours(session, jars, now),
        extend=lambda jar, series, start: onto(session, jar, series, start, now, tz),
    )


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
