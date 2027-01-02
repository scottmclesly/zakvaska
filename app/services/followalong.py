"""Following a bake along: a plan turned into a bake, and where it has got to.

The planner (`services.bakeplan`) answers "when would everything happen?".
This is what happens next: the plan is written down as a bake with a planned
time against every step, and from then on the question changes to "what am I
meant to be doing right now, and how far behind am I?".

Three jobs, in the order they come up on a bake day:

* `start_from_plan` copies a plan into a `bake` and its `bake_stage_log`
  rows. Copied, never referenced — the same reason the stage names and
  durations are copied out of the recipe version: the plan a loaf was baked
  to is part of the record.
* `now_view` reads the stage logs back against the clock, so the bake page
  can say what is underway, what is next to do, and what the plan has
  drifted into. Nothing is stored for this; it is all arithmetic on the
  times already written down.
* `replan` moves every step that has not happened yet, chaining them from
  this moment. Planned times are the only thing it touches, so the actual
  times — what really happened — stay exactly as they were tapped in.

Conflicts are deliberately *not* stored. Busy blocks can be edited after a
bake has started, and a step that clashes with a sleep block only clashes
while that block is there, so the running sheet asks `bakeplan.conflict_for`
again on every render. One rule, so a plan and a bake underway cannot
disagree about what lands in the night.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models.bake import Bake, BakeStageLog
from app.models.enums import BakeMethod, BakeStatus
from app.models.recipe import RecipeVersion
from app.services import bakeplan
from app.services import busy as busy_service
from app.services import settings_store
from app.services.bakeplan import BakePlan, Step, StepSpec
from app.services.busy import BusyInterval

#: The planner's waiting step is the gap *before* the bake, not a step of
#: it, so it is not written down as one. The bake simply starts when the
#: first real step does.
NOT_A_STEP = ("wait",)

#: Which generated step is the one whose length actually measures the jar.
LEVAIN_STEP = "levain_rise"

#: The steps that are baking. The oven has to be hot for the first of them.
BAKE_STEPS = bakeplan.BAKE_KEYS
#: A recipe that preheats as a stage of its own needs no second heads-up.
PREHEAT_STEP = "preheat"


# --- A plan, written down -----------------------------------------------


def start_from_plan(
    session: Session,
    *,
    version: RecipeVersion,
    plan: BakePlan,
    now: datetime,
    jar_id: int | None = None,
    method: BakeMethod = BakeMethod.OVEN,
    equipment_program_id: int | None = None,
    crust_setting: str | None = None,
    loaf_size: str | None = None,
    oven_temp_c: float | None = None,
    total_flour_g: float | None = None,
    preheat_lead_min: int | None = None,
    levain_built_at: datetime | None = None,
) -> Bake:
    """Create a bake carrying the plan's times, step by step.

    A plan that starts now (or started a moment ago) makes a bake already
    in progress. A plan for tomorrow morning makes a planned one: the times
    are written down and the alerts will fire from them, but nothing is
    pretended to have begun.

    `preheat_lead_min` is how much warning the oven wants; left out, it
    comes from the method and the settings. It lands on the bake step and
    nowhere else, which is what makes the heads-up move when that step does
    without putting a step in the chain that would push the bake back.

    `levain_built_at` is for a plan that began with a levain already made:
    its rise is written down as running since then, because it is.
    """
    steps = tuple(one for one in plan.steps if one.key not in NOT_A_STEP)
    begins = _whole_minute(steps[0].start if steps else plan.start)
    underway = begins <= now

    # Lid on and lid off are two steps of one bake: the oven is hot for the
    # first, and the loaf is in for the length of both.
    bake_min = None
    baking = next((one for one in steps if one.key in BAKE_STEPS), None)
    if baking is not None:
        bake_min = round(
            sum(one.duration_min for one in steps if one.key in BAKE_STEPS)
        )
        if oven_temp_c is None:
            oven_temp_c = baking.spec.temp_c
    own_preheat = any(one.key == PREHEAT_STEP for one in steps)

    lead = (
        settings_store.preheat_lead_min(session, method)
        if preheat_lead_min is None
        else preheat_lead_min
    )

    bake = Bake(
        recipe_version_id=version.id,
        jar_id=jar_id,
        method=method,
        equipment_program_id=equipment_program_id,
        crust_setting=crust_setting,
        loaf_size=loaf_size,
        oven_temp_c=oven_temp_c,
        bake_min=bake_min,
        total_flour_g=total_flour_g,
        started_at=begins if underway else None,
        status=BakeStatus.IN_PROGRESS if underway else BakeStatus.PLANNED,
    )
    session.add(bake)
    session.flush()

    # Chained from the rounded minutes rather than copied off the plan, so
    # one step's planned end is exactly the next one's planned start. The
    # plan works in fractions of a minute; a written-down plan that left
    # fifteen-second gaps between its steps would have moments falling
    # between two of them, and "what is on right now" would find nothing.
    at = begins
    for seq, step in enumerate(steps):
        minutes = round(step.duration_min)
        # A stage of the baker's own that stands for nothing we know keeps
        # no key, so it is read by its name like any other recipe stage.
        key = None if step.key.startswith("stage-") else step.key
        first_bake = step is baking
        temp_c = step.spec.temp_c
        if temp_c is None and first_bake:
            temp_c = oven_temp_c
        session.add(
            BakeStageLog(
                bake_id=bake.id,
                seq=seq,
                name=step.name,
                step_key=key,
                planned_min=minutes,
                model_min=(
                    round(step.spec.model_min)
                    if step.spec.model_min is not None
                    else None
                ),
                planned_temp_c=temp_c,
                planned_start=at,
                preheat_lead_min=(
                    lead if first_bake and not own_preheat else None
                ),
                **midway_reminders(
                    session, key=key, name=step.name, method=method,
                    minutes=minutes, version=version,
                ),
                # What the recipe says the step asks for, where it says.
                notes=step.spec.stage_note,
                actual_start=(
                    levain_built_at
                    if seq == 0
                    and step.key == LEVAIN_STEP
                    and levain_built_at is not None
                    and levain_built_at <= now
                    else None
                ),
                hands_on=step.hands_on,
                must_be_home=step.must_be_home,
            )
        )
        at += timedelta(minutes=minutes)
    session.flush()
    session.refresh(bake)
    return bake


def _whole_minute(moment: datetime) -> datetime:
    """Planned times are read off a clock, so they live on whole minutes."""
    return moment.replace(second=0, microsecond=0)


# --- Reading the plan back off the bake ---------------------------------


def planned_steps(
    bake: Bake, *, busy: Sequence[BusyInterval] = ()
) -> tuple[Step, ...]:
    """The bake's planned steps, as the planner's own `Step`s.

    Which means the same timeline drawing and the same conflict rule serve
    a plan on the /plan page and a bake already in the oven.
    """
    intervals = list(busy)
    steps: list[Step] = []
    for log in bake.stage_logs:
        if log.planned_start is None:
            continue
        spec = StepSpec(
            key=log.step_key or f"stage-{log.seq}",
            name=log.name,
            duration_min=float(log.planned_min or 0),
            hands_on=log.hands_on,
            must_be_home=log.must_be_home,
        )
        end = log.planned_end or log.planned_start
        steps.append(
            Step(
                spec=spec,
                start=log.planned_start,
                end=end,
                conflict=bakeplan.conflict_for(
                    spec, log.planned_start, end, intervals
                ),
            )
        )
    return tuple(steps)


#: What a step on the bake's timeline is drawn as: what happened, what is
#: happening, or what the plan still says.
DONE = "done"
RUNNING = "running"
AHEAD = "ahead"


@dataclass(frozen=True)
class DrawnStep(Step):
    """A step placed where it belongs on the bake's own timeline."""

    state: str = AHEAD
    #: For a step under way: when it is meant to end — its held end (a
    #: cold retard), else its planned length from when it really began.
    #: The bar is solid to now and outlined from now to here, so a long
    #: step keeps its whole span on the picture instead of a tick at its
    #: start. Null for every other step, and for one with no length.
    until: datetime | None = None

    @property
    def is_moment(self) -> bool:
        """Done, and took no time at all: a step skipped, or folded into
        the one before it. Drawn as a mark, never as a block."""
        return self.state == DONE and self.end <= self.start

    @property
    def is_overdue(self) -> bool:
        """Under way and already past when it was meant to end."""
        return (
            self.state == RUNNING
            and self.until is not None
            and self.until <= self.end
        )

    @property
    def to_come(self) -> datetime | None:
        """The end of the outlined rest of a step under way, if any is left."""
        if self.state != RUNNING or self.until is None or self.until <= self.end:
            return None
        return self.until

    @property
    def reach(self) -> datetime:
        """The last moment the picture has to hold for this step."""
        return self.to_come or self.end


