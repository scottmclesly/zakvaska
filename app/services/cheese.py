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
from app.models.cheese import Cheese, CheeseCheck, CheeseIngredientUse, CheeseStep, Reads
from app.models.enums import AlertKind, BakeStatus
from app.services import ferment, followalong, measures, settings_store
from app.services.bakeplan import BakePlan, StepSpec
from app.services.ferment import Dot, Progress, Zone, bar, clocked, current, dots, place

SET, WARM, DRAIN, SALT = "cheese_set", "cheese_warm", "cheese_drain", "cheese_salt"
PRESS, STRETCH, FERMENT = "cheese_press", "cheese_stretch", "kefir_ferment"
COOL = "cheese_cool"
CHILLS = ("cheese_chill", "kefir_chill")
#: The steps that set the milk: what the readings speak of.
SETTING = (SET, FERMENT)
MIN_L, MAX_L = 0.1, 200.0
#: Rennet and acid: look again this soon after "still liquid", and move the
#: steps for a change this small. A souring curd has hours for both.
QUICK_AGAIN_H, QUICK_RETIME_MIN = 5 / 60, 1


# --- What goes in -------------------------------------------------------------


@dataclass(frozen=True)
class Mix(Reads):
    """What a batch is made to. A `Cheese` answers to the same names."""

    kind: str = words.CHEESE
    culture: str = "kefir"
    litres: float = 4.0
    culture_per_l: float = 100.0
    milk: str | None = None
    rennet: bool = False
    acid: str | None = None
    acid_per_l: float | None = None
    vessel_l: float | None = None
    tablet_l: float | None = None
    temp_c: float = words.REF_TEMP_C
    add_c: float | None = None
    hold_min: int | None = None
    in_box: bool = False
    set_h: float | None = None
    drain_h: float | None = None
    press_h: float | None = None
    warm_c: float | None = None
    warm_min: int | None = None
    cool_min: int | None = None
    pressed: bool = False
    salt_pct: float = 0.0
    salt_per_l: float | None = None
    flavour: str | None = None
    finish: str | None = None
    cream_per_l: float | None = None
    keeps_days: int | None = None


def cultures_for(kind: str) -> dict[str, words.Culture]:
    return {key: one for key, one in words.CULTURES.items() if kind in one.per_l}


def coagulants_for(kind: str) -> dict[str, words.Coagulant]:
    if kind == words.KEFIR:
        return {key: words.COAGULANTS[key] for key in cultures_for(kind)}
    return words.COAGULANTS


@dataclass(frozen=True)
class Line:
    name: str
    #: None while it waits for the curd to be weighed.
    grams: float | None
    #: Set on the milk, which is measured and not weighed.
    litres: float | None = None
    per_l: float | None = None
    #: Said in words: a part of a tablet.
    count: str = ""
    note: str = ""
    role: str = "other"


#: The setting that keeps what the packet says.
TABLET_SETTING = "rennet_tablet_l"


def tablet_sets(session: Session, volume_unit: str = measures.LITRE) -> float:
    """Litres one tablet of the baker's own rennet sets, or the usual kind's,
    in the figure its packet gives (13 gallons, 50 litres)."""
    try:
        kept = float(settings_store.get_setting(session, TABLET_SETTING) or 0)
    except ValueError:
        kept = 0
    if kept > 0:
        return kept
    return 13 * measures.litres_in(volume_unit) if volume_unit == measures.GALLON else words.TABLET_L


def tablets(litres: float, tablet_l: float | None) -> float:
    """Rennet tablets for this much milk, in the quarters they are scored
    in, and never less than one: a quarter sets a little milk as well."""
    return max(round(litres / (tablet_l or words.TABLET_L) * 4), 1) / 4


def tablet_text(litres: float, tablet_l: float | None) -> str:
    many = tablets(litres, tablet_l)
    whole, part = int(many), {0: "", 0.25: "¼", 0.5: "½", 0.75: "¾"}[many % 1]
    return f"{whole or ''} {part}".strip() + (" tablet" if many <= 1 else " tablets")


