"""The bake-day planner: "if I start now, when does everything happen?"

A bake day is a chain of steps whose clock times Scott cannot see in advance,
which is the second half of the timing problem this notebook has. Given a
recipe, a jar and a starting time, this says when each step falls, which ones
need him in the kitchen, and which of those land in the hours he is asleep.

Two directions, one answer. **Forward** from a start time, and **backward**
from "I want bread by six" — and the backward one is simply the forward one
started earlier, which is why the steps are worked out as a chain of
durations first and only then laid on a clock. One layout function, so the
two directions cannot drift apart; the test that proves it asserts the same
plan comes out of both.

Nothing here is stored. A plan is recomputed from its inputs every time,
which is what lets the start-time slider scrub it live, and Phase D is what
turns one into a bake with its times written down.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models.enums import BakeMethod, IngredientRole
from app.models.jar import Jar
from app.models.recipe import EquipmentProgram, RecipeVersion
from app.services import busy as busy_service
from app.services import hints
from app.services import plan as plan_service
from app.services import scaling, settings_store, timing
from app.services.busy import BusyInterval
from app.services.timing import Band

# --- Defaults, all overridable on the form ------------------------------

#: A levain is built tighter than a maintenance feed: it wants to be ready
#: in an afternoon, not overnight.
DEFAULT_LEVAIN_RATIO = 2.0
#: Building the levain and feeding the main jar, together.
LEVAIN_BUILD_MIN = 10.0
#: Getting everything into the machine.
LOAD_MIN = 5.0
#: Kneading by hand, or a machine with no program typed in.
DEFAULT_KNEAD_MIN = 25.0
SHAPE_MIN = 10.0
#: Commercial yeast is quick; a starter-only pan loaf is not.
FINAL_RISE_YEAST_MIN = 150.0
FINAL_RISE_STARTER_MIN = 300.0
DEFAULT_BAKE_MIN = 45.0
#: Rye in particular must be cold before it is cut, or it gums up.
DEFAULT_COOL_MIN = 120.0
#: Bagging it is two minutes, but it is two minutes that has to be remembered.
BAG_MIN = 2.0

#: How far "find a time that works" looks, and how finely.
SEARCH_HOURS = 48
SEARCH_STEP_MIN = 15

#: The keys a baking step can carry. A recipe that splits its bake into
#: lid-on and lid-off stages has two of them, and the oven has to be hot for
#: whichever comes first.
BAKE_KEYS = ("bake", "bake_covered", "bake_open")

#: Stages that are waited through rather than worked: nothing to do until
#: they end.
PASSIVE_KEYS = ("levain_rise", "final_rise", "cool")

#: Stage names that mean the recipe ferments something of its own before
#: the dough, whatever it calls it. A recipe with one of these is not given
#: a generated levain on top.
PREFERMENT_WORDS = ("levain", "sponge", "starter", "poolish", "biga")


# --- What goes in -------------------------------------------------------


@dataclass(frozen=True)
class PlanInputs:
    """Everything the planner needs. Defaults come from `default_inputs`."""

    total_flour_g: float | None = None
    #: Forward from here. Ignored when `ready_by` is set.
    start_at: datetime | None = None
    #: Backward from here: the moment the bread is cool and bagged.
    ready_by: datetime | None = None

    levain_ratio: float = DEFAULT_LEVAIN_RATIO
    levain_temp_c: float = 26.7
    levain_g: float | None = None
    #: "My levain is already built": when it was. The plan then starts from
    #: that moment with the levain already rising — nothing to wait for and
    #: nothing to build. None means it is still to be made.
    levain_built_at: datetime | None = None

    #: How the loaf is actually cooked. It changes nothing about the chain
    #: of steps — a cast-iron pot bakes for as long as a tray does — but it
    #: decides whether there is an oven to preheat, and how long it wants.
    method: BakeMethod = BakeMethod.OVEN

    program_id: int | None = None
    loaf_lb: float | None = None
    #: Scott's method: the machine kneads and he takes it from there.
    knead_only: bool = True
    #: Used when there is no program, or no program was chosen.
    knead_min: float | None = None

    final_rise_min: float | None = None
    bake_temp_c: float | None = None
    bake_min: float | None = None
    cool_min: float = DEFAULT_COOL_MIN

    @property
    def is_backward(self) -> bool:
        return self.ready_by is not None


# --- What comes out -----------------------------------------------------


@dataclass(frozen=True)
class StepSpec:
    """One step as a duration, before it is put on a clock."""

    key: str
    name: str
    duration_min: float
    hands_on: bool = False
    must_be_home: bool = False
    note: str | None = None
    #: True when a recipe stage supplied the duration instead of a default.
    from_recipe: bool = False
    #: For a step the timing model predicted: what it said before this jar's
    #: own measured correction was applied. Kept so that a levain which
    #: peaked can be read as a fresh measurement of the jar rather than of
    #: the correction already in force. None when nothing predicted it.
    model_min: float | None = None
    #: What the recipe's stage says about temperature, where it says.
    temp_c: float | None = None
    #: The recipe stage's own notes: what the step asks for. Written onto
    #: the bake's step when the plan is, which `note` never is.
    stage_note: str | None = None


@dataclass(frozen=True)
class Step:
    """One step, on the clock."""

    spec: StepSpec
    start: datetime
    end: datetime
    #: The busy block this step clashes with, if it clashes with one.
    conflict: BusyInterval | None = None

    @property
    def key(self) -> str:
        return self.spec.key

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def duration_min(self) -> float:
        return self.spec.duration_min

    @property
    def hands_on(self) -> bool:
        return self.spec.hands_on

    @property
    def must_be_home(self) -> bool:
        return self.spec.must_be_home

    @property
    def clashes(self) -> bool:
        return self.conflict is not None

    @property
    def duration_label(self) -> str:
        return timing.hours_label(self.duration_min / 60)


@dataclass(frozen=True)
class BakePlan:
    steps: tuple[Step, ...]
    start: datetime
    end: datetime
    #: Things worth saying that are not conflicts: an unready jar, say.
    warnings: tuple[str, ...] = ()
    levain_g: float | None = None
    levain_peak_h: float | None = None

    @property
    def total_min(self) -> float:
        return (self.end - self.start).total_seconds() / 60

    @property
    def total_label(self) -> str:
        return timing.hours_label(self.total_min / 60)

    @property
    def conflicts(self) -> tuple[Step, ...]:
        return tuple(step for step in self.steps if step.clashes)

    @property
    def works(self) -> bool:
        return not self.conflicts

    @property
    def hands_on_min(self) -> float:
        return sum(step.duration_min for step in self.steps if step.hands_on)

    def step(self, key: str) -> Step | None:
        return next((one for one in self.steps if one.key == key), None)

    @property
    def first_bake(self) -> Step | None:
        """The step the oven has to be hot for."""
        return next((one for one in self.steps if one.key in BAKE_KEYS), None)

    def at(self, moment: datetime) -> Step | None:
        """The step underway at a given instant, for Phase D's Now panel."""
        for one in self.steps:
            if one.start <= moment < one.end:
                return one
        return None