def drawn_steps(
    bake: Bake, *, now: datetime, busy: Sequence[BusyInterval] = ()
) -> tuple[DrawnStep, ...]:
    """The bake's steps as they really went, for drawing "The day".

    A finished step runs from when it really began to when it really
    ended, one under way from when it began to now (with `until` saying
    where the rest of it is meant to go), and only a step not yet begun
    keeps its planned time. `planned_steps` is the plan as written,
    which is what the planner compares; a timeline of a bake already baked
    drew every step at its planned hour and length, so a proof begun at
    14:20 sat before a mix planned for 17:17.
    """
    intervals = list(busy)
    steps: list[DrawnStep] = []
    for log in bake.stage_logs:
        spec = StepSpec(
            key=log.step_key or f"stage-{log.seq}",
            name=log.name,
            duration_min=float(log.planned_min or 0),
            hands_on=log.hands_on,
            must_be_home=log.must_be_home,
        )
        if log.actual_start is not None and log.actual_end is not None:
            start, end = log.actual_start, max(log.actual_end, log.actual_start)
            state = DONE
        elif log.actual_start is not None:
            start, end = log.actual_start, max(now, log.actual_start)
            state = RUNNING
            until = _meant_to_end(log)
        elif log.planned_start is not None:
            start = log.planned_start
            end = log.planned_end or log.planned_start
            state = AHEAD
        else:
            continue
        if state != RUNNING:
            until = None
        steps.append(
            DrawnStep(
                spec=spec,
                start=start,
                end=end,
                # What already happened clashes with nothing worth warning of.
                conflict=(
                    bakeplan.conflict_for(spec, start, end, intervals)
                    if state == AHEAD
                    else None
                ),
                state=state,
                until=until,
            )
        )
    return tuple(steps)


