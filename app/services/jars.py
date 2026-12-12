"""Jar lifecycle, the timeline, and the dashboard view model.

Jars are never deleted — archiving keeps the lab-notebook history intact
(CLAUDE.md).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime
from collections.abc import Sequence
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.base import utcnow
from app.models.enums import JarState
from app.models.feeding import Feeding
from app.models.jar import Jar
from app.models.jar_state_change import JarStateChange
from app.models.observation import Observation
from app.services import alerts as alert_service, charts, derived
from app.services.timing import Band
from app.services.schedule import FeedStatus, feed_status, last_feeding

EventKind = Literal["feeding", "observation", "state_change"]


def list_jars(session: Session, *, include_archived: bool = False) -> list[Jar]:
    stmt = select(Jar).order_by(Jar.archived, Jar.is_control, Jar.name)
    if not include_archived:
        stmt = stmt.where(Jar.archived.is_(False))
    return list(session.scalars(stmt))


def get_jar(session: Session, jar_id: int) -> Jar | None:
    return session.scalars(
        select(Jar)
        .where(Jar.id == jar_id)
        .options(selectinload(Jar.parent), selectinload(Jar.children))
    ).first()


def create_jar(session: Session, **fields: Any) -> Jar:
    """Create a jar and open its state history with the state it started in."""
    jar = Jar(**fields)
    session.add(jar)
    session.flush()  # need jar.id for the state change

    session.add(
        JarStateChange(
            jar_id=jar.id,
            from_state=None,  # nothing to come from: the jar is new
            to_state=jar.state,
            changed_at=jar.created_at or utcnow(),
            note="Jar created",
        )
    )
    session.flush()
    return jar


def update_jar(session: Session, jar: Jar, *, state_note: str | None = None, **fields: Any) -> Jar:
    """Apply changes, logging a state change if the state actually moved."""
    previous_state = jar.state

    for key, value in fields.items():
        setattr(jar, key, value)

    new_state = jar.state
    if new_state != previous_state:
        session.add(
            JarStateChange(
                jar_id=jar.id,
                from_state=previous_state,
                to_state=new_state,
                changed_at=utcnow(),
                note=state_note,
            )
        )

    session.flush()
    return jar


def set_state(
    session: Session, jar: Jar, new_state: JarState, note: str | None = None
) -> Jar:
    return update_jar(session, jar, state=new_state, state_note=note)


def set_archived(session: Session, jar: Jar, archived: bool) -> Jar:
    jar.archived = archived
    session.flush()
    return jar


def log_feeding(session: Session, jar: Jar, **fields: Any) -> Feeding:
    feeding = Feeding(jar_id=jar.id, **fields)
    session.add(feeding)
    session.flush()
    # Feeding the jar is the real answer to "feed this jar", so it settles
    # any alert that was asking. Done here rather than in the route so every
    # caller gets it.
    alert_service.acknowledge_for_jar(session, jar.id, utcnow())
    return feeding


def log_observation(session: Session, jar: Jar, **fields: Any) -> Observation:
    observation = Observation(jar_id=jar.id, **fields)
    session.add(observation)
    session.flush()
    return observation


def update_feeding(
    session: Session, feeding: Feeding, *, edited_by: str | None, now: datetime, **changes: Any
) -> Feeding:
    """Correct a feeding that was written down wrong. Only the fields given
    change; `source` keeps saying how it was first written, and `edited_by`
    says who put it right."""
    for key, value in changes.items():
        setattr(feeding, key, value)
    feeding.edited_by = edited_by
    feeding.edited_at = now
    session.flush()
    return feeding


def update_observation(
    session: Session, observation: Observation, *, edited_by: str | None, now: datetime, **changes: Any
) -> Observation:
    """Correct a note on a jar's timeline, as update_feeding does a feed."""
    for key, value in changes.items():
        setattr(observation, key, value)
    observation.edited_by = edited_by
    observation.edited_at = now
    session.flush()
    return observation


def feeding_defaults(session: Session, jar: Jar) -> dict[str, Any]:
    """Pre-fill the 'Fed it' form from this jar's last feeding.

    The common case is feeding the same way as last time, so the form should
    already be correct and take one tap.
    """
    previous = last_feeding(session, jar.id)
    if previous is None:
        return {
            "starter_g": 20.0,
            "flour_g": 40.0,
            "water_g": 40.0,
            "flour_type": jar.flour_type,
            "ambient_temp_c": None,
            "water_temp_c": None,
        }
    return {
        "starter_g": previous.starter_g,
        "flour_g": previous.flour_g,
        "water_g": previous.water_g,
        "flour_type": previous.flour_type or jar.flour_type,
        "ambient_temp_c": previous.ambient_temp_c,
        "water_temp_c": previous.water_temp_c,
    }


@dataclass(frozen=True)
class TimelineEvent:
    kind: EventKind
    at: datetime
    obj: Any
    detail: dict[str, Any]


