"""Cheese and kefir: what to weigh, when each step falls, how it is doing.

Built as `services/kvas.py` is, on the same parts (`services/ferment.py`,
`followalong`, `bakeplan`). Two things are its own:

* **Salt follows the curd.** It is a share of what the drained curd really
  weighs, so there is no amount of it until the curd has been weighed.
* **The state** (`state_of`) is the clock and the temperature first, then
  whatever was read: the acidity over the look, the look over the taste, and
  the newest look over older ones.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.data import cheese as words
from app.models.alert import Alert
from app.models.cheese import Cheese, CheeseCheck, CheeseIngredientUse, CheeseStep
from app.models.enums import AlertKind, BakeStatus
from app.services import ferment, followalong
from app.services.bakeplan import BakePlan, StepSpec
from app.services.ferment import Dot, Progress, Zone, bar, clocked, current, dots, place

SET, WARM, DRAIN, SALT = "cheese_set", "cheese_warm", "cheese_drain", "cheese_salt"
PRESS, FERMENT = "cheese_press", "kefir_ferment"
CHILLS = ("cheese_chill", "kefir_chill")
#: The steps that sour: what the temperature and the readings speak of.
SOURING = (SET, FERMENT)
MIN_L, MAX_L = 0.1, 200.0


# --- What goes in -------------------------------------------------------------


@dataclass(frozen=True)
class Mix:
    """What a batch is made to. A `Cheese` answers to the same names."""

    kind: str = words.CHEESE
    culture: str = "kefir"
    litres: float = 4.0
    culture_per_l: float = 100.0
    vessel_l: float | None = None
    temp_c: float = words.REF_TEMP_C
    in_box: bool = False
    set_h: float | None = None
    drain_h: float | None = None
    press_h: float | None = None
    warm_c: float | None = None
    pressed: bool = False
    salt_pct: float = 0.0
    flavour: str | None = None
    curd_g: float | None = None


def cultures_for(kind: str) -> dict[str, words.Culture]:
    return {key: one for key, one in words.CULTURES.items() if kind in one.per_l}


@dataclass(frozen=True)
class Line:
    name: str
    #: None while it waits for the curd to be weighed.
    grams: float | None
    #: Set on the milk, which is measured and not weighed.
    litres: float | None = None
    per_l: float | None = None
    note: str = ""
    role: str = "other"


def salt_g(mix: Mix | Cheese) -> float | None:
    """Salt for the curd there is; None until it is weighed, or for none."""
    if not mix.salt_pct or not mix.curd_g:
        return None
    return mix.curd_g * mix.salt_pct / 100


def lines(mix: Mix | Cheese) -> tuple[Line, ...]:
    """Everything that goes in, in order."""
    made = [
        Line("Milk", mix.litres * words.MILK_KG_L * 1000, litres=mix.litres),
        Line(words.CULTURES[mix.culture].name, mix.culture_per_l * mix.litres, per_l=mix.culture_per_l),
    ]
    if mix.salt_pct:
        made.append(Line("Salt", salt_g(mix), note=f"{mix.salt_pct:g}% of the drained curd", role="salt"))
    return tuple(made)


def vessels(mix: Mix | Cheese) -> int | None:
    """How many vessels of the size given it fills."""
    if not mix.vessel_l:
        return None
    full = mix.litres + mix.culture_per_l * mix.litres / 1000 / words.MILK_KG_L
    return max(1, math.ceil(full / mix.vessel_l - 1e-6))


@dataclass(frozen=True)
class Yield:
    curd_g: float
    percent: float
    per_l_g: float


def yield_of(cheese: Cheese) -> Yield | None:
    """The drained curd against the milk it came from."""
    if not cheese.curd_g:
        return None
    milk_g = cheese.litres * words.MILK_KG_L * 1000
    return Yield(cheese.curd_g, cheese.curd_g / milk_g * 100, cheese.curd_g / cheese.litres)


# --- Hours ------------------------------------------------------------------


def _rate(temp_c: float) -> float:
    return ferment.rate(temp_c, words.REF_TEMP_C)


def _needs_h(mix: Mix | Cheese) -> float:
    """Hours it needs at `REF_TEMP_C`. The baker's own are hours at the
    temperature it was planned for."""
    if mix.set_h:
        return mix.set_h * _rate(mix.temp_c)
    return words.KINDS[mix.kind].hours


def usual_set_h(kind: str, temp_c: float) -> float:
    return words.KINDS[kind].hours / _rate(temp_c)


def usual_salt(pressed: bool) -> float:
    return words.SALT_PRESSED if pressed else words.SALT_LOOSE


def specs(mix: Mix) -> tuple[StepSpec, ...]:
    """The batch as `bakeplan` steps: only those that were chosen."""
    def step(key, minutes, *, hands_on=False, home=False, temp=None, note=None):
        said = words.STEPS[key]
        return StepSpec(
            key=key, name=said.name, duration_min=max(1, round(minutes)), hands_on=hands_on,
            must_be_home=home, temp_c=temp, stage_note=note or said.notes or None,
        )

    souring = _needs_h(mix) / _rate(mix.temp_c) * 60
    grains = mix.culture == "grains"
    if mix.kind == words.KEFIR:
        return (
            step("kefir_mix", 10, hands_on=True),
            step(FERMENT, souring, temp=mix.temp_c),
            step("kefir_strain", 15, hands_on=True, note=None if grains else "Stir it smooth."),
            step("kefir_chill", words.CHILL_MIN),
        )
    seasoned = bool(mix.salt_pct or mix.flavour)
    made = [step("cheese_mix", 20, hands_on=True), step(SET, souring, temp=mix.temp_c)]
    if mix.warm_c:
        made.append(step(WARM, words.WARM_MIN, hands_on=True, temp=mix.warm_c))
    made += [
        step("cheese_ladle", 15, hands_on=True,
             note="Lift the grains out first. Save the whey." if grains else None),
        # What follows a hands-on step calls for itself.
        step(DRAIN, (mix.drain_h or words.DRAIN_H) * 60, home=not seasoned,
             note=None if seasoned else "Hung over a bowl. Weigh the curd when it is done."),
    ]
    if seasoned:
        made.append(step(SALT, 20, hands_on=True, note=None if mix.salt_pct else f"Work in the {mix.flavour}."))
    if mix.pressed:
        made.append(step(PRESS, (mix.press_h or words.PRESS_H) * 60, home=True))
    made.append(step("cheese_chill", words.CHILL_MIN))
    return tuple(made)


# --- Writing it down ----------------------------------------------------------


def start_from_plan(session: Session, mix: Mix, plan: BakePlan, *, now: datetime) -> Cheese:
    begins = plan.start.replace(second=0, microsecond=0)
    underway = begins <= now
    cheese = Cheese(
        **{name: getattr(mix, name) for name in Mix.__dataclass_fields__},
        started_at=begins if underway else None,
        status=BakeStatus.IN_PROGRESS if underway else BakeStatus.PLANNED,
    )
    session.add(cheese)
    at = begins
    for seq, one in enumerate(plan.steps):
        minutes = round(one.duration_min)
        cheese.stage_logs.append(CheeseStep(
            seq=seq, name=one.name, step_key=one.key, planned_min=minutes, planned_start=at,
            planned_temp_c=one.spec.temp_c, hands_on=one.hands_on,
            must_be_home=one.must_be_home, notes=one.spec.stage_note,
        ))
        at += timedelta(minutes=minutes)
    session.flush()
    write_uses(session, cheese)
    return cheese


def write_uses(session: Session, cheese: Cheese) -> None:
    """What it takes out of the cupboard: each line whose name is exactly a
    supply's. Grains are lifted out and used again, so they are not."""
    from app.services import supplies

    for old in session.scalars(select(CheeseIngredientUse).where(CheeseIngredientUse.cheese_id == cheese.id)):
        session.delete(old)
    for line in lines(cheese):
        if not line.grams or line.name == words.CULTURES["grains"].name:
            continue
        found = supplies.match(session, line.name)
        if found is not None:
            session.add(CheeseIngredientUse(cheese_id=cheese.id, ingredient_id=found.id, grams=line.grams))
    session.flush()