def _meant_to_end(log: BakeStageLog) -> datetime | None:
    """When a step under way is meant to finish: a held end (a cold retard
    keeps the hour the baker chose to bake), else its planned length from
    when it really began, since a step begun late runs late."""
    if log.hold_until is not None:
        return log.hold_until
    if not log.planned_min:
        return None
    return log.actual_start + timedelta(minutes=float(log.planned_min))


def has_plan(bake: Bake) -> bool:
    return any(log.planned_start is not None for log in bake.stage_logs)


def on_the_clock(bake: Bake) -> bool:
    """Whether there is a day to draw: a plan, or a step that really began."""
    return any(
        log.planned_start is not None or log.actual_start is not None
        for log in bake.stage_logs
    )


def lay_out(session: Session, bake: Bake, *, now: datetime) -> bool:
    """Give a bake under way that was never planned its plan, once.

    A bake begun with "Bake this" has its steps and their lengths and no
    hours. From the moment it is under way it is laid on the clock as
    `replan` would lay it: the step in hand from when it really began, the
    steps to come chained after it, and nothing that already happened
    touched. Always from `now`, never from an hour gone by, so a bake met
    half-way through gets no moments in the past and so no alert for one.

    Says whether it wrote anything. A bake with a plan is left alone: its
    hours are the baker's, moved only by "Replan". So is one nobody has
    touched for `STAGE_GRACE_H`: it was left, not baked, and hours counted
    from now would only be reminders to fold a dough that is not there.
    """
    if bake.status is not BakeStatus.IN_PROGRESS or has_plan(bake):
        return False
    touched = [bake.started_at] + [
        at
        for log in bake.stage_logs
        for at in (log.actual_start, log.actual_end)
    ]
    last = max((at for at in touched if at is not None), default=None)
    if last is None or now - last > timedelta(hours=STAGE_GRACE_H):
        return False
    return replan(session, bake, now=now) > 0