# --- Reading the recipe -------------------------------------------------


def stage_key(name: str | None) -> str | None:
    """Which step of a bake a recipe's stage is, read from its name.

    The same reading the hints make of it (`hints.places_for`), so a stage
    gets the key whose tips, folds and preheat it should have. None for a
    stage that is the baker's own and stands for nothing we know.
    """
    places = hints.places_for(None, name)
    if places == ("load", "bake"):
        return "bake_covered"
    if places == ("bake_open",):
        return "bake_open"
    if "bake" in places:
        return "bake"
    # A place only a name leads to is not a step the plan knows: no key.
    if places and places[0] not in hints.NAME_ONLY_PLACES:
        return places[0]
    lowered = (name or "").strip().lower()
    if lowered.startswith("mix"):
        return "mix"
    if "knead" in lowered:
        return "knead"
    return None


def has_stages(version: RecipeVersion | None) -> bool:
    return version is not None and bool(version.stages)


def _has_levain_line(version: RecipeVersion) -> bool:
    return any(one.role is IngredientRole.LEVAIN for one in version.ingredients)


def _levain_stage(version: RecipeVersion | None):
    """The recipe's own "levain rises" stage, if it has one."""
    if version is None:
        return None
    return next(
        (one for one in version.stages if stage_key(one.name) == "levain_rise"),
        None,
    )