def get_cheese(session: Session, cheese_id: int) -> Cheese | None:
    return session.get(Cheese, cheese_id)


def list_cheeses(session: Session) -> list[Cheese]:
    return list(session.scalars(
        select(Cheese).where(Cheese.archived.is_(False)).order_by(Cheese.created_at.desc(), Cheese.id.desc())
    ))


def live_cheeses(session: Session) -> list[Cheese]:
    """Batches whose steps could still come due, oldest first."""
    return list(session.scalars(
        select(Cheese)
        .where(
            Cheese.archived.is_(False),
            Cheese.status.in_((BakeStatus.PLANNED, BakeStatus.IN_PROGRESS)),
        )
        .options(selectinload(Cheese.stage_logs), selectinload(Cheese.checks))
        .order_by(Cheese.id)
    ))


def add_check(session: Session, cheese: Cheese, *, now: datetime, **read) -> CheeseCheck:
    """Write down one look at it. Needs at least one thing read."""
    if not any(value is not None and value is not False for value in read.values()):
        raise ValueError("Nothing to write down: fill in at least one thing.")
    step = current(cheese)
    check = CheeseCheck(at=now, step_key=step.step_key if step else None, **read)
    cheese.checks.append(check)
    session.flush()
    retime(session, cheese, now=now)
    return check