@dataclass(frozen=True)
class Clash:
    """A step still to come that lands somewhere the baker is not.

    `moment` is the part of it that actually clashes — the start of a job,
    the end of a rise — because that is the time worth printing. Saying a
    five-hour rise clashes "at 20:28" when what clashes is its 03:03 finish
    would send someone to bed reassured.
    """

    log: BakeStageLog
    block: BusyInterval
    at_end: bool

    @property
    def moment(self) -> datetime | None:
        if self.at_end:
            return self.log.planned_end
        return self.log.planned_start

    @property
    def label(self) -> str:
        return self.block.label


@dataclass(frozen=True)
class NowView:
    """Where a bake has got to, this minute."""

    now: datetime
    #: Ticked started and not yet ended. The truth, where there is one.
    running: BakeStageLog | None
    #: What the plan says should be happening, which may not be the above.
    due_now: BakeStageLog | None
    #: The first step not yet done, whether or not its time has come.
    next_up: BakeStageLog | None
    #: The next one that actually needs Scott in the kitchen.
    next_hands_on: BakeStageLog | None
    #: Steps still to come that land somewhere he is busy.
    clashes: tuple[Clash, ...] = ()
    #: How far past its planned end the bake has drifted, in minutes.
    behind_min: float | None = None
    #: When the last planned step ends.
    ends_at: datetime | None = None
    #: A finished levain rise that has not been asked about yet.
    ask_peak: BakeStageLog | None = None

    @property
    def current(self) -> BakeStageLog | None:
        """The one step to put at the top of the page."""
        return self.running or self.due_now or self.next_up

    @property
    def is_behind(self) -> bool:
        return self.behind_min is not None and self.behind_min >= 1

    @property
    def is_done(self) -> bool:
        return self.next_up is None


def now_view(
    bake: Bake, *, now: datetime, busy: Sequence[BusyInterval] = ()
) -> NowView:
    """Read the stage logs against the clock. Writes nothing."""
    logs = list(bake.stage_logs)
    intervals = list(busy)

    running = next((log for log in logs if log.is_running), None)
    pending = [log for log in logs if not log.is_done]

    due_now = next(
        (
            log
            for log in pending
            if log.planned_start is not None
            and log.planned_end is not None
            and log.planned_start <= now < log.planned_end
        ),
        None,
    )
    next_up = pending[0] if pending else None
    # The steps are in order and the done ones are gone, so the first
    # hands-on one left is the next thing to do — even if its hour has
    # already gone by, which only means it is late.
    next_hands_on = next((log for log in pending if log.hands_on), None)

    clashes: list[Clash] = []
    for log in pending:
        if log.planned_start is None:
            continue
        end = log.planned_end or log.planned_start
        spec = StepSpec(
            key=log.step_key or "",
            name=log.name,
            duration_min=float(log.planned_min or 0),
            hands_on=log.hands_on,
            must_be_home=log.must_be_home,
        )
        found = bakeplan.conflict_for(spec, log.planned_start, end, intervals)
        if found is not None:
            # A hands-on step clashes because the work falls in the block;
            # anything else clashes because its finish does.
            clashes.append(
                Clash(
                    log=log,
                    block=found,
                    at_end=not (log.hands_on and found.overlaps(
                        log.planned_start, end
                    )),
                )
            )

    behind = None
    reference = running or next_up
    if reference is not None:
        # A running step is late once it is past the end it was planned for;
        # an unstarted one is late once its start has gone by.
        moment = (
            reference.planned_end if reference is running else reference.planned_start
        )
        if moment is not None and now > moment:
            behind = (now - moment).total_seconds() / 60

    ends = [log.planned_end for log in logs if log.planned_end is not None]

    return NowView(
        now=now,
        running=running,
        due_now=due_now,
        next_up=next_up,
        next_hands_on=next_hands_on,
        clashes=tuple(clashes),
        behind_min=behind,
        ends_at=max(ends) if ends else None,
        ask_peak=peak_to_ask(bake),
    )


