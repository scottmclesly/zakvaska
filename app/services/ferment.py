"""What a brew of kvas and a batch of cheese have in common.

Both are a vessel left to work for hours or days, with steps written down as
a bake's are and looks taken on the way. Here are the parts that do not care
which: the temperature it has stood at, how far that has got it, the bar it
is drawn on, and its alerts. What each reading means is its own module's
(`services/kvas.py`, `services/cheese.py`).

A `batch` below is a `Brew` or a `Cheese`: it has `stage_logs`, `checks`,
`temp_c` and `in_box`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.alert import Alert
from app.models.box import BoxReading
from app.models.enums import AlertKind
from app.services import followalong, scale, timing

#: A change in the end of a ferment smaller than this moves nothing.
RETIME_MIN = 10


# --- The clock and the temperature --------------------------------------------


def rate(temp_c: float, ref_c: float) -> float:
    """How fast it works against `ref_c`: twice as fast ten degrees up."""
    held = min(max(temp_c, timing.MIN_TEMP_C), timing.MAX_TEMP_C)
    return 2 ** ((held - ref_c) / timing.Q_STEP_C)


@dataclass(frozen=True)
class Progress:
    """How much of the hours it needs have gone, and when they will have."""

    share: float
    ready_at: datetime
    temp_c: float


def current(batch):
    """The step in hand: the one running, else the first not yet done."""
    running = next((one for one in batch.stage_logs if one.is_running), None)
    return running or next((one for one in batch.stage_logs if not one.is_done), None)


def temps(session: Session, batch, start: datetime, until: datetime) -> list[tuple[datetime, float]]:
    """Its temperature from `start`, as (since when, °C). The box's own
    readings when it stands in the box, else what the checks said."""
    read = [(one.at, one.temp_c) for one in batch.checks if one.temp_c is not None]
    if batch.in_box:
        rows = session.execute(
            select(BoxReading.taken_at, BoxReading.air_c)
            .where(BoxReading.taken_at >= start, BoxReading.taken_at <= until,
                   BoxReading.air_c.is_not(None))
            .order_by(BoxReading.taken_at)
        )
        read = [(at, celsius) for at, celsius in rows] or read
    before = [temp for at, temp in read if at <= start]
    after = [(at, temp) for at, temp in read if start < at <= until]
    return [(start, before[-1] if before else batch.temp_c), *after]


def worked(session: Session, batch, step, now: datetime, *, needs_h: float, ref_c: float) -> Progress:
    """How far a step that needs `needs_h` hours at `ref_c` has got."""
    end = step.actual_end or now
    stood = temps(session, batch, step.actual_start, end)
    done_h = 0.0
    for (at, temp), (until, _) in zip(stood, [*stood[1:], (end, 0.0)], strict=True):
        done_h += (until - at).total_seconds() / 3600 * rate(temp, ref_c)
    temp_c = stood[-1][1]
    left_h = (needs_h - done_h) / rate(temp_c, ref_c)
    return Progress(done_h / needs_h, end + timedelta(hours=left_h), temp_c)


def last_check(batch, step, name: str):
    """The newest check of this step that says anything of `name`."""
    return next(
        (one for one in reversed(batch.checks)
         if one.step_key == step.step_key and getattr(one, name) not in (None, False)),
        None,
    )


def judged(
    clock: Progress, word: str, at: datetime, now: datetime,
    *, again_h: float, ready_from: float, ready_to: float,
) -> tuple[Progress, str | None]:
    """The clock overruled by what the baker found at `at`: "early", "ready"
    or "over". "Early" holds only until it has had `again_h` to change."""
    if word == "early":
        ready_at = max(clock.ready_at, at + timedelta(hours=again_h))
        if now >= ready_at:
            return clock, None
        return Progress(min(clock.share, ready_from - 0.05), ready_at, clock.temp_c), word
    if word == "ready":
        share = min(max(clock.share, ready_from + 0.05), ready_to - 0.05)
        return Progress(share, min(clock.ready_at, at), clock.temp_c), word
    return Progress(max(clock.share, ready_to + 0.1), min(clock.ready_at, at), clock.temp_c), word


def clocked(step, now: datetime) -> float:
    """How far a step has got by its planned length alone."""
    if step.actual_start is None or not step.planned_min:
        return 0.0
    return ((step.actual_end or now) - step.actual_start).total_seconds() / 60 / step.planned_min


# --- The bar ------------------------------------------------------------------


@dataclass(frozen=True)
class Zone:
    label: str
    tone: str  # "working", "ready" or "over"
    start: float  # 0..1 across the bar
    end: float


@dataclass(frozen=True)
class Dot:
    x: float
    check: Any


def bar(*parts: tuple[str, str, float]) -> tuple[Zone, ...]:
    """Zones from (label, tone, where it ends), ends rising to the scale."""
    scale_to, start, made = parts[-1][2], 0.0, []
    for label, tone, end in parts:
        made.append(Zone(label, tone, start / scale_to, end / scale_to))
        start = end
    return tuple(made)


def place(share: float, scale_to: float) -> float:
    return min(max(share / scale_to, 0.0), 1.0)


def dots(batch, step, now: datetime, share: float, scale_to: float) -> tuple[Dot, ...]:
    """Every look taken, where it fell between the start and `share`, which
    is now: a taste that moved now has moved them with it."""
    gone = (now - step.actual_start).total_seconds() or 1
    return tuple(
        Dot(place((one.at - step.actual_start).total_seconds() / gone * share, scale_to), one)
        for one in batch.checks
        if one.step_key == step.step_key and one.at >= step.actual_start
    )


# --- The scale ----------------------------------------------------------------


def scale_reading(session: Session, now: datetime, *, least: float = 200) -> float | None:
    """What was put on the kitchen scale in the last ten minutes, if it could
    be what is being weighed."""
    last = scale.latest_weight(session)
    if last is None or last.grams is None or last.grams < least:
        return None
    return last.grams if now - last.received_at <= timedelta(minutes=10) else None


# --- Alerts -------------------------------------------------------------------


def due_moments(step, *, last_key: str) -> tuple[datetime, ...]:
    """A bake step's moments, and the end of the last wait: it can be had."""
    if step.step_key == last_key and not step.is_done and step.planned_end is not None:
        return (step.planned_end,)
    return followalong.stage_due_moments(step)