def set_curd(
    session: Session, cheese: Cheese, *, curd_g: float | None, whey_l: float | None, salt_pct: float
) -> None:
    """What came out of the cloth: the salt follows the curd."""
    # More curd or whey than there was milk is a slip of the hand.
    most_l = cheese.litres * 1.3
    if curd_g is not None and not 0 < curd_g <= most_l * words.MILK_KG_L * 1000:
        raise ValueError("That is not what this much milk gives. Weigh the curd without the cloth and bowl.")
    if whey_l is not None and not 0 <= whey_l <= most_l:
        raise ValueError("That is more whey than there was milk.")
    if not 0 <= salt_pct <= words.SALT_MOST:
        raise ValueError(f"Salt is between 0 and {words.SALT_MOST:g} percent of the curd.")
    cheese.curd_g, cheese.whey_l, cheese.salt_pct = curd_g, whey_l, salt_pct
    write_uses(session, cheese)


# --- How far it has got -------------------------------------------------------


def _word(cheese: Cheese, check: CheeseCheck) -> str | None:
    """What one look says: "early", "ready", "over", or nothing."""
    if check.ph is not None:
        kind = words.KINDS[cheese.kind]
        if check.ph < kind.ph_sharp:
            return "over"
        return "ready" if check.ph <= ready_ph(cheese) else "early"
    if check.look:
        return {"liquid": "early", "clean": "ready", "split": "over"}[check.look]
    if check.taste:
        return {"mild": "early", "balanced": "ready", "sour": "over"}[check.taste]
    return None


def ready_ph(cheese: Mix | Cheese) -> float:
    return words.PH_CUT if cheese.warm_c else words.KINDS[cheese.kind].ph_ready


def _souring(session: Session, cheese: Cheese, step: CheeseStep, now: datetime) -> tuple[Progress, str | None]:
    """How far the set is, and what the newest look says of it, if one does."""
    needs_h = _needs_h(cheese)
    clock = ferment.worked(session, cheese, step, now, needs_h=needs_h, ref_c=words.REF_TEMP_C)
    said = next(
        ((one, word) for one in reversed(cheese.checks)
         if one.step_key == step.step_key and (word := _word(cheese, one))),
        None,
    )
    if said is None:
        return clock, None
    # Look again after another eighth of the set, an hour at least.
    return ferment.judged(
        clock, said[1], said[0].at, now, again_h=max(1.0, needs_h / 8 / _rate(clock.temp_c)),
        ready_from=words.READY_FROM, ready_to=words.READY_TO,
    )


def retime(session: Session, cheese: Cheese, *, now: datetime) -> bool:
    """Move the running set's end, and every step after it, to where the
    temperature and the looks now put it. True if anything moved."""
    step = current(cheese)
    if step is None or not step.is_running or step.step_key not in SOURING:
        return False
    progress, _ = _souring(session, cheese, step, now)
    minutes = max(1, math.ceil((progress.ready_at - step.actual_start).total_seconds() / 60))
    if step.planned_min is not None and abs(minutes - step.planned_min) < ferment.RETIME_MIN:
        return False
    step.planned_min = minutes
    followalong.replan(session, cheese, now=now)
    return True


# --- What the readings add up to ----------------------------------------------


@dataclass(frozen=True)
class State:
    """How the batch is doing, in a word, a bar and the next thing to do."""

    key: str
    label: str
    tone: str = "working"
    todo: str = ""
    ready_at: datetime | None = None
    ready_label: str = ""
    zones: tuple[Zone, ...] = ()
    x: float | None = None
    dots: tuple[Dot, ...] = ()
    temp_c: float | None = None
    ph: float | None = None
    #: "milk", "set", "curd", "drain", "press", "cheese", "wheel", "jar" or
    #: "bottle", for the drawing.
    vessel: str = "milk"
    #: 0 still to 4 lively, for the drawing.
    fizz: int = 0


