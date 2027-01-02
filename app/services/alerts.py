"""Alerts: jars that want feeding, and bake-day steps that are due.

The whole table is derived: `reconcile` rebuilds it from the jars and their
feedings, and from the planned times on a live bake's steps, so it is safe to
run every minute and safe to run again after a restart. Nothing about a
pending alert lives in memory, which is what makes "restart mid-countdown
still fires" true rather than hopeful.

Lifecycle of one alert:

    created (pending)  --now >= due_at-->  fired  --ack / feeding-->  done
                                             |
                                          snoozed (hidden until snoozed_until)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, selectinload

from app.models.alert import Alert
from app.models.bake import Bake, BakeStageLog
from app.models.enums import AlertKind, BakeMethod
from app.models.feeding import Feeding
from app.models.jar import Jar
from app.models.recipe import RecipeVersion
from app.models.timer import Timer
from app.models.brew import BrewStep
from app.models.cheese import CheeseStep
from app.services import cheese, followalong, kvas, timers
from app.services.schedule import last_feeding, next_due_at
from app.services.units import format_temp

# Offered in the UI; "custom" is any number of minutes.
SNOOZE_CHOICES = ((30, "30 min"), (120, "2 hours"))


@dataclass
class ReconcileResult:
    created: list[Alert] = field(default_factory=list)
    fired: list[Alert] = field(default_factory=list)
    dropped: int = 0
    #: Bakes under way that were given their hours on this pass. A change
    #: like any other: the tick commits only when something changed.
    laid_out: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.created or self.fired or self.dropped or self.laid_out)


def _pending_alerts(session: Session, jar_id: int) -> list[Alert]:
    return list(
        session.scalars(
            select(Alert).where(
                Alert.jar_id == jar_id,
                Alert.fired_at.is_(None),
                Alert.acknowledged_at.is_(None),
            )
        )
    )


def _pending_stage_alerts(
    session: Session, log_id: int, kind: AlertKind
) -> list[Alert]:
    """One kind at a time: a step can have alerts of two kinds against it.

    Without the kind, the sweep that drops superseded step alerts would take
    the pending preheat alert with them on every tick, and the heads-up
    would be created and deleted forever without ever going off.
    """
    return list(
        session.scalars(
            select(Alert).where(
                Alert.stage_log_id == log_id,
                Alert.kind == kind,
                Alert.fired_at.is_(None),
                Alert.acknowledged_at.is_(None),
            )
        )
    )


def _drop_superseded(
    session: Session, jar_id: int, keep_due: datetime | None
) -> int:
    """Remove alerts that are waiting for a moment that will never come.

    An alert that never fired carries no history — if the jar was fed early,
    or moved to the fridge, the old prediction is simply wrong. Fired ones are
    left alone, because those did happen.
    """
    dropped = 0
    for alert in _pending_alerts(session, jar_id):
        if keep_due is None or alert.due_at != keep_due:
            session.delete(alert)
            dropped += 1
    return dropped


def due_at(
    session: Session,
    jar: Jar,
    previous: Feeding | None,
    now: datetime,
) -> datetime | None:
    """When this jar is next due a feed.

    The *planned* feed wins where there is a plan, which is what makes a
    moved feed actually change when the app prompts — the whole point of
    being able to move one. The fixed interval stays the fallback for a jar
    with no plan: one that has never been fed, or one in the fridge, where a
    daily rhythm is not what is happening.

    Looks only a fortnight ahead. A plan is a repeating grid, so the first
    feed on it is all this needs, and asking for more would be arithmetic
    thrown away.
    """
    from app.services import plan as plan_service

    made = plan_service.jar_plan(
        session, jar, now=now, until=now + timedelta(days=14)
    )
    if made.has_plan:
        return made.next_feed_at
    return next_due_at(jar, previous.fed_at if previous else None)


def reconcile(session: Session, now: datetime) -> ReconcileResult:
    """Bring the alert table in line with the jars. Idempotent."""
    result = ReconcileResult()

    jars = list(
        session.scalars(select(Jar).where(Jar.archived.is_(False)))
    )

    for jar in jars:
        previous = last_feeding(session, jar.id)
        due = due_at(session, jar, previous, now)

        # Dormant, dried, archived or never fed: nothing to chase.
        result.dropped += _drop_superseded(session, jar.id, due)
        if due is None:
            continue

        alert = session.scalars(
            select(Alert).where(
                Alert.jar_id == jar.id,
                Alert.kind == AlertKind.FEED_DUE,
                Alert.due_at == due,
            )
        ).first()

        if alert is None:
            alert = Alert(jar_id=jar.id, kind=AlertKind.FEED_DUE, due_at=due)
            session.add(alert)
            session.flush()
            result.created.append(alert)

        if alert.is_pending and now >= alert.effective_due_at:
            alert.fired_at = now
            result.fired.append(alert)

    _reconcile_stages(session, now, result)

    # And the cupboard: a supply that has run low. Its own module, because
    # what is on hand is a sum over feedings, bakes and purchases.
    from app.services import supplies

    supplies.reconcile_alerts(session, now, result)
    timers.reconcile_alerts(session, now, result)
    from app.services import tubes

    tubes.reconcile_alerts(session, now, result)
    kvas.reconcile_alerts(session, now, result)
    cheese.reconcile_alerts(session, now, result)

    session.flush()
    return result


def _reconcile_stages(
    session: Session, now: datetime, result: ReconcileResult
) -> None:
    """The same thing again, for the steps of a bake that is underway.

    Derived in exactly the same way: the planned times on the stage logs are
    the only state, so re-planning a bake or ticking a step off changes what
    should exist and the next tick brings the table into line.
    """
    grace = now - timedelta(hours=followalong.STAGE_GRACE_H)

    from app.services import tubes

    for bake in followalong.live_bakes(session):
        # A bake under way with no hours on it gets them here, so one begun
        # before it could be, or through an assistant, is laid out by the
        # next tick.
        if followalong.lay_out(session, bake, now=now):
            result.laid_out += 1
        for log in bake.stage_logs:
            due = followalong.stage_due_moments(log)
            if tubes.watching(session, log, now):
                # A sample of this dough is being read: the rise is done
                # when it says so, and the clock's end says nothing.
                due = tuple(at for at in due if at != log.planned_end)
            _reconcile_moments(
                session,
                log,
                AlertKind.STAGE_DUE,
                due,
                now=now,
                grace=grace,
                result=result,
            )
            # The oven going on is its own kind of alert about the same
            # step: a different moment, different words, and a sweep of
            # its own, so neither can drop the other's pending alert.
            preheat = followalong.preheat_moment(log)
            _reconcile_moments(
                session,
                log,
                AlertKind.PREHEAT_DUE,
                (preheat,) if preheat is not None else (),
                now=now,
                grace=grace,
                result=result,
            )
            # And the two that come part-way through a step. Again a kind
            # each, so a fold coming due cannot sweep away the alert for
            # the bulk it is part of.
            _reconcile_moments(
                session,
                log,
                AlertKind.FOLD_DUE,
                followalong.fold_moments(log),
                now=now,
                grace=grace,
                result=result,
            )
            lid_off = followalong.lid_off_moment(log)
            _reconcile_moments(
                session,
                log,
                AlertKind.LID_OFF_DUE,
                (lid_off,) if lid_off is not None else (),
                now=now,
                grace=grace,
                result=result,
            )
            # What the sample tube saw: the one alert here that comes from
            # the dough and not from the plan.
            _reconcile_moments(
                session,
                log,
                AlertKind.RISE_READY,
                tubes.ready_moments(session, log),
                now=now,
                grace=grace,
                result=result,
            )


def _reconcile_moments(
    session: Session,
    log: BakeStageLog,
    kind: AlertKind,
    moments: tuple[datetime, ...],
    *,
    now: datetime,
    grace: datetime,
    result: ReconcileResult,
) -> None:
    """Make the alerts of one kind against one step match `moments` exactly.

    Create what is missing, drop what is no longer wanted, fire what is due.
    Idempotent, which is what lets the scheduler call it every minute.
    """
    wanted = {moment for moment in moments if moment >= grace}

    for alert in _pending_stage_alerts(session, log.id, kind):
        if alert.due_at not in wanted:
            session.delete(alert)
            result.dropped += 1

    for due in sorted(wanted):
        alert = session.scalars(
            select(Alert).where(
                Alert.stage_log_id == log.id,
                Alert.kind == kind,
                Alert.due_at == due,
            )
        ).first()

        if alert is None:
            alert = Alert(stage_log_id=log.id, kind=kind, due_at=due)
            session.add(alert)
            session.flush()
            result.created.append(alert)

        if alert.is_pending and now >= alert.effective_due_at:
            alert.fired_at = now
            result.fired.append(alert)


# --- What an alert says -------------------------------------------------


def headline(alert: Alert, temp_unit: str = "F") -> str:
    """The one line this alert puts in front of the baker.

    Everything except a preheat says what it has always said: the jar's name
    or the step's. A preheat has to say more than its subject, because the
    useful part is the two numbers — how hot, and how long you have got —
    and it needs the display unit to say the first of them, which is why
    this takes the unit rather than living on the model.
    """
    if alert.kind.is_brew:
        return kvas.headline(alert)
    if alert.kind.is_cheese:
        return cheese.headline(alert)
    if alert.tube_sample_id is not None:
        from sqlalchemy.orm import object_session

        from app.models import TubeSample
        from app.services import tubes

        session = object_session(alert)
        sample = session.get(TubeSample, alert.tube_sample_id) if session is not None else None
        return tubes.said_alone(session, sample, alert.due_at) if sample is not None else alert.subject
    log = alert.stage_log
    if log is None:
        return alert.subject

    if alert.kind is AlertKind.FOLD_DUE:
        # Which set, when that can still be read off the step. A fold whose
        # step has since been restarted or finished just says what it is.
        sets = followalong.fold_moments(log)
        if alert.due_at in sets:
            return (
                f"Stretch and fold — set {sets.index(alert.due_at) + 1} "
                f"of {len(sets)}"
            )
        return alert.subject

    if alert.kind is AlertKind.RISE_READY:
        from sqlalchemy.orm import object_session

        from app.services import tubes

        session = object_session(alert)
        sample = tubes.sample_for(session, log) if session is not None else None
        if sample is None:
            return alert.subject
        rise = tubes.rise_of(session, sample, log.rise_pct, alert.due_at)
        if rise.ready_at is None:
            return alert.subject
        return tubes.said(rise, log, tubes.following(log))

    if alert.kind is AlertKind.LID_OFF_DUE:
        left = (log.planned_min or 0) - (log.lid_off_after_min or 0)
        return (
            f"Take the lid off — {left} min to go" if left > 0 else alert.subject
        )

    if not alert.kind.is_preheat:
        return alert.subject

    what = "the oven and pot" if _uses_a_pot(log) else "the oven"
    celsius = log.planned_temp_c
    if celsius is None and log.bake is not None:
        celsius = log.bake.oven_temp_c
    to_temp = f" to {format_temp(celsius, temp_unit)}" if celsius is not None else ""
    lead = log.preheat_lead_min
    in_min = f" — bake in {lead} min" if lead else ""
    return f"Preheat {what}{to_temp} now{in_min}"


def _uses_a_pot(log: BakeStageLog) -> bool:
    """Whether there is a cast-iron pot in there to come up to temperature."""
    return log.bake is not None and log.bake.method is BakeMethod.DUTCH_OVEN


def showing(session: Session, now: datetime) -> list[Alert]:
    """Alerts the user should see right now, most overdue first."""
    return list(
        session.scalars(
            select(Alert)
            .where(
                Alert.fired_at.is_not(None),
                Alert.acknowledged_at.is_(None),
                or_(Alert.snoozed_until.is_(None), Alert.snoozed_until <= now),
            )
            .options(
                selectinload(Alert.jar),
                selectinload(Alert.ingredient),
                selectinload(Alert.timer),
                selectinload(Alert.brew_step).selectinload(BrewStep.brew),
                selectinload(Alert.cheese_step).selectinload(CheeseStep.cheese),
                selectinload(Alert.stage_log)
                .selectinload(BakeStageLog.bake)
                .selectinload(Bake.version)
                .selectinload(RecipeVersion.recipe),
            )
            .order_by(Alert.due_at)
        )
    )


def acknowledge(session: Session, alert: Alert, now: datetime) -> Alert:
    if alert.acknowledged_at is None:
        alert.acknowledged_at = now
    # Answered in the banner is answered on the clock too.
    if alert.timer_id is not None and (timer := session.get(Timer, alert.timer_id)):
        timers.stop(session, timer, now)
    session.flush()
    return alert


def snooze(session: Session, alert: Alert, now: datetime, minutes: int) -> Alert:
    """Hide an alert for a while without pretending it was dealt with."""
    if minutes <= 0:
        raise ValueError("Snooze must be a positive number of minutes")
    alert.snoozed_until = now + timedelta(minutes=minutes)
    # A timer given more time counts down again; the same alert rings.
    if alert.timer_id is not None and (timer := session.get(Timer, alert.timer_id)):
        timer.ends_at = alert.snoozed_until
    session.flush()
    return alert


def acknowledge_for_jar(session: Session, jar_id: int, now: datetime) -> int:
    """Clear every outstanding alert on a jar. Called when it gets fed."""
    return _acknowledge_where(session, now, Alert.jar_id == jar_id)


def acknowledge_for_stage(session: Session, log_id: int, now: datetime) -> int:
    """Clear a step's alerts. Called when the step is tapped started or done."""
    return _acknowledge_where(session, now, Alert.stage_log_id == log_id)


def acknowledge_for_bake(session: Session, bake: Bake, now: datetime) -> int:
    """Clear the whole bake's alerts. Called when it is finished or archived."""
    ids = [log.id for log in bake.stage_logs]
    if not ids:
        return 0
    return _acknowledge_where(session, now, Alert.stage_log_id.in_(ids))


def _acknowledge_where(session: Session, now: datetime, condition) -> int:
    outstanding = session.scalars(
        select(Alert).where(
            condition,
            Alert.acknowledged_at.is_(None),
            Alert.fired_at.is_not(None),
        )
    )
    count = 0
    for alert in outstanding:
        alert.acknowledged_at = now
        count += 1
    session.flush()
    return count