def salt_g(mix: Mix | Cheese) -> float | None:
    """Salt for the curd there is; None until it is weighed, or for none."""
    if mix.salt_per_l:
        return mix.salt_per_l * mix.litres
    curd_g = getattr(mix, "curd_g", None)  # a plan has none yet
    if not mix.salt_pct or not curd_g:
        return None
    return curd_g * mix.salt_pct / 100


def salt_waits(mix: Mix | Cheese) -> bool:
    """Whether there is no saying how much until the curd is weighed."""
    return bool(mix.salt_pct and not mix.salt_per_l and not getattr(mix, "curd_g", None))


def lines(mix: Mix | Cheese) -> tuple[Line, ...]:
    """Everything that goes in, in order."""
    made = [Line(mix.milk_label, mix.litres * words.MILK_KG_L * 1000, litres=mix.litres)]
    def dosed(name: str, per_l: float, **more) -> Line:
        return Line(name, per_l * mix.litres, per_l=per_l, **more)

    if mix.culture != words.NONE:
        made.append(dosed(words.CULTURES[mix.culture].name, mix.culture_per_l))
    if mix.acid:
        made.append(dosed(words.ACIDS[mix.acid].name, mix.acid_per_l or 0.0))
    if mix.rennet:
        made.append(Line("Rennet", None, count=tablet_text(mix.litres, mix.tablet_l)))
    if mix.salt_per_l:
        made.append(dosed("Salt", mix.salt_per_l, role="salt"))
    elif mix.salt_pct:
        made.append(Line("Salt", salt_g(mix), note=f"{mix.salt_pct:g}% of the drained curd", role="salt"))
    if mix.cream_per_l:
        made.append(dosed("Light cream", mix.cream_per_l))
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


def set_h(mix: Mix | Cheese) -> float:
    """Hours the milk stands, where it stands."""
    return mix.set_h or usual_set_h(mix)


def drain_h(mix: Mix | Cheese) -> float:
    return mix.drain_h or words.METHODS[mix.method].drain_h


def _needs_h(mix: Mix | Cheese) -> float:
    """Hours a souring set needs at `REF_TEMP_C`. The baker's own are hours
    at the temperature it was planned for."""
    if mix.set_h:
        return mix.set_h * _rate(mix.temp_c)
    return words.KINDS[mix.kind].hours


def usual_set_h(mix: Mix | Cheese) -> float:
    """Rennet and acid are over in minutes, and the degrees a kitchen is out
    by change that little; a culture is as slow as it is cool."""
    quick = words.METHODS[mix.method].set_h
    return words.KINDS[mix.kind].hours / _rate(mix.temp_c) if quick is None else quick


def usual_salt(pressed: bool) -> float:
    return words.SALT_PRESSED if pressed else words.SALT_LOOSE


