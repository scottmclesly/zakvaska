"""Kitchen timers: started by hand, rung through the alerts.

A timer that runs out is an alert like any other (`AlertKind.TIMER_DUE`), so
the banner, the desktop notification, the phone push and a snooze all work
for it with nothing of their own. The one thing it needs beyond that is to
be on time: the scheduler ticks once a minute, so its next tick is brought
forward to the moment a timer ends (`scheduler.wake_for_timers`).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.alert import Alert
from app.models.enums import AlertKind
from app.models.timer import Timer

#: One press, one timer.
PRESETS = (5, 10, 15, 30, 45, 60)
MAX_MIN = 7 * 24 * 60
LABEL_MAX = 60


def running(session: Session) -> list[Timer]:
    """Every timer not yet stopped, soonest first: a rung one included."""
    return list(session.scalars(
        select(Timer).where(Timer.stopped_at.is_(None)).order_by(Timer.ends_at, Timer.id)
    ))


def start(session: Session, *, minutes: int, label: str = "", now: datetime) -> Timer:
    if not 1 <= minutes <= MAX_MIN:
        raise ValueError("A timer runs from one minute to seven days")
    name = " ".join((label or "").split())[:LABEL_MAX] or "Timer"
    timer = Timer(label=name, minutes=minutes, ends_at=now + timedelta(minutes=minutes))
    session.add(timer)
    session.flush()
    return timer


def stop(session: Session, timer: Timer, now: datetime) -> None:
    """Stop it, or answer it once it has rung: either way it is over."""
    if timer.stopped_at is None:
        timer.stopped_at = now
    for alert in session.scalars(
        select(Alert).where(Alert.timer_id == timer.id, Alert.acknowledged_at.is_(None))
    ):
        alert.acknowledged_at = now
    session.flush()


def reconcile_alerts(session: Session, now: datetime, result) -> None:
    """One alert per timer, made when the timer runs out. Idempotent."""
    for timer in running(session):
        if timer.ends_at > now:
            continue
        known = session.scalars(select(Alert).where(Alert.timer_id == timer.id)).first()
        if known is not None:
            continue
        alert = Alert(
            timer_id=timer.id, kind=AlertKind.TIMER_DUE, due_at=timer.ends_at, fired_at=now
        )
        session.add(alert)
        session.flush()
        result.created.append(alert)
        result.fired.append(alert)


def next_end(session: Session, now: datetime) -> datetime | None:
    return session.scalars(
        select(Timer.ends_at)
        .where(Timer.stopped_at.is_(None), Timer.ends_at > now)
        .order_by(Timer.ends_at).limit(1)
    ).first()