_SOUR_ENDS = (words.READY_FROM, words.READY_TO, words.SCALE_TO)


def _sour_bar(*labels: str) -> tuple[Zone, ...]:
    return bar(*zip(labels, ("working", "ready", "over"), _SOUR_ENDS, strict=True))


_SET_BAR = _sour_bar("Setting", "Clean break", "Too sour")
_KEFIR_BAR = _sour_bar("Fermenting", "Strain it", "Separating")


@dataclass(frozen=True)
class _Wait:
    """A step that only the clock speaks of: its words at each stage."""

    working: str
    ready: str
    over: str
    bar: tuple[Zone, ...]
    scale_to: float
    ready_label: str


def _wait(working: str, ready: str, over: str, ready_label: str, names: Sequence[str], ends: Sequence[float]) -> _Wait:
    tones = ("working", "ready", "over")
    return _Wait(working, ready, over, bar(*zip(names, tones, ends, strict=False)), ends[-1], ready_label)


_WAITS = {
    WARM: _wait("Warming", "Firm enough?", "Take it off the heat", "Off the heat",
                ("Warming", "Firm", "Tough"), (0.8, 1.3, 1.8)),
    DRAIN: _wait("Draining", "Drained enough?", "Drying out", "Drained",
                 ("Draining", "Drained", "Dry"), (0.85, 1.6, 2.2)),
    PRESS: _wait("Pressing", "Take it out", "Take it out", "Out of the press",
                 ("Pressing", "Smooth"), (0.95, 2.0)),
}


def state_of(session: Session, cheese: Cheese, *, now: datetime) -> State:
    """Read the batch. Writes nothing."""
    vessel, ph = _vessel(cheese), _ph(cheese)
    if any(one.spoiled for one in cheese.checks):
        return State("spoiled", "Throw it out", "over", "It has spoiled. Do not taste it.", vessel=vessel, ph=ph)
    if cheese.status is BakeStatus.FAILED:
        return State("failed", "Failed", "over", vessel=vessel, ph=ph)
    step = current(cheese)
    if step is None or cheese.status is BakeStatus.DONE:
        return _made(cheese, now)
    key = step.step_key
    if step.is_running:
        if key in SOURING:
            return _setting(session, cheese, step, now)
        if key in _WAITS:
            return _waiting(cheese, step, now)
        if key in CHILLS:
            share = clocked(step, now)
            ready = share >= 1
            verb = "eat" if cheese.kind == words.CHEESE else "drink"
            return State(
                "ready" if ready else "chilling", f"Ready to {verb}" if ready else "Chilling",
                "ready" if ready else "working", ready_at=step.planned_end, ready_label="Ready",
                zones=bar(("Chilling", "working", 1.0), ("Ready", "ready", 1.5)), x=place(share, 1.5),
                vessel=vessel, ph=ph,
            )
    began = cheese.started_at is not None and any(one.actual_start for one in cheese.stage_logs)
    if not began:
        return State("planned", "Not started", todo=step.name, ready_at=step.planned_start,
                     ready_label="Starts", vessel=vessel)
    todo = "Weigh the curd first." if key == SALT and cheese.salt_pct and not cheese.curd_g else ""
    return State("doing", step.name, "ready", todo, vessel=vessel, ph=ph)


def _vessel(cheese: Cheese) -> str:
    done = {one.step_key for one in cheese.stage_logs if one.is_done}
    begun = {one.step_key for one in cheese.stage_logs if one.actual_start}
    if cheese.kind == words.KEFIR:
        return "bottle" if "kefir_strain" in done else "jar"
    if PRESS in done or (cheese.pressed and cheese.status is BakeStatus.DONE):
        return "wheel"
    if PRESS in begun:
        return "press"
    if DRAIN in done or cheese.status is BakeStatus.DONE:
        return "cheese"
    if DRAIN in begun or "cheese_ladle" in done:
        return "drain"
    if WARM in begun or SET in done:
        return "curd"
    return "milk"


def _ph(cheese: Cheese) -> float | None:
    return next((one.ph for one in reversed(cheese.checks) if one.ph is not None), None)