def specs(mix: Mix) -> tuple[StepSpec, ...]:
    """The batch as `bakeplan` steps: only those that were chosen."""
    def step(key, minutes, *, hands_on=False, home=False, temp=None, note=None, name=None):
        said = words.STEPS[key]
        return StepSpec(
            key=key, name=name or said.name, duration_min=max(1, round(minutes)), hands_on=hands_on,
            must_be_home=home, temp_c=temp, stage_note=note or said.notes or None,
        )

    standing = set_h(mix) * 60
    grains = mix.culture == "grains"
    if mix.kind == words.KEFIR:
        return (
            step("kefir_mix", 10, hands_on=True),
            step(FERMENT, standing, temp=mix.temp_c),
            step("kefir_strain", 15, hands_on=True, note=None if grains else "Stir it smooth."),
            step("kefir_chill", words.CHILL_MIN),
        )
    method = mix.method
    if method == words.SOUR:
        made = [step("cheese_mix", 20, hands_on=True), step(SET, standing, temp=mix.temp_c)]
    elif method == words.RENNET:
        soured = [words.ACIDS[mix.acid].label.lower()] if mix.acid else []
        if mix.culture != words.NONE:
            soured.insert(0, words.CULTURES[mix.culture].label.lower())
        made = [
            step("cheese_mix", 20, hands_on=True, temp=mix.add_c or mix.temp_c, name="Warm the milk",
                 note=f"Slowly, with the {' and '.join(soured)} stirred in." if soured else "Slowly, stirring."),
            step("cheese_rennet", 5, hands_on=True),
            step(SET, standing, temp=mix.temp_c, note="Not moved. Then try it for a clean break."),
        ]
    else:
        held = f" Hold it there for {mix.hold_min} minutes." if mix.hold_min else ""
        acid = words.ACIDS[mix.acid].label.lower()
        made = [
            step("cheese_heat", 30 + (mix.hold_min or 0), hands_on=True, temp=mix.temp_c,
                 note=words.STEPS["cheese_heat"].notes + held),
            step("cheese_acid", 5, hands_on=True, name=f"Stir in the {acid}"),
            step(SET, standing, name="Rest", note="Off the heat, lid on."),
        ]

    if mix.finish == "stretch":
        made.append(step(STRETCH, 30, hands_on=True, temp=words.STRETCH_C))
        made.append(step("cheese_chill", 20, note="In salted ice water, then dry it and put it in the fridge."))
        return tuple(made)

    if mix.warm_c:
        # Kept as warm as it set, it is only being stirred.
        kept = mix.warm_c <= mix.temp_c + 1 and method == words.RENNET
        made.append(step(
            WARM, mix.warm_min or words.METHODS[method].warm_min, hands_on=True, temp=mix.warm_c,
            name="Cut and stir the curd" if kept else None,
            note="Cut it, then stir it slowly and keep it warm." if kept else None,
        ))
        if mix.cool_min:
            made.append(step(COOL, mix.cool_min))
    seasoned = bool(mix.salt_pct or mix.salt_per_l or mix.flavour or mix.finish)
    if mix.finish == "cream":
        made.append(step("cheese_rinse", 20, hands_on=True))
    else:
        made.append(step(
            "cheese_ladle", 15 if method == words.SOUR else 5, hands_on=True,
            note="Lift the grains out first. Save the whey." if grains else None,
        ))
    # What follows a hands-on step calls for itself.
    made.append(step(DRAIN, drain_h(mix) * 60, home=not seasoned,
                     note=None if seasoned else "Hung over a bowl. Weigh the curd when it is done."))
    if seasoned:
        creamed = mix.finish == "cream"
        made.append(step(
            SALT, 20 if method == words.SOUR else 10, hands_on=True,
            name="Salt and cream" if creamed else "Salt it" if not mix.flavour else None,
            note=f"Work in the {mix.flavour}." if mix.flavour and not (mix.salt_pct or mix.salt_per_l)
            else "Work it in evenly." if mix.salt_per_l
            else "Weigh the curd first: the salt follows it. Then stir in the cream." if creamed else None,
        ))
    if mix.pressed:
        made.append(step(PRESS, (mix.press_h or words.PRESS_H) * 60, home=True))
    if method == words.ACID and not mix.pressed:
        return tuple(made)  # eaten as it is, still warm
    made.append(step("cheese_chill", words.CHILL_MIN))
    return tuple(made)


# --- Writing it down ----------------------------------------------------------