def _has_commercial_yeast(version: RecipeVersion | None) -> bool:
    if version is None:
        return False
    return any("yeast" in one.name.lower() for one in version.ingredients)


def _levain_grams(
    version: RecipeVersion | None, total_flour_g: float | None
) -> float | None:
    """How much levain the recipe calls for, at this batch size."""
    if version is None or not total_flour_g:
        return None
    scaled = scaling.scale_to_flour(version.ingredients, total_flour_g)
    grams = sum(
        one.grams
        for one in scaled.ingredients
        if one.role is IngredientRole.LEVAIN
    )
    return grams or None


def _knead_minutes(
    program: EquipmentProgram | None, loaf_lb: float | None, inputs: PlanInputs
) -> tuple[float, str | None]:
    """Kneading time, and a note saying where it came from.

    The manual's own figures when there is a program: knead, rest, knead —
    the machine's clock differs for a 2 lb loaf and a 3 lb one, which is why
    the cycles are stored per size rather than as one total.
    """
    if program is not None:
        cycle = program.cycle_for(loaf_lb) or (
            program.cycles[0] if program.cycles else None
        )
        if cycle is not None:
            parts = [cycle.knead1_min, cycle.rest_min, cycle.knead2_min]
            total = sum(float(one) for one in parts if one)
            if total:
                return total, f"{program.name} — knead, rest, knead"
    if inputs.knead_min:
        return float(inputs.knead_min), None
    return DEFAULT_KNEAD_MIN, "no program chosen, so a rough estimate"


def _program_total_minutes(
    program: EquipmentProgram | None, loaf_lb: float | None
) -> float | None:
    if program is None:
        return None
    cycle = program.cycle_for(loaf_lb) or (
        program.cycles[0] if program.cycles else None
    )
    if cycle is None:
        return None
    return float(cycle.total_min) if cycle.total_min else None


# --- The chain of steps -------------------------------------------------


def _build_spec() -> StepSpec:
    return StepSpec(
        key="levain",
        name="Build the levain, and feed the jar",
        duration_min=LEVAIN_BUILD_MIN,
        hands_on=True,
        must_be_home=True,
        note="while the jar is at its best",
    )


def _levain_rise_spec(
    inputs: PlanInputs, factor: float, stage=None
) -> StepSpec:
    """The levain's rise, timed by the model from the planner's own fields.

    Always the model, even when the recipe gives a figure: the recipe's
    eleven hours were one ratio at one temperature, and the ratio and
    temperature on the form are the ones this levain is actually getting.
    The note says so, and says what the recipe had, so nobody has to guess
    which of the two the clock times came from.
    """
    model_peak_h = timing.predict_peak_h(
        inputs.levain_ratio, inputs.levain_temp_c
    )
    note = (
        f"{timing.ratio_label(inputs.levain_ratio)} at "
        f"{inputs.levain_temp_c:.0f} °C, by the timing model"
    )
    if stage is not None and stage.duration_min:
        note += (
            " — the recipe's own figure is "
            f"{timing.hours_label(stage.duration_min / 60)}"
        )
    return StepSpec(
        key="levain_rise",
        name=stage.name if stage is not None else "Levain rises to its peak",
        duration_min=model_peak_h * float(factor) * 60,
        # Passive, but it has to be used at the end or it goes over.
        must_be_home=True,
        note=note,
        model_min=model_peak_h * 60,
        temp_c=stage.temp_c if stage is not None else None,
        stage_note=stage.notes if stage is not None else None,
    )


def step_specs(
    inputs: PlanInputs,
    *,
    version: RecipeVersion | None = None,
    program: EquipmentProgram | None = None,
    factor: float = 1.0,
) -> tuple[StepSpec, ...]:
    """The bake as a chain of durations, before any clock is involved.

    **The recipe's own stages are the plan.** A version that has stages is
    laid out as exactly those, in its order and under its names; the
    generated chain (mix, knead, pan, rise, bake) is only for a version that
    has none. Nothing is inferred about a machine or a tin from a field left
    blank.

    Deliberately start-time-independent: this is what makes back-scheduling
    the same arithmetic as forward scheduling rather than a second
    implementation of it. The one start-dependent step — waiting for the jar
    to come good — is added by `lay_out`.

    `factor` is the chosen jar's measured correction: a levain built from a
    jar that peaks a fifth late takes a fifth longer, and a bake day planned
    without that is planned around the wrong afternoon.
    """
    if has_stages(version):
        specs = _stage_specs(inputs, version, factor)
    else:
        specs = _generic_specs(inputs, version, program, factor)
    if inputs.levain_built_at is not None:
        # Already built: there is nothing left to build.
        specs = tuple(one for one in specs if one.key != "levain")
    return specs


