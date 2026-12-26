"""The in-process job that fires alerts.

APScheduler holds no alert state of its own: every tick just calls
`alerts.reconcile`, which reads the jars and their feedings, and the planned
step times of any bake underway, and works out what should exist. A restart
therefore loses nothing — the first tick (and the explicit run at startup)
rebuilds the same picture.
"""

from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.config import get_settings
from app.db import get_sessionmaker
from app.models.base import utcnow
from app.services import alerts, heater, push, timers

log = logging.getLogger("zakvaska.alerts")

JOB_ID = "reconcile_alerts"
TICK_SECONDS = 60

_scheduler: BackgroundScheduler | None = None


def reconcile_now() -> alerts.ReconcileResult:
    """One pass. Safe to call from anywhere, including at startup."""
    with get_sessionmaker()() as session:
        result = alerts.reconcile(session, utcnow())
        if result.changed:
            session.commit()
            for alert in result.fired:
                log.info(
                    "alert fired: %s %s (due %s)",
                    alert.kind.value,
                    alert.subject,
                    alert.due_at,
                )
        else:
            session.rollback()
        _nudges_fired(session, result)
        _push(session)
        _nudges_ahead(session)
        _heater(session)
        _network()
        wake_for_timers(session, utcnow())
        return result


def wake_for_timers(session, now) -> None:
    """Bring the next tick forward to the moment the next timer ends, if
    that is sooner. The same job, so there is never a second tick beside
    it; it goes on once a minute from there."""
    try:
        job = _scheduler.get_job(JOB_ID) if _scheduler is not None else None
        ends = timers.next_end(session, now) if job is not None else None
        if ends is not None and job.next_run_time is not None and ends < job.next_run_time:
            job.modify(next_run_time=ends)
    except Exception as exc:  # noqa: BLE001 - late by a tick, never lost
        log.warning("timer tick skipped: %s", type(exc).__name__)
    finally:
        session.rollback()


def _push(session) -> None:
    """Send what is showing to the phone, if that is switched on.

    After the commit and on its own, so nothing about a phone can undo an
    alert that has fired. `push.deliver` catches a push that fails; this
    catches everything else, because the tick must not die of it. Only the
    kind of error is logged: a traceback could carry a request with it.
    """
    try:
        if push.deliver(session, utcnow()).changed:
            session.commit()
        else:
            session.rollback()
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        log.warning("phone push skipped: %s", type(exc).__name__)


def _nudges_fired(session, result) -> None:
    """Put the assistant's line of each alert that just fired into the
    panel. Its own guard, as the push has: nothing here can stop a tick."""
    try:
        from app.services.assistant import nudges

        if result.fired and nudges.post_fired(session, result.fired, utcnow()):
            session.commit()
        else:
            session.rollback()
    except Exception as exc:  # noqa: BLE001
        session.rollback()
        log.warning("assistant nudges skipped: %s", type(exc).__name__)


def _nudges_ahead(session) -> None:
    """Start asking for the lines of alerts due in the next few minutes.
    After the push, and only starting threads: the tick never waits on a
    model."""
    try:
        from app.services.assistant import nudges

        nudges.request(session, utcnow())
    except Exception as exc:  # noqa: BLE001
        log.warning("assistant nudges skipped: %s", type(exc).__name__)
    finally:
        session.rollback()


def _heater(session) -> None:
    """Run the proofing box's thermostat, if that is switched on.

    Last and on its own, as the push is: `heater.tick` catches what a plug
    can do wrong, and this catches everything else, so no heater can stop
    an alert. It writes nothing, so there is nothing to commit.
    """
    try:
        heater.tick(session, utcnow())
    except Exception as exc:  # noqa: BLE001
        log.warning("heater skipped: %s", type(exc).__name__)
    finally:
        session.rollback()


def _network() -> None:
    """Keep the machine's name on the network pointing at its address,
    which a router may change. Does nothing unless phones are let in."""
    try:
        from app import lan

        lan.tick()
    except Exception as exc:  # noqa: BLE001
        log.warning("network name skipped: %s", type(exc).__name__)


def start() -> BackgroundScheduler | None:
    """Start ticking. Returns None when disabled (ZAKVASKA_SCHEDULER=0)."""
    global _scheduler

    if not get_settings().scheduler_enabled:
        log.info("alert scheduler disabled")
        return None
    if _scheduler is not None:
        return _scheduler

    # Catch up once immediately, so alerts that came due while the process
    # was down fire now rather than at the top of the next minute.
    reconcile_now()

    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        reconcile_now,
        trigger=IntervalTrigger(seconds=TICK_SECONDS),
        id=JOB_ID,
        # If the machine slept, run once on waking rather than N times.
        coalesce=True,
        max_instances=1,
        replace_existing=True,
    )
    scheduler.start()
    _scheduler = scheduler
    with get_sessionmaker()() as session:
        wake_for_timers(session, utcnow())
    log.info("alert scheduler started, every %ss", TICK_SECONDS)
    return scheduler


def shutdown() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