def reconcile_alerts(
    session: Session, now: datetime, result, *, batches: Iterable, pointer: str, kind: AlertKind,
    moments: Callable, retime: Callable,
) -> None:
    """Make the alert table match what the live batches' steps want. As
    `alerts._reconcile_moments` does for a bake, and as idempotent.
    `pointer` is the alert's column for this kind of step."""
    column = getattr(Alert, pointer)
    grace = now - timedelta(hours=followalong.STAGE_GRACE_H)
    for batch in batches:
        # The box is read all night with nobody checking. Once the end has
        # come it has been said, and only the baker moves it again.
        step = current(batch)
        if batch.in_box and step is not None and step.planned_end and step.planned_end > now:
            retime(session, batch, now=now)
        for step in batch.stage_logs:
            wanted = {moment for moment in moments(step) if moment >= grace}
            known = {
                alert.due_at: alert
                for alert in session.scalars(select(Alert).where(column == step.id))
            }
            for due, alert in known.items():
                if alert.is_pending and due not in wanted:
                    session.delete(alert)
                    result.dropped += 1
            for due in sorted(wanted):
                alert = known.get(due)
                if alert is None:
                    alert = Alert(kind=kind, due_at=due, **{pointer: step.id})
                    session.add(alert)
                    session.flush()
                    result.created.append(alert)
                if alert.is_pending and now >= alert.effective_due_at:
                    alert.fired_at = now
                    result.fired.append(alert)


def acknowledge_alerts(session: Session, steps: Sequence, now: datetime, *, pointer: str) -> None:
    for alert in session.scalars(select(Alert).where(
        getattr(Alert, pointer).in_([step.id for step in steps]),
        Alert.acknowledged_at.is_(None), Alert.fired_at.is_not(None),
    )):
        alert.acknowledged_at = now
    session.flush()