def timeline(session: Session, jar: Jar) -> list[TimelineEvent]:
    """Feedings, observations and state changes in one list, newest first."""
    events: list[TimelineEvent] = []

    for feeding in session.scalars(
        select(Feeding).where(Feeding.jar_id == jar.id)
    ):
        events.append(
            TimelineEvent(
                kind="feeding",
                at=feeding.fed_at,
                obj=feeding,
                detail=derived.describe_feeding(feeding),
            )
        )

    for observation in session.scalars(
        select(Observation).where(Observation.jar_id == jar.id)
    ):
        events.append(
            TimelineEvent(
                kind="observation",
                at=observation.observed_at,
                obj=observation,
                detail=derived.describe_observation(observation),
            )
        )

    for change in session.scalars(
        select(JarStateChange).where(JarStateChange.jar_id == jar.id)
    ):
        events.append(
            TimelineEvent(
                kind="state_change",
                at=change.changed_at,
                obj=change,
                detail={},
            )
        )

    # Newest first; id as tiebreaker so same-second entries stay stable.
    events.sort(key=lambda e: (e.at, getattr(e.obj, "id", 0)), reverse=True)
    return events


def rise_series(
    session: Session, jars: Sequence[Jar]
) -> list[charts.SeriesInput]:
    """Each jar's measured rises, oldest first, ready to plot.

    One query for every jar on the page rather than one per jar, and jars
    with nothing measured are left out: an empty line in the legend reads
    as a jar that failed rather than one that was never put under a ruler.
    """
    if not jars:
        return []

    by_jar: dict[int, list[charts.Sample]] = {jar.id: [] for jar in jars}
    for observation in session.scalars(
        select(Observation)
        .where(Observation.jar_id.in_(list(by_jar)))
        .order_by(Observation.observed_at, Observation.id)
    ):
        value = derived.rise_pct(
            observation.start_height_mm, observation.height_mm
        )
        if value is None:
            continue
        by_jar[observation.jar_id].append(
            charts.Sample(at=observation.observed_at, value=value)
        )

    return [
        charts.SeriesInput(
            name=jar.name,
            samples=by_jar[jar.id],
            is_control=jar.is_control,
        )
        for jar in jars
        if by_jar[jar.id]
    ]


class Life(enum.StrEnum):
    """How lively a jar looks this minute: the one value its drawing moves by.

    Read off the clock from what is already known about the jar, and never
    stored. Deliberately coarser than `timing.Band`: a drawing has room for
    three speeds and a stillness, not five shades of readiness.
    """

    #: Rising, or at its peak: bubbles coming up briskly.
    ACTIVE = "active"
    #: Over the top and on its way to the next feed: the bubbles slow.
    HUNGRY = "hungry"
    #: The feed is due, or it has sat twice as long as it needed: nothing
    #: comes up any more, and a grey haze gathers over the starter.
    OVERDUE = "overdue"
    #: In the fridge, dormant, dried or put away. Asleep is not dying, so
    #: it is drawn still and without the haze.
    RESTING = "resting"


def life_of(jar: Jar, band: Band | str | None = None, overdue: bool = False) -> Life:
    """The jar's `Life`, from its state, its readiness band and its feed status.

    `band` is where the planner puts the jar between feeds, or None for a jar
    with no cycle to read (never fed, or fed with no starter carried over).
    Templates hand the band over as its string value, so both are taken.
    """
    if jar.archived or jar.state is not JarState.ACTIVE:
        return Life.RESTING
    band = Band(band) if band else None
    if overdue or band is Band.HUNGRY:
        return Life.OVERDUE
    if band in (Band.OK, Band.PAST):
        return Life.HUNGRY
    return Life.ACTIVE


@dataclass(frozen=True)
class JarCard:
    jar: Jar
    status: FeedStatus
    last_feeding: Feeding | None
    last_observation: Observation | None

    @property
    def rise_pct(self) -> float | None:
        """How far it climbed when last measured, so the drawn jar can fill."""
        if self.last_observation is None:
            return None
        return derived.rise_pct(
            self.last_observation.start_height_mm,
            self.last_observation.height_mm,
        )


def jar_card(session: Session, jar: Jar, now: datetime) -> JarCard:
    from app.services import alerts as alert_service

    previous = last_feeding(session, jar.id)
    observation = session.scalars(
        select(Observation)
        .where(Observation.jar_id == jar.id)
        .order_by(Observation.observed_at.desc(), Observation.id.desc())
        .limit(1)
    ).first()
    return JarCard(
        jar=jar,
        # The same resolver the alerts use, so a card never names a time the
        # alert disagrees with.
        status=feed_status(
            jar,
            previous.fed_at if previous else None,
            now,
            due=alert_service.due_at(session, jar, previous, now),
        ),
        last_feeding=previous,
        last_observation=observation,
    )


def dashboard(session: Session, now: datetime) -> list[JarCard]:
    """Active jars, the ones needing attention first."""
    cards = [jar_card(session, jar, now) for jar in list_jars(session)]

    def sort_key(card: JarCard) -> tuple:
        return (
            not card.status.is_overdue,          # overdue first
            card.status.next_due_at is None,     # then jars with a schedule
            card.status.next_due_at or now,      # soonest due next
            card.jar.name.lower(),
        )

    cards.sort(key=sort_key)
    return cards