def start_from_plan(
    session: Session, mix: Mix, plan: BakePlan, *, now: datetime,
    recipe_version_id: int | None = None, from_id: int | None = None,
) -> Cheese:
    begins = plan.start.replace(second=0, microsecond=0)
    underway = begins <= now
    cheese = Cheese(
        **{name: getattr(mix, name) for name in Mix.__dataclass_fields__},
        recipe_version_id=recipe_version_id, from_id=from_id,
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
        if found is None and line.litres:
            found = supplies.match(session, "Milk")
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


def _set_so_far(session: Session, cheese: Cheese, step: CheeseStep, now: datetime) -> tuple[Progress, str | None]:
    """How far the set is, and what the newest look says of it, if one does."""
    if cheese.method == words.SOUR:
        needs_h = _needs_h(cheese)
        clock = ferment.worked(session, cheese, step, now, needs_h=needs_h, ref_c=words.REF_TEMP_C)
        # Look again after another eighth of the set, an hour at least.
        again_h = max(1.0, needs_h / 8 / _rate(clock.temp_c))
    else:
        needed = timedelta(hours=set_h(cheese))
        clock = Progress((now - step.actual_start) / needed, step.actual_start + needed, cheese.temp_c)
        again_h = QUICK_AGAIN_H
    said = next(
        ((one, word) for one in reversed(cheese.checks)
         if one.step_key == step.step_key and (word := _word(cheese, one))),
        None,
    )
    if said is None:
        return clock, None
    return ferment.judged(
        clock, said[1], said[0].at, now, again_h=again_h,
        ready_from=words.READY_FROM, ready_to=words.READY_TO,
    )


def retime(session: Session, cheese: Cheese, *, now: datetime) -> bool:
    """Move the running set's end, and every step after it, to where the
    temperature and the looks now put it. True if anything moved."""
    step = current(cheese)
    if step is None or not step.is_running or step.step_key not in SETTING:
        return False
    progress, _ = _set_so_far(session, cheese, step, now)
    minutes = max(1, math.ceil((progress.ready_at - step.actual_start).total_seconds() / 60))
    least = ferment.RETIME_MIN if cheese.method == words.SOUR else QUICK_RETIME_MIN
    if step.planned_min is not None and abs(minutes - step.planned_min) < least:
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
    #: "milk", "set", "curd", "drain", "press", "jar" or "bottle", or "made",
    #: which is drawn as the cheese it is, for the drawing.
    vessel: str = "milk"
    #: 0 still to 4 lively, for the drawing.
    fizz: int = 0


_SOUR_ENDS = (words.READY_FROM, words.READY_TO, words.SCALE_TO)


def _sour_bar(*labels: str) -> tuple[Zone, ...]:
    return bar(*zip(labels, ("working", "ready", "over"), _SOUR_ENDS, strict=True))


_SET_BAR = _sour_bar("Setting", "Clean break", "Too sour")
_RENNET_BAR = _sour_bar("Setting", "Clean break", "Too firm")
_ACID_BAR = _sour_bar("Curdling", "Ladle it", "Cooling")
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
    COOL: _wait("Cooling", "Cool enough?", "Ladle it out", "Cooled",
                ("Cooling", "Cool", "Souring"), (0.9, 1.6, 2.2)),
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
        if key in SETTING:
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
    todo = "Weigh the curd first." if key == SALT and salt_waits(cheese) else ""
    return State("doing", step.name, "ready", todo, vessel=vessel, ph=ph)


def _vessel(cheese: Cheese) -> str:
    done = {one.step_key for one in cheese.stage_logs if one.is_done}
    begun = {one.step_key for one in cheese.stage_logs if one.actual_start}
    if cheese.kind == words.KEFIR:
        return "bottle" if "kefir_strain" in done else "jar"
    if cheese.status is BakeStatus.DONE or PRESS in done or STRETCH in done:
        return "made"
    if PRESS in begun:
        return "press"
    if DRAIN in done:
        return "made"
    if DRAIN in begun or {"cheese_ladle", "cheese_rinse"} & done:
        return "drain"
    if WARM in begun or SET in done:
        return "curd"
    return "milk"


def _ph(cheese: Cheese) -> float | None:
    return next((one.ph for one in reversed(cheese.checks) if one.ph is not None), None)


def _setting(session: Session, cheese: Cheese, step: CheeseStep, now: datetime) -> State:
    progress, said = _set_so_far(session, cheese, step, now)
    share, kefir, method = progress.share, cheese.kind == words.KEFIR, cheese.method
    if share >= words.READY_TO:
        key, tone = "over", "over"
        label, todo = (
            ("Separating", "Strain it now and chill it.") if kefir
            else ("Going too sour", "Drain it now.") if method == words.SOUR
            else ("Time to cut it", "Not set at all? Then the milk or the rennet is at fault.")
            if method == words.RENNET else ("Cooling", "Ladle it out now.")
        )
    elif share >= words.READY_FROM:
        key, tone = "ready", "ready"
        label = (
            "Ready to strain" if kefir else "Ready to ladle" if method == words.ACID
            else "Ready to cut" if method == words.RENNET
            else "Ready to warm" if cheese.warm_c else "Ready to drain"
        )
        todo = "" if said == "ready" else (
            "See that it is thick." if kefir else "See that the whey is clear." if method == words.ACID
            else "Look for a clean break and clear whey."
        )
    else:
        key, tone, todo = "setting", "working", ""
        label = (
            "Fermenting" if kefir and share >= 0.12 else "Resting" if method == words.ACID
            else "Just started" if share < 0.12 else "Setting"
        )
    zones = _KEFIR_BAR if kefir else {words.RENNET: _RENNET_BAR, words.ACID: _ACID_BAR}.get(method, _SET_BAR)
    return State(
        key, label, tone, todo, ready_at=progress.ready_at, ready_label="Ready",
        zones=zones, x=place(share, words.SCALE_TO),
        dots=dots(cheese, step, now, share, words.SCALE_TO), temp_c=progress.temp_c, ph=_ph(cheese),
        vessel="jar" if kefir else "curd" if method == words.ACID else "set" if tone != "working" else "milk",
        fizz=2 if kefir else 0,
    )


def _waiting(cheese: Cheese, step: CheeseStep, now: datetime) -> State:
    said, share = _WAITS[step.step_key], clocked(step, now)
    x = place(share, said.scale_to)
    tone = next((zone.tone for zone in said.bar if x < zone.end), said.bar[-1].tone)
    read = ferment.last_check(cheese, step, "temp_c")
    todo = ""
    if step.step_key == WARM and read and cheese.warm_c and read.temp_c > cheese.warm_c + words.TOO_HOT_C:
        tone, todo = "over", "Hotter than you meant: it turns tough."
    elif step.step_key == COOL and read and tone == "working" and read.temp_c <= words.COOL_TO_C:
        tone = "ready"  # the thermometer over the clock
    elif step.step_key == DRAIN and tone != "working" and not cheese.curd_g:
        todo = "Weigh the curd."
    planned = None if step.step_key == COOL else step.planned_temp_c  # it is on its way down
    return State(
        step.step_key.removeprefix("cheese_"), {"working": said.working, "ready": said.ready, "over": said.over}[tone],
        tone, todo, ready_at=step.planned_end, ready_label=said.ready_label, zones=said.bar, x=x,
        dots=dots(cheese, step, now, share, said.scale_to),
        temp_c=read.temp_c if read else planned, ph=_ph(cheese), vessel=_vessel(cheese),
    )


def keeps_until(cheese: Cheese) -> datetime | None:
    """When it should be gone, from when it went into the fridge for good.
    Garlic and herbs shorten it."""
    last = cheese.stage_logs[-1] if cheese.stage_logs else None
    # Without a chill it is made when its last step is.
    since = last and (last.actual_start if last.step_key in CHILLS else last.actual_end)
    if since is None:
        return None
    days = cheese.keeps_days or words.KEEPS_DAYS[cheese.kind]
    return since + timedelta(days=min(days, words.KEEPS_FLAVOURED) if cheese.flavour else days)


def _made(cheese: Cheese, now: datetime) -> State:
    best_by = keeps_until(cheese)
    past = best_by is not None and now > best_by
    done = cheese.status is BakeStatus.DONE
    label = "Done" if done and (past or best_by is None) else "Past its best" if past else (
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


def looks(cheese: Mix | Cheese) -> dict[str, str]:
    """What can be seen of this set, and the words for it."""
    return words.LOOKS[cheese.kind if cheese.method == words.SOUR else cheese.method]


def headline(alert: Alert) -> str:
    step = alert.cheese_step
    if step is None:
        return "Cheese"
    made = step.cheese.recipe_version
    what = made.recipe.name if made else step.cheese.kind_label.lower()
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