def _stage_specs(
    inputs: PlanInputs, version: RecipeVersion, factor: float
) -> tuple[StepSpec, ...]:
    """A recipe's stages as the chain, one step each."""
    stages = list(version.stages)
    keys = [stage_key(one.name) for one in stages]
    bakes = sum(1 for key in keys if key in BAKE_KEYS)

    specs: list[StepSpec] = []
    has_preferment = any(
        word in one.name.lower() for one in stages for word in PREFERMENT_WORDS
    )
    if not has_preferment and _has_levain_line(version):
        # The recipe uses a levain and says nothing about making it.
        specs.append(_build_spec())
        specs.append(_levain_rise_spec(inputs, factor))

    for index, (stage, key) in enumerate(zip(stages, keys)):
        if key == "levain_rise":
            if "levain" not in keys[:index] and "levain_rise" not in keys[:index]:
                # It rises from somewhere: the build the recipe left out.
                specs.append(_build_spec())
            specs.append(_levain_rise_spec(inputs, factor, stage))
            continue

        minutes = float(stage.duration_min or 0)
        temp_c = stage.temp_c
        from_recipe = True
        if key == "final_rise" and inputs.final_rise_min is not None:
            minutes, from_recipe = float(inputs.final_rise_min), False
        # The form's one bake time and one oven temperature can stand in
        # for a recipe's single bake stage. Lid on and lid off are two
        # stages with two of each, and one box cannot speak for both.
        if key in BAKE_KEYS and bakes == 1:
            if inputs.bake_min is not None:
                minutes, from_recipe = float(inputs.bake_min), False
            if inputs.bake_temp_c is not None:
                temp_c = inputs.bake_temp_c
        specs.append(
            StepSpec(
                key=key or f"stage-{index}",
                name=stage.name,
                duration_min=minutes,
                hands_on=key not in PASSIVE_KEYS,
                must_be_home=key in ("levain", "final_rise"),
                note=stage.notes,
                from_recipe=from_recipe,
                temp_c=temp_c,
                stage_note=stage.notes,
            )
        )

    # A job that hands over to a wait, or ends the day, has to be seen out:
    # the loaf comes out of the oven when the last bake stage ends. One that
    # hands over to the next job needs no second reminder, because the next
    # job's own start is that moment.
    for index, spec in enumerate(specs):
        following = specs[index + 1] if index + 1 < len(specs) else None
        if spec.hands_on and (following is None or not following.hands_on):
            specs[index] = replace(spec, must_be_home=True)
    return tuple(specs)


