"""Alerts: a jar that wants feeding, or a bake-day step that is due.

Rows are derived state, not a log: every one of them can be rebuilt from the
jars and their feedings, or from a bake's planned stage times. That is what
makes a restart safe — the scheduler recomputes from the database rather
than holding anything in memory.

One table for both kinds, because the lifecycle is the same and so is the
banner: fire, then acknowledge or snooze. Exactly one of `jar_id`,
`stage_log_id`, `ingredient_id`, `timer_id`, `tube_sample_id`,
`brew_step_id` and `cheese_step_id` is set, and
which one it is says what the alert is about. The third is a supply running
low (`services/supplies.py`), the fourth a timer that ran out
(`services/timers.py`), the last two a step of a kvas brew or of a cheese
(`services/kvas.py`, `services/cheese.py`).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import Enum, ForeignKey, Integer, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, created_at_column
from app.models.enums import AlertKind
from app.models.types import UtcDateTime

if TYPE_CHECKING:
    from app.models.bake import BakeStageLog
    from app.models.brew import BrewStep
    from app.models.cheese import CheeseStep
    from app.models.ingredient import Ingredient
    from app.models.jar import Jar
    from app.models.timer import Timer


class Alert(Base):
    __tablename__ = "alert"
    __table_args__ = (
        # One alert per jar per due moment, and one per stage per due moment.
        # This is what lets the scheduler run every minute and stay
        # idempotent. SQLite treats NULLs as distinct in a unique index, so
        # the two constraints do not get in each other's way: a feeding
        # alert leaves `stage_log_id` null and a stage alert leaves
        # `jar_id` null.
        UniqueConstraint("jar_id", "kind", "due_at", name="one_per_due"),
        UniqueConstraint(
            "stage_log_id", "kind", "due_at", name="one_per_stage_due"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: Set on a feeding alert. Null on a stage alert.
    jar_id: Mapped[int | None] = mapped_column(
        ForeignKey("jar.id", ondelete="CASCADE"), index=True
    )
    #: Set on a stage alert. Null on a feeding alert. CASCADE, because a
    #: stage log that is gone can have nothing outstanding against it.
    stage_log_id: Mapped[int | None] = mapped_column(
        ForeignKey("bake_stage_log.id", ondelete="CASCADE"), index=True
    )
    #: Set on a supply running low. A plain integer added in place, like
    #: every new pointer; there is one such alert per low spell.
    ingredient_id: Mapped[int | None] = mapped_column(Integer, index=True)
    #: Set on a timer that has run out. A plain integer, for the same reason.
    timer_id: Mapped[int | None] = mapped_column(Integer, index=True)
    #: Set on a step of a kvas brew. A plain integer, for the same reason.
    brew_step_id: Mapped[int | None] = mapped_column(Integer, index=True)
    #: Set on a step of a cheese or a kefir. Likewise.
    cheese_step_id: Mapped[int | None] = mapped_column(Integer, index=True)
    #: Set on a sample tube's rise when the sample is nobody's: no bake's
    #: step is waiting for it (`services/tubes.reconcile_alerts`). Likewise.
    tube_sample_id: Mapped[int | None] = mapped_column(Integer, index=True)
    kind: Mapped[AlertKind] = mapped_column(
        Enum(AlertKind, native_enum=False, validate_strings=True, length=16),
        nullable=False,
        default=AlertKind.FEED_DUE,
    )

    # When the jar became (or becomes) due.
    due_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False, index=True)
    # Set the moment the alert actually goes off. None means still pending.
    fired_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # Set when dismissed, or automatically when the jar is fed.
    acknowledged_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # Pushes the trigger later without losing why the alert existed.
    snoozed_until: Mapped[datetime | None] = mapped_column(UtcDateTime)

    # The phone push (services/push.py). `pushed_at` is the last time this
    # alert reached the phone, and is what makes a push happen exactly once:
    # a second tick, a restart or a second scheduler all find it set. A
    # snooze that has since run out is later than it, which is what sends
    # the alert again. A failure leaves it alone and is written down here
    # instead, so the settings page can say what went wrong.
    pushed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    push_error: Mapped[str | None] = mapped_column(Text)
    push_failed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    # One short line from the assistant panel's model about what to do now
    # (services/assistant/nudges.py), asked for a few minutes before the
    # alert is due so it is ready when it fires. Null is a plain alert.
    nudge: Mapped[str | None] = mapped_column(Text)

    created_at = created_at_column()

    jar: Mapped[Jar | None] = relationship(back_populates="alerts")
    stage_log: Mapped[BakeStageLog | None] = relationship(
        back_populates="alerts"
    )
    ingredient: Mapped[Ingredient | None] = relationship(
        primaryjoin="foreign(Alert.ingredient_id) == Ingredient.id", viewonly=True
    )
    timer: Mapped[Timer | None] = relationship(
        primaryjoin="foreign(Alert.timer_id) == Timer.id", viewonly=True
    )
    brew_step: Mapped[BrewStep | None] = relationship(
        primaryjoin="foreign(Alert.brew_step_id) == BrewStep.id", viewonly=True
    )
    cheese_step: Mapped[CheeseStep | None] = relationship(
        primaryjoin="foreign(Alert.cheese_step_id) == CheeseStep.id", viewonly=True
    )

    @property
    def effective_due_at(self) -> datetime:
        """When this should go off, taking a snooze into account."""
        return self.snoozed_until or self.due_at

    @property
    def is_acknowledged(self) -> bool:
        return self.acknowledged_at is not None

    @property
    def is_pending(self) -> bool:
        """Due in the future, not yet gone off."""
        return self.fired_at is None and self.acknowledged_at is None

    def is_snoozed_at(self, now: datetime) -> bool:
        return self.snoozed_until is not None and now < self.snoozed_until

    def is_showing_at(self, now: datetime) -> bool:
        """Fired, not dealt with, and not currently snoozed away."""
        return (
            self.fired_at is not None
            and self.acknowledged_at is None
            and not self.is_snoozed_at(now)
        )

    @property
    def is_about_a_bake(self) -> bool:
        return self.stage_log_id is not None

    @property
    def is_about_a_supply(self) -> bool:
        return self.ingredient_id is not None

    @property
    def is_about_a_timer(self) -> bool:
        return self.timer_id is not None

    @property
    def is_about_a_tube(self) -> bool:
        return self.tube_sample_id is not None

    @property
    def is_about_a_brew(self) -> bool:
        return self.brew_step_id is not None

    @property
    def is_about_a_cheese(self) -> bool:
        return self.cheese_step_id is not None

    @property
    def subject(self) -> str:
        """What to call this alert in one short phrase.

        A preheat is about the oven rather than about the step it is
        counted back from, so it does not borrow that step's name — being
        told "Bake" three quarters of an hour early would read as the
        bake being due. The sentence with the temperature and the minutes
        in it is `services.alerts.headline`, which knows the display unit.
        """
        if self.kind.is_preheat:
            return "Preheat the oven"
        # Likewise a fold and the lid: both happen in the middle of a step,
        # and the step's own name would say that step was due.
        if self.kind is AlertKind.FOLD_DUE:
            return "Stretch and fold"
        if self.kind is AlertKind.LID_OFF_DUE:
            return "Take the lid off"
        if self.tube_sample_id is not None:
            return "A sample tube — the sample has risen"
        if self.kind is AlertKind.RISE_READY:
            name = self.stage_log.name if self.stage_log is not None else "The dough"
            return f"{name} — the sample has risen"
        if self.stage_log is not None:
            return self.stage_log.name
        if self.ingredient_id is not None:
            what = self.ingredient.title if self.ingredient is not None else "A supply"
            return f"{what} is running low"
        if self.timer_id is not None:
            return self.timer.label if self.timer is not None else "Timer"
        if self.brew_step_id is not None:
            return self.brew_step.name if self.brew_step is not None else "Kvas"
        if self.cheese_step_id is not None:
            return self.cheese_step.name if self.cheese_step is not None else "Cheese"
        return self.jar.name if self.jar is not None else "something"

    @property
    def url(self) -> str:
        """Where tapping the alert should take you, to deal with it."""
        if self.stage_log is not None:
            return f"/bakes/{self.stage_log.bake_id}"
        if self.ingredient_id is not None:
            return f"/supplies/{self.ingredient_id}"
        if self.timer_id is not None:
            return "/"
        if self.tube_sample_id is not None:
            return "/box"
        if self.brew_step_id is not None:
            return f"/kvas/{self.brew_step.brew_id}" if self.brew_step is not None else "/kvas"
        if self.cheese_step_id is not None:
            return f"/cheese/{self.cheese_step.cheese_id}" if self.cheese_step is not None else "/cheese"
        return f"/jars/{self.jar_id}/feed"

    def __repr__(self) -> str:
        return (
            f"Alert(jar_id={self.jar_id!r}, due_at={self.due_at!r}, "
            f"fired={self.fired_at is not None}, ack={self.is_acknowledged})"
        )