# --- Moving the rest of the day -----------------------------------------


def replan(session: Session, bake: Bake, *, now: datetime) -> int:
    """Chain every step that has not happened yet from this moment.

    Returns how many planned times actually moved. A step already finished
    is never touched: what happened, happened. A step underway keeps the
    start it really had, and the rest of the day picks up either when that
    step was due to end or now, whichever is later — so a rise an hour into
    its five pushes the evening back four hours, while one that has already
    overrun pushes it to now.

    Conflicts are not recomputed here because they are never stored; the
    page asks about them again on the way out.

    A step that holds its end (`hold_until`, an overnight retard) is the
    one exception to "keeps its length": it starts where the chain gets to
    and stretches or shrinks to end at the hour the baker chose, so the
    steps after it stay on that hour however the evening went.
    """
    moved = 0
    at = now
    for log in bake.stage_logs:
        if log.is_done:
            continue
        if log.is_running:
            if log.planned_start != log.actual_start:
                log.planned_start = log.actual_start
                moved += 1
            if log.hold_until is not None:
                log.planned_min = _minutes_to(log.actual_start, log.hold_until)
                at = max(now, log.hold_until)
                continue
            projected = log.actual_start + timedelta(
                minutes=float(log.planned_min or 0)
            )
            at = max(now, projected)
            continue
        if log.planned_start != at:
            log.planned_start = at
            moved += 1
        if log.hold_until is not None:
            log.planned_min = _minutes_to(at, log.hold_until)
            at = max(at, log.hold_until)
            continue
        at += timedelta(minutes=float(log.planned_min or 0))

    session.flush()
    return moved