def _generic_specs(
    inputs: PlanInputs,
    version: RecipeVersion | None,
    program: EquipmentProgram | None,
    factor: float,
) -> tuple[StepSpec, ...]:
    """The usual pan loaf, for a recipe that does not say how it is made."""
    specs: list[StepSpec] = [
        _build_spec(),
        _levain_rise_spec(inputs, factor),
    ]

    knead_min, knead_note = _knead_minutes(program, inputs.loaf_lb, inputs)
    specs.append(
        StepSpec(
            key="load",
            # No program means no machine to load: say only what is known.
            name=(
                "Mix, and load the machine"
                if program is not None
                else "Mix the dough"
            ),
            duration_min=LOAD_MIN,
            hands_on=True,
            must_be_home=True,
        )
    )

    if inputs.knead_only or program is None:
        specs.append(
            StepSpec(
                key="knead",
                name="Kneading",
                duration_min=knead_min,
                note=knead_note,
            )
        )

        final_rise_min = inputs.final_rise_min
        if final_rise_min is None:
            final_rise_min = (
                FINAL_RISE_YEAST_MIN
                if _has_commercial_yeast(version)
                else FINAL_RISE_STARTER_MIN
            )

        specs.append(
            StepSpec(
                key="shape",
                name="Shape into the greased pan",
                duration_min=SHAPE_MIN,
                hands_on=True,
                must_be_home=True,
            )
        )
        specs.append(
            StepSpec(
                key="final_rise",
                name="Final rise in the pan",
                duration_min=float(final_rise_min),
                must_be_home=True,
                note="until about one and a half times its size",
            )
        )

        bake_min = inputs.bake_min
        specs.append(
            StepSpec(
                key="bake",
                name="Bake",
                duration_min=float(
                    bake_min if bake_min is not None else DEFAULT_BAKE_MIN
                ),
                hands_on=True,
                must_be_home=True,
                note=(
                    f"{inputs.bake_temp_c:.0f} °C"
                    if inputs.bake_temp_c is not None
                    else None
                ),
                temp_c=inputs.bake_temp_c,
            )
        )
    else:
        # The machine runs the whole program: knead, rise, knock back, rise,
        # bake. Nothing to do but come back for it.
        whole = _program_total_minutes(program, inputs.loaf_lb)
        specs.append(
            StepSpec(
                key="program",
                name=f"{program.name} runs",
                duration_min=whole if whole else knead_min,
                must_be_home=True,
                note="the machine does the rest",
            )
        )

    specs.append(
        StepSpec(
            key="cool",
            name="Cool on a rack",
            duration_min=float(inputs.cool_min),
            note="rye gums up if it is cut warm",
        )
    )
    specs.append(
        StepSpec(
            key="bag",
            name="Bag it",
            duration_min=BAG_MIN,
            hands_on=True,
        )
    )
    return tuple(specs)


def chain_minutes(specs: Sequence[StepSpec]) -> float:
    return sum(one.duration_min for one in specs)


# --- Putting it on a clock ----------------------------------------------


def _jar_wait(
    jar_plan: plan_service.JarPlan | None, start: datetime
) -> tuple[float, str | None]:
    """How long to wait for the jar to be worth building a levain from.

    Zero when it is already in its peak or still-good band. A jar past its
    best cannot be waited into usefulness — it needs feeding — so that comes
    back as a warning rather than a wait nobody should sit through.
    """
    if jar_plan is None or jar_plan.last_cycle is None:
        return 0.0, None

    cycle = jar_plan.last_cycle
    ready = cycle.readiness_at(start)
    if ready.band.is_usable:
        return 0.0, None
    if ready.band is Band.RISING:
        # Wait until the peak window opens.
        opens = cycle.fed_at + timedelta(
            hours=cycle.peak_h * timing.PEAK_FROM
        )
        minutes = max((opens - start).total_seconds() / 60, 0.0)
        return minutes, None
    return 0.0, (
        f"{jar_plan.jar.name} is {ready.band.label.lower()} at that time — "
        "feed it and build the levain from the next peak instead."
    )


def conflict_for(
    spec: StepSpec,
    start: datetime,
    end: datetime,
    intervals: Sequence[BusyInterval],
) -> BusyInterval | None:
    """Whether a step at this time lands somewhere the baker is not.

    The rule, from the plan: a **hands-on** step clashes if any of it falls
    in a busy block — it is work, and work needs doing. A **must-be-home**
    step clashes only if its *end* does, because a rise minds nobody being
    there until the moment it is ready.

    One function, because a planned bake and a bake already underway must
    agree about what clashes: the running sheet re-checks a step that has
    been moved by exactly this rule.
    """
    if spec.hands_on:
        clashes = busy_service.overlapping(intervals, start, end)
        if clashes:
            return clashes[0]
    if spec.must_be_home:
        return busy_service.covering(intervals, end)
    return None


def lay_out(
    specs: Sequence[StepSpec],
    start: datetime,
    *,
    busy: Sequence[BusyInterval] = (),
    jar_plan: plan_service.JarPlan | None = None,
) -> BakePlan:
    """Walk the chain forward from `start`, flagging what clashes."""
    intervals = list(busy)
    # The jar only matters to a plan that is about to build a levain from
    # it. One already built, or a recipe with none, waits for nothing.
    if not any(one.key == "levain" for one in specs):
        jar_plan = None
    wait_min, warning = _jar_wait(jar_plan, start)

    chain: list[StepSpec] = []
    if wait_min > 0:
        chain.append(
            StepSpec(
                key="wait",
                name="Wait for the jar to come good",
                duration_min=wait_min,
                note="it is still rising at that time",
            )
        )
    chain.extend(specs)

    steps: list[Step] = []
    at = start
    for spec in chain:
        ends = at + timedelta(minutes=spec.duration_min)
        steps.append(
            Step(
                spec=spec,
                start=at,
                end=ends,
                conflict=conflict_for(spec, at, ends, intervals),
            )
        )
        at = ends

    return BakePlan(
        steps=tuple(steps),
        start=start,
        end=at,
        warnings=(warning,) if warning else (),
    )