def _setting(session: Session, cheese: Cheese, step: CheeseStep, now: datetime) -> State:
    progress, said = _souring(session, cheese, step, now)
    share, kefir = progress.share, cheese.kind == words.KEFIR
    if share >= words.READY_TO:
        key, tone = "over", "over"
        label, todo = ("Separating", "Strain it now and chill it.") if kefir else ("Going too sour", "Drain it now.")
    elif share >= words.READY_FROM:
        key, tone = "ready", "ready"
        label = "Ready to strain" if kefir else "Ready to warm" if cheese.warm_c else "Ready to drain"
        todo = "" if said == "ready" else (
            "See that it is thick." if kefir else "Look for a clean break and clear whey."
        )
    else:
        key, tone, todo = "setting", "working", ""
        label = "Just started" if share < 0.12 else "Fermenting" if kefir else "Setting"
    return State(
        key, label, tone, todo, ready_at=progress.ready_at, ready_label="Ready",
        zones=_KEFIR_BAR if kefir else _SET_BAR, x=place(share, words.SCALE_TO),
        dots=dots(cheese, step, now, share, words.SCALE_TO), temp_c=progress.temp_c, ph=_ph(cheese),
        vessel="jar" if kefir else "set" if tone != "working" else "milk", fizz=2 if kefir else 0,
    )


def _waiting(cheese: Cheese, step: CheeseStep, now: datetime) -> State:
    said, share = _WAITS[step.step_key], clocked(step, now)
    x = place(share, said.scale_to)
    tone = next((zone.tone for zone in said.bar if x < zone.end), said.bar[-1].tone)
    read = ferment.last_check(cheese, step, "temp_c")
    todo = ""
    if step.step_key == WARM and read and cheese.warm_c and read.temp_c > cheese.warm_c + words.TOO_HOT_C:
        tone, todo = "over", "Hotter than you meant: it turns tough."
    elif step.step_key == DRAIN and tone != "working" and not cheese.curd_g:
        todo = "Weigh the curd."
    return State(
        step.step_key.removeprefix("cheese_"), {"working": said.working, "ready": said.ready, "over": said.over}[tone],
        tone, todo, ready_at=step.planned_end, ready_label=said.ready_label, zones=said.bar, x=x,
        dots=dots(cheese, step, now, share, said.scale_to),
        temp_c=read.temp_c if read else step.planned_temp_c, ph=_ph(cheese), vessel=_vessel(cheese),
    )


def keeps_until(cheese: Cheese) -> datetime | None:
    """When it should be gone, from when it went into the fridge for good.
    Garlic and herbs shorten it."""
    chill = next((one for one in cheese.stage_logs if one.step_key in CHILLS), None)
    since = chill.actual_start if chill else None
    if since is None:
        return None
    days = words.KEEPS_DAYS[cheese.kind]
    return since + timedelta(days=min(days, words.KEEPS_FLAVOURED) if cheese.flavour else days)


def _made(cheese: Cheese, now: datetime) -> State:
    best_by = keeps_until(cheese)
    past = best_by is not None and now > best_by
    done = cheese.status is BakeStatus.DONE
    label = "Done" if done else "Past its best" if past else (
        "Ready to eat" if cheese.kind == words.CHEESE else "Ready to drink"
    )
    return State(
        "done" if done else "past" if past else "ready", label, "over" if past and not done else "ready",
        ready_at=None if done and past else best_by, ready_label="Keeps until",
        ph=_ph(cheese), vessel=_vessel(cheese),
    )


# --- Alerts -------------------------------------------------------------------


def due_moments(step: CheeseStep) -> tuple[datetime, ...]:
    return ferment.due_moments(step, last_key=step.step_key if step.step_key in CHILLS else "")


def headline(alert: Alert) -> str:
    step = alert.cheese_step
    if step is None:
        return "Cheese"
    what = step.cheese.kind_label.lower()
    if step.step_key in CHILLS:
        return f"The {what} is ready"
    # These ring when they end, not when they begin.
    if step.step_key == DRAIN:
        return "Take the curd down and weigh it"
    if step.step_key == PRESS:
        return "Take the cheese out of the press"
    return step.name


def reconcile_alerts(session: Session, now: datetime, result) -> None:
    ferment.reconcile_alerts(
        session, now, result, batches=live_cheeses(session), pointer="cheese_step_id",
        kind=AlertKind.CHEESE_DUE, moments=due_moments, retime=retime,
    )


def acknowledge_alerts(session: Session, steps: Sequence[CheeseStep], now: datetime) -> None:
    ferment.acknowledge_alerts(session, steps, now, pointer="cheese_step_id")
