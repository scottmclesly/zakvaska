"""The clock on the home page: the time, and what is due next on its dial.

Everything in the notebook that has a next action puts a mark on one
twelve-hour dial. Each kind of activity is one function in `_SOURCES` that
answers its `Due`s, so another process that runs beside a bake is one more
function there and nothing in the drawing.

A mark sits where the hour hand will point when it is due. Only the next
twelve hours are on the dial: beyond that the same place would mean two
times. What is already late has no place on it either; the words say it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.services import cheese, followalong, kvas, timers

#: What the dial can show without one place meaning two times.
DIAL = timedelta(hours=12)
#: Marks nearer than this, in degrees, step inward so both are seen.
APART = 9.0


@dataclass(frozen=True)
class Due:
    """The next action of one activity."""

    kind: str  # "bake", "brew", "cheese", "timer" or "feed": the mark's shape and colour
    what: str
    at: datetime | None
    url: str | None = None
    verb: str = ""
    #: Which bake, brew or cheese it is, over the line.
    context: str = ""
    note: str = ""
    color: str | None = None
    timer_id: int | None = None

    def is_late(self, now: datetime) -> bool:
        return self.at is not None and self.at < now - timedelta(minutes=1)


@dataclass(frozen=True)
class Mark:
    due: Due
    deg: float
    #: 0 on the rim, 1 and 2 stepped inward from it.
    ring: int


@dataclass(frozen=True)
class Clock:
    hour_deg: float
    minute_deg: float
    marks: tuple[Mark, ...]
    #: Bakes, brews, cheeses and timers, soonest first: these get a line each.
    lines: tuple[Due, ...]
    #: The next feed, said only when there is no line. The jars' own times
    #: are on the slate under the clock.
    next_feed: Due | None
    #: Jars whose feed is late, by name; also only when there is no line.
    late_feeds: tuple[str, ...]

    @property
    def active(self) -> Due | None:
        """The bake, brew or cheese under way that is due next, which is where a
        press on the clock goes. With none, the press sets a timer: a jar's
        next feed is always there, and a timer has no page."""
        return next((due for due in self.lines if due.url), None)


def degrees(moment: datetime, tz: ZoneInfo) -> float:
    local = moment.astimezone(tz)
    return (local.hour % 12) * 30 + local.minute * 0.5


def _next_step(view, now) -> tuple[str, datetime | None, str]:
    """What a Now view (services/followalong.py) says is next, and when."""
    if view is None:
        return "Open the running sheet", None, ""
    if view.is_done:
        return "Write up the result", None, "Done"
    if view.running:
        at = view.running.planned_end
        return view.running.name, at, "Finish" if at else "On now"
    if view.due_now:
        return view.due_now.name, now, "Start now"
    return view.next_up.name, view.next_up.planned_start, "Next"


def _bakes(session, now, *, cards, plans, underway) -> list[Due]:
    found = []
    for one in underway:
        bake, view = one["bake"], one["view"]
        what, at, verb = _next_step(view, now)
        behind = view.behind_min if view is not None and view.is_behind else None
        found.append(Due(
            kind="bake", what=what, at=at, verb=verb, url=f"/bakes/{bake.id}",
            context=bake.recipe.name,
            note=f"about {_length(behind)} behind the plan" if behind else "",
        ))
    return found


def _brews(session, now, *, cards, plans, underway) -> list[Due]:
    found = []
    for brew in kvas.live_brews(session):
        what, at, verb = _next_step(followalong.now_view(brew, now=now), now)
        found.append(Due(kind="brew", what=what, at=at, verb=verb, url=f"/kvas/{brew.id}", context="Kvas"))
    return found


def _cheeses(session, now, *, cards, plans, underway) -> list[Due]:
    found = []
    for one in cheese.live_cheeses(session):
        what, at, verb = _next_step(followalong.now_view(one, now=now), now)
        found.append(Due(kind="cheese", what=what, at=at, verb=verb, url=f"/cheese/{one.id}", context=one.kind_label))
    return found


def _length(minutes: float) -> str:
    whole = round(minutes)
    return f"{whole} min" if whole < 60 else f"{whole // 60}h {whole % 60:02d}m"


def _timers(session, now, *, cards, plans, underway) -> list[Due]:
    return [
        Due(kind="timer", what=one.label, at=one.ends_at, timer_id=one.id)
        for one in timers.running(session)
    ]


def _feeds(session, now, *, cards, plans, underway) -> list[Due]:
    """A jar that is late is also marked at its next planned feed."""
    found = []
    for card in cards:
        due = card.status.next_due_at
        if due is None:
            continue
        times = [due]
        plan = (plans or {}).get(card.jar.id)
        if due < now and plan is not None:
            # A late jar's plan starts with the feed it missed.
            times += [feed.at for feed in plan.planned if feed.at >= now][:1]
        found += [
            Due(
                kind="feed", what=card.jar.name, at=at, verb="Feed",
                url=f"/jars/{card.jar.id}", color=card.jar.cap_color,
            )
            for at in times
        ]
    return found


_SOURCES = (_bakes, _brews, _cheeses, _timers, _feeds)


def read(session: Session, *, now: datetime, tz: ZoneInfo, cards=(), plans=None, underway=()) -> Clock:
    dues = [
        due for source in _SOURCES
        for due in source(session, now, cards=cards, plans=plans, underway=underway)
    ]
    far = datetime.max.replace(tzinfo=now.tzinfo)
    dues.sort(key=lambda due: due.at or far)

    marks: list[Mark] = []
    for due in dues:
        if due.at is None or not now <= due.at < now + DIAL:
            continue
        deg = degrees(due.at, tz)
        near = {
            mark.ring for mark in marks
            if min(abs(mark.deg - deg), 360 - abs(mark.deg - deg)) < APART
        }
        ring = next((r for r in range(3) if r not in near), 2)
        marks.append(Mark(due=due, deg=deg, ring=ring))

    feeds = [due for due in dues if due.kind == "feed"]
    local = now.astimezone(tz)
    return Clock(
        hour_deg=degrees(now, tz),
        minute_deg=local.minute * 6,
        marks=tuple(marks),
        lines=tuple(due for due in dues if due.kind != "feed"),
        next_feed=next((due for due in feeds if due.at >= now), None),
        late_feeds=tuple(due.what for due in feeds if due.at < now),
    )