def forward(
    specs: Sequence[StepSpec],
    start: datetime,
    *,
    busy: Sequence[BusyInterval] = (),
    jar_plan: plan_service.JarPlan | None = None,
) -> BakePlan:
    return lay_out(specs, start, busy=busy, jar_plan=jar_plan)


def backward(
    specs: Sequence[StepSpec],
    ready_by: datetime,
    *,
    busy: Sequence[BusyInterval] = (),
    jar_plan: plan_service.JarPlan | None = None,
) -> BakePlan:
    """The same plan, worked out from when the bread should be ready.

    The start time is the deadline less the chain, so this *is* the forward
    layout from an earlier moment rather than a second implementation of the
    arithmetic. With a jar that is ready, the two directions produce an
    identical plan — which is what the equivalence test asserts.

    The jar's waiting time is deliberately not folded in here: waiting would
    push the bread past the hour that was asked for, and a plan that quietly
    misses its deadline is worse than one that says it cannot be met.
    """
    start = ready_by - timedelta(minutes=chain_minutes(specs))
    made = lay_out(specs, start, busy=busy, jar_plan=None)

    if not any(one.key == "levain" for one in specs):
        jar_plan = None
    wait_min, warning = _jar_wait(jar_plan, start)
    notes: list[str] = []
    if warning:
        notes.append(warning)
    elif wait_min > 0:
        notes.append(
            "The jar will still be rising then, so the levain would be built "
            f"about {timing.hours_label(wait_min / 60)} early. Bread this soon "
            "means a levain that has not peaked."
        )
    return replace(made, warnings=tuple(notes))


# --- Finding a time that works ------------------------------------------


@dataclass(frozen=True)
class Candidate:
    start: datetime
    plan: BakePlan


def find_workable(
    specs: Sequence[StepSpec],
    *,
    from_moment: datetime,
    busy: Sequence[BusyInterval] = (),
    jar_plan: plan_service.JarPlan | None = None,
    hours: int = SEARCH_HOURS,
    step_min: int = SEARCH_STEP_MIN,
) -> Candidate | None:
    """The earliest start in the next `hours` with nothing clashing.

    Brute force on a quarter-hour grid — 192 layouts for two days, each a
    walk down a list of ten steps, which is nothing next to the page it is
    rendered into and far easier to be sure of than a cleverer search.
    """
    at = _ceil_to_step(from_moment, step_min)
    limit = from_moment + timedelta(hours=hours)
    while at <= limit:
        made = lay_out(specs, at, busy=busy, jar_plan=jar_plan)
        if made.works:
            return Candidate(start=at, plan=made)
        at += timedelta(minutes=step_min)
    return None


def _ceil_to_step(moment: datetime, step_min: int) -> datetime:
    """Round up to the next quarter hour, so suggestions are sayable times."""
    discard = timedelta(
        minutes=moment.minute % step_min,
        seconds=moment.second,
        microseconds=moment.microsecond,
    )
    if discard:
        return moment - discard + timedelta(minutes=step_min)
    return moment


# --- Putting it together from the database ------------------------------