def _minutes_to(start: datetime, end: datetime) -> int:
    """Whole minutes from one moment to another, rounded up, never below 0.

    Up, so a held step's planned end is never short of the hour it holds:
    the steps after it start on that hour exactly, and a step that ends a
    few seconds late overlaps the next rather than leaving a gap in which
    nothing is on.
    """
    seconds = (end - start).total_seconds()
    return max(0, -int(-seconds // 60))


# --- The one question worth asking ---------------------------------------


def peak_to_ask(bake: Bake) -> BakeStageLog | None:
    """A levain rise that has ended and not been asked about.

    The honest measurement of how fast a jar is comes from someone looking
    at the jar, which is why the bake page asks rather than assuming the
    tap meant the levain was ready. Phase E is what reads the answers back.
    """
    return next(
        (
            log
            for log in bake.stage_logs
            if log.step_key == LEVAIN_STEP
            and log.is_done
            and log.at_peak is None
        ),
        None,
    )


def answer_peak(
    session: Session,
    log: BakeStageLog,
    *,
    at_peak: bool,
    source: str | None = None,
) -> BakeStageLog:
    log.at_peak = at_peak
    log.source = source
    session.flush()
    return log


# --- What the alerts need ------------------------------------------------

#: A step whose moment went by this long ago has been missed, not forgotten:
#: the bake has moved on without the app and nagging about it helps nobody.
STAGE_GRACE_H = 6.0

#: A step you can see through standing there needs no second alert when it
#: ends. Longer than this and you will have left the room, so the end is
#: worth being interrupted for: this is the difference between a ten-minute
#: shaping and a five-hour rise that has to be used the moment it is ready.
LEAVE_THE_ROOM_MIN = 20.0


def stage_due_moments(log: BakeStageLog) -> tuple[datetime, ...]:
    """The moments this step is worth interrupting someone for.

    A hands-on step at its start, because that is when the work begins. A
    must-be-home step at its end, because that is the moment a rise has to
    be used or a loaf taken out — but only if it ran long enough that
    anyone would have wandered off. Baking is both: one alert to put it in,
    another three quarters of an hour later to take it out.
    """
    if log.planned_start is None or log.is_done:
        return ()

    moments: list[datetime] = []
    if log.hands_on:
        moments.append(log.planned_start)
    if log.must_be_home and float(log.planned_min or 0) >= LEAVE_THE_ROOM_MIN:
        end = log.planned_end
        if end is not None and end not in moments:
            moments.append(end)
    return tuple(moments)


def preheat_moment(log: BakeStageLog) -> datetime | None:
    """When to say "turn the oven on", for the step that needs it hot.

    Counted back from the step's *planned* start, which is the whole trick:
    the preheat is not a step, so nothing in the chain moves when the lead
    time changes, and the heads-up follows the bake step wherever it goes.
    Nudge the bake, move a step before it, start the final proof late and
    re-plan — the moment comes out of the new planned start every time,
    because it is never stored.

    Nothing once the step has begun: the loaf is in, and an oven that is
    not hot by then is a thing to know, not to be reminded of.
    """
    if log.actual_start is not None or log.is_done:
        return None
    return log.preheat_at


# --- Part-way through a step ---------------------------------------------
#
# Folds and the lid are the two things that happen in the *middle* of a
# step. Neither is a step: the bulk does not wait for a fold and the bake
# does not wait for the lid. So, like the preheat, they are a few numbers
# on the step they belong to, and the moments are worked out from them and
# never stored. Unlike the preheat they count forward, and from when the
# step really began once that is known: a bulk started twenty minutes late
# is folded twenty minutes late.


def midway_reminders(
    session: Session,
    *,
    key: str | None,
    name: str | None,
    method: BakeMethod,
    minutes: float | None,
    version=None,
) -> dict[str, int | None]:
    """The fold and lid columns for a step being written down.

    From the settings, for the steps they apply to: a bulk ferment gets the
    folds, and the single bake step of a pot bake gets the lid. A recipe
    that already splits its bake into covered and uncovered stages gets
    neither, because the change of stage is the reminder. A rye gets no
    folds either: there is no gluten in it to build, and a reminder to
    fold it is a reminder to knock the gas out.
    """
    from app.services import hints

    places = hints.places_for(key, name)
    found: dict[str, int | None] = {
        "fold_sets": None, "fold_every_min": None, "lid_off_after_min": None,
        "rise_pct": _rise_target(session, places, name, version),
    }
    if "bulk" in places and hints.dough_of(version) != "rye":
        sets = settings_store.fold_sets(session)
        if sets:
            found["fold_sets"] = sets
            found["fold_every_min"] = settings_store.fold_every_min(session)
    if "bake" in places and "bake_open" in places:
        after = settings_store.lid_off_after_min(session, method)
        if after and (not minutes or after < minutes):
            found["lid_off_after_min"] = after
    return found


def _rise_target(session: Session, places: tuple[str, ...], name: str | None, version) -> int | None:
    """How far a sample tube should rise for this step to be done.

    The recipe's own figure for the stage of this name, where it gives one.
    Otherwise the settings', for a bulk ferment and a levain's rise, and
    only in a kitchen that has a tube in its proofing box: with no tube to
    look at there is nothing to wait for. Every other step is the clock's.
    """
    from app.services import tubes

    wanted = (name or "").strip().lower()
    for stage in getattr(version, "stages", None) or ():
        if getattr(stage, "rise_pct", None) and stage.name.strip().lower() == wanted:
            return stage.rise_pct
    if not tubes.any_tubes(session):
        return None
    if "bulk" in places:
        return settings_store.sample_bulk_pct(session) or None
    if "levain_rise" in places:
        return settings_store.sample_levain_pct(session) or None
    return None


def _began(log: BakeStageLog) -> datetime | None:
    return log.actual_start or log.planned_start


def fold_moments(log: BakeStageLog) -> tuple[datetime, ...]:
    """When each set of stretch-and-folds is due.

    Evenly spaced from the start of the bulk. A set is only planned if it
    leaves the dough a full interval of rest before the bulk ends, so a
    two-hour bulk at thirty minutes gets three sets rather than four, and a
    forty-minute one gets none: the folds build the dough early and the
    rest of the bulk is its own.
    """
    if log.is_done or not log.fold_sets or not log.fold_every_min:
        return ()
    began = _began(log)
    if began is None:
        return ()
    every = timedelta(minutes=log.fold_every_min)
    ends = began + timedelta(minutes=log.planned_min) if log.planned_min else None
    moments: list[datetime] = []
    for n in range(1, log.fold_sets + 1):
        at = began + every * n
        if ends is not None and at + every > ends:
            break
        moments.append(at)
    return tuple(moments)


def lid_off_moment(log: BakeStageLog) -> datetime | None:
    """When the lid comes off, for a bake step in a lidded pot."""
    if log.is_done or not log.lid_off_after_min:
        return None
    began = _began(log)
    if began is None:
        return None
    if log.planned_min and log.lid_off_after_min >= log.planned_min:
        return None
    return began + timedelta(minutes=log.lid_off_after_min)


def preheat_log(bake: Bake) -> BakeStageLog | None:
    """The step of this bake that wants the oven preheated, if any."""
    return next(
        (log for log in bake.stage_logs if log.preheat_lead_min is not None),
        None,
    )


def preheat_span(bake: Bake) -> tuple[datetime, datetime] | None:
    """The preheat as a stretch of time, for drawing it on the timeline.

    From "turn it on" to "the loaf goes in", which is deliberately the
    planned span rather than what is left of it: the band shows the preheat
    overlapping the end of the proof, and that overlap is the point of
    drawing it at all.
    """
    log = preheat_log(bake)
    if log is None or log.preheat_at is None:
        return None
    # Once the loaf has gone in, the preheat led up to when it really did,
    # so the band stays against the bake bar the timeline draws there.
    if log.actual_start is not None:
        lead = timedelta(minutes=log.preheat_lead_min)
        return log.actual_start - lead, log.actual_start
    return log.preheat_at, log.planned_start


def live_bakes(session: Session) -> list[Bake]:
    """Bakes whose steps could still come due."""
    return list(
        session.scalars(
            select(Bake)
            .where(
                Bake.archived.is_(False),
                Bake.status.in_((BakeStatus.PLANNED, BakeStatus.IN_PROGRESS)),
            )
            .options(selectinload(Bake.stage_logs))
        )
    )


def busy_for(
    session: Session, bake: Bake, *, now: datetime, tz: tzinfo
) -> list[BusyInterval]:
    """The busy blocks covering this bake's planned span, plus some air."""
    starts = [log.planned_start for log in bake.stage_logs if log.planned_start]
    ends = [log.planned_end for log in bake.stage_logs if log.planned_end]
    first = min(starts + [now]) if starts else now
    last = max(ends + [now]) if ends else now + timedelta(days=1)
    return busy_service.busy_intervals(
        session, first - timedelta(hours=2), last + timedelta(hours=2), tz
    )