def default_inputs(
    session: Session,
    version: RecipeVersion | None,
    *,
    now: datetime,
    jar: Jar | None = None,
) -> PlanInputs:
    """A plan already filled in sensibly, so the page opens on an answer."""
    total_flour = version.batch_flour_g if version else None
    program_id = version.default_program_id if version else None
    keys = [stage_key(one.name) for one in version.stages] if version else []
    # Where the recipe says how warm its levain is kept, that is the
    # temperature to open on; the setting is for a recipe that does not.
    levain = _levain_stage(version)
    levain_temp_c = (
        levain.temp_c
        if levain is not None and levain.temp_c is not None
        else settings_store.default_ferment_temp_c(session)
    )
    if program_id:
        method = BakeMethod.BREAD_MAKER
    elif "bake_covered" in keys:
        # Lid on, then lid off: the recipe's own stages say it is a pot.
        method = BakeMethod.DUTCH_OVEN
    else:
        method = BakeMethod.OVEN
    return PlanInputs(
        total_flour_g=total_flour,
        start_at=now,
        # A recipe that names a machine program is a bread-maker recipe,
        # which is the inference the planner has always made. Said out loud
        # now, because the method is a field you can change.
        method=method,
        levain_ratio=DEFAULT_LEVAIN_RATIO,
        levain_temp_c=levain_temp_c,
        levain_g=_levain_grams(version, total_flour),
        program_id=program_id,
        loaf_lb=_loaf_lb(version.default_loaf_size if version else None),
        knead_only=True,
        # Blank, not a guess: the bake stages of a recipe give the real
        # times, and a number put in this box would be read as the baker's.
        bake_min=None,
        cool_min=DEFAULT_COOL_MIN,
    )


def _loaf_lb(label: str | None) -> float | None:
    """"2 lb" as 2.0. The size is stored as the label the machine shows."""
    if not label:
        return None
    digits = "".join(
        char for char in label if char.isdigit() or char == "."
    )
    try:
        return float(digits) if digits else None
    except ValueError:
        return None


def build(
    session: Session,
    *,
    version: RecipeVersion | None,
    jar: Jar | None,
    inputs: PlanInputs,
    now: datetime,
    tz,
    program: EquipmentProgram | None = None,
) -> tuple[BakePlan, tuple[StepSpec, ...], Candidate | None]:
    """A laid-out plan, its step chain, and the earliest time that works.

    Returns the chain as well so the caller can search again — rebuilding it
    would mean reading the recipe twice and risking two different answers.
    """
    jar_plan = None
    if jar is not None:
        jar_plan = plan_service.jar_plan(
            session, jar, now=now, until=now + timedelta(days=3)
        )

    # The jar's own measured speed decides how long its levain takes, so the
    # plan is read after the jar, not before it.
    specs = step_specs(
        inputs,
        version=version,
        program=program,
        factor=jar_plan.factor if jar_plan else 1.0,
    )

    # "Already built" only means something when the levain's rise is where
    # the plan begins. Then the plan starts when the levain did.
    built_at = inputs.levain_built_at
    from_levain = (
        built_at is not None and bool(specs) and specs[0].key == "levain_rise"
    )

    # Wide enough to cover a plan started two days out and running a day.
    window_start = min(now, built_at) if from_levain else now
    window_start -= timedelta(hours=1)
    window_end = now + timedelta(hours=SEARCH_HOURS + 48)
    intervals = busy_service.busy_intervals(session, window_start, window_end, tz)

    if from_levain:
        made = forward(specs, built_at, busy=intervals, jar_plan=None)
        peaks = made.steps[0].end
        if peaks < now:
            made = replace(
                made,
                warnings=(
                    "By the model this levain peaked at "
                    f"{peaks.astimezone(tz):%H:%M}, so the steps after it "
                    "are already behind. Start the bake and use "
                    "\"Re-plan from now\" on its page to move them.",
                ),
            )
    elif inputs.is_backward:
        made = backward(
            specs, inputs.ready_by, busy=intervals, jar_plan=jar_plan
        )
    else:
        made = forward(
            specs, inputs.start_at or now, busy=intervals, jar_plan=jar_plan
        )
        if built_at is not None:
            made = replace(
                made,
                warnings=made.warnings
                + (
                    "This plan does not begin with a levain rising, so "
                    "\"already built\" changed nothing.",
                ),
            )

    rise = next((one for one in specs if one.key == "levain_rise"), None)
    made = replace(
        made,
        levain_g=inputs.levain_g,
        levain_peak_h=(rise.duration_min / 60) if rise else None,
    )

    workable = None
    # A levain already rising cannot be started at a better time.
    if not made.works and not from_levain:
        workable = find_workable(
            specs, from_moment=now, busy=intervals, jar_plan=jar_plan
        )
    return made, specs, workable
