"""Kvas: what to weigh, when each step falls, and how the brew is doing.

Three things, each reusing what a bake day already has:

* **Ratios** are grams to a litre, kept on the brew. `lines` turns them into
  what to weigh.
* **The timeline** is `bakeplan`'s own chain of steps (`specs`), written
  down as `BrewStep`s and followed by `services/followalong.py`.
* **The state** (`state_of`) is the clock and the temperature first, then
  whatever the baker has read, tasted or felt, which overrules them.

The hours are a rule of thumb: they halve or double for every 10 °C, as a
starter's do (`services/timing.py`), and a taste is worth more than either.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.data import kvas as words
from app.models.alert import Alert
from app.models.box import BoxReading
from app.models.brew import Brew, BrewCheck, BrewIngredientUse, BrewStep
from app.models.enums import AlertKind, BakeStatus, BubbleLevel
from app.services import followalong, scale, timing
from app.services.bakeplan import BakePlan, StepSpec

FERMENT, FIZZ, CHILL, STEEP = "kvas_ferment", "kvas_fizz", "kvas_chill", "kvas_steep"
DRYING, TOAST, POUR = "kvas_dry", "kvas_toast", "kvas_pour"
MIN_L, MAX_L = 0.25, 50.0
#: A change in the ferment smaller than this moves nothing.
RETIME_MIN = 10


# --- Ratios -----------------------------------------------------------------


@dataclass(frozen=True)
class Mix:
    """What a brew is made to. A `Brew` answers to the same names."""

    style: str = "crusts"
    culture: str = "yeast"
    sourness: str = "medium"
    litres: float = 3.0
    grist_per_l: float = 0.0
    sugar_per_l: float = 0.0
    culture_per_l: float = 0.0
    temp_c: float = words.REF_TEMP_C
    in_box: bool = False
    jar_id: int | None = None
    strained_l: float | None = None
    #: Fresh bread to be dried into the crusts, or None for dried crusts.
    bread_g: float | None = None
    dry_temp_c: float | None = None
    #: Rye malt steeped along with the crusts, in all.
    malt_g: float | None = None

    @property
    def volume_l(self) -> float:
        return self.strained_l or self.litres


@dataclass(frozen=True)
class Line:
    name: str
    grams: float
    #: Grams to a litre, or None for the water.
    per_l: float | None = None
    note: str = ""
    role: str = "other"


def bread_for(crusts_g: float) -> float:
    """Fresh bread that dries to this much, to the nearest 5 g."""
    return round(crusts_g / words.DRY_YIELD / 5) * 5.0


def lines(mix: Mix | Brew) -> tuple[Line, ...]:
    """Everything to weigh, in the order it goes in."""
    style, culture = words.STYLES[mix.style], words.CULTURES[mix.culture]
    grist = mix.grist_per_l * mix.litres
    water = mix.litres * 1000 + grist * style.holds
    made = [Line(style.grist, grist, mix.grist_per_l)]
    if mix.malt_g:
        malt = words.STYLES["malt"]
        water += mix.malt_g * malt.holds
        made.append(Line(malt.grist, mix.malt_g, mix.malt_g / mix.litres))
    if mix.bread_g:
        made.insert(0, Line("Rye bread", mix.bread_g, note="fresh"))
    if mix.style == "malt":
        # The malt is scalded in a little of the water and topped up cool,
        # which brings it down to where yeast can go in.
        made += [
            Line("Water", water / 6, note="boiling", role="water"),
            Line("Water", water * 5 / 6, note="cool, to top up", role="water"),
        ]
    else:
        made.append(Line("Water", water, note="boiling", role="water"))
    made += [
        Line("Sugar", mix.sugar_per_l * mix.volume_l, mix.sugar_per_l, role="sweetener"),
        Line(culture.name, mix.culture_per_l * mix.volume_l, mix.culture_per_l,
             role="levain" if mix.culture == "starter" else "other"),
        Line("Raisins", words.RAISINS_G * mix.volume_l, words.RAISINS_G,
             note=f"about {max(1, round(6 * mix.volume_l))}, in the bottles"),
    ]
    return tuple(line for line in made if line.grams > 0)


# --- Hours ------------------------------------------------------------------


def _rate(temp_c: float) -> float:
    """How fast it works against `REF_TEMP_C`."""
    held = min(max(temp_c, timing.MIN_TEMP_C), timing.MAX_TEMP_C)
    return 2 ** ((held - words.REF_TEMP_C) / timing.Q_STEP_C)


def _needs_h(mix: Mix | Brew, key: str) -> float:
    """Hours it needs at `REF_TEMP_C`."""
    base = words.FIZZ_H if key == FIZZ else words.SOURNESS[mix.sourness][1]
    return base * words.CULTURES[mix.culture].slower


def _dry_h(temp_c: float | None) -> float:
    """Hours to dry fresh bread at this temperature."""
    return words.DRY_REF_H / words.DRY_Q10 ** (((temp_c or words.DRY_AT_C) - words.DRY_REF_C) / 10)


def specs(mix: Mix) -> tuple[StepSpec, ...]:
    """The brew as `bakeplan` steps."""
    style = words.STYLES[mix.style]

    def step(key, minutes, *, hands_on=False, home=False, temp=None, note=None):
        said = words.STEPS[key]
        return StepSpec(
            key=key, name=said.name, duration_min=round(minutes), hands_on=hands_on,
            must_be_home=home, temp_c=temp, stage_note=note or said.notes or None,
        )

    ferment, fizz = (_needs_h(mix, key) / _rate(mix.temp_c) * 60 for key in (FERMENT, FIZZ))
    malt = mix.style == "malt"
    made = [] if malt else [step(TOAST, 25, hands_on=True)]
    if mix.bread_g:
        made.insert(0, step(DRYING, _dry_h(mix.dry_temp_c) * 60, temp=mix.dry_temp_c or words.DRY_AT_C))
    made += [
        step("kvas_pour", 10, hands_on=True,
             note="Stir the malt into the boiling water. Cover it." if malt else None),
        step(STEEP, style.steep_min),
        step("kvas_strain", 20, hands_on=True,
             note="Top up with the cool water, strain, sweeten, and stir in the culture "
                  "once it is lukewarm." if malt else None),
        step(FERMENT, ferment, temp=mix.temp_c),
        step("kvas_bottle", 20, hands_on=True),
        # Left too long in the warm a bottle can burst: be there at the end.
        step(FIZZ, fizz, home=True, temp=mix.temp_c),
        step(CHILL, words.CHILL_MIN),
    ]
    return tuple(made)


# --- Writing it down ----------------------------------------------------------


def start_from_plan(session: Session, mix: Mix, plan: BakePlan, *, now: datetime) -> Brew:
    begins = plan.start.replace(second=0, microsecond=0)
    underway = begins <= now
    brew = Brew(
        **{name: getattr(mix, name) for name in (
            "style", "culture", "sourness", "jar_id", "litres", "grist_per_l",
            "sugar_per_l", "culture_per_l", "temp_c", "in_box",
            "bread_g", "dry_temp_c", "malt_g",
        )},
        started_at=begins if underway else None,
        status=BakeStatus.IN_PROGRESS if underway else BakeStatus.PLANNED,
    )
    session.add(brew)
    at = begins
    for seq, one in enumerate(plan.steps):
        minutes = round(one.duration_min)
        brew.stage_logs.append(BrewStep(
            seq=seq, name=one.name, step_key=one.key, planned_min=minutes, planned_start=at,
            planned_temp_c=one.spec.temp_c, hands_on=one.hands_on,
            must_be_home=one.must_be_home, notes=one.spec.stage_note,
        ))
        at += timedelta(minutes=minutes)
    session.flush()
    write_uses(session, brew)
    return brew


def write_uses(session: Session, brew: Brew) -> None:
    """What it takes out of the cupboard: each line whose name is exactly a
    supply's. Written again when the litres change."""
    from app.services import supplies

    for old in session.scalars(select(BrewIngredientUse).where(BrewIngredientUse.brew_id == brew.id)):
        session.delete(old)
    for line in lines(brew):
        if brew.bread_g and line.name == words.STYLES[brew.style].grist:
            continue  # Made from the bread, not taken from the cupboard.
        found = supplies.match(session, line.name)
        if found is not None:
            session.add(BrewIngredientUse(brew_id=brew.id, ingredient_id=found.id, grams=line.grams))
    session.flush()


def get_brew(session: Session, brew_id: int) -> Brew | None:
    return session.get(Brew, brew_id)


def list_brews(session: Session) -> list[Brew]:
    return list(session.scalars(
        select(Brew).where(Brew.archived.is_(False)).order_by(Brew.created_at.desc(), Brew.id.desc())
    ))


def live_brews(session: Session) -> list[Brew]:
    """Brews whose steps could still come due, oldest first."""
    return list(session.scalars(
        select(Brew)
        .where(
            Brew.archived.is_(False),
            Brew.status.in_((BakeStatus.PLANNED, BakeStatus.IN_PROGRESS)),
        )
        .options(selectinload(Brew.stage_logs), selectinload(Brew.checks))
        .order_by(Brew.id)
    ))


def add_check(session: Session, brew: Brew, *, now: datetime, **read) -> BrewCheck:
    """Write down one look at it. Needs at least one thing read."""
    if not any(value is not None and value is not False for value in read.values()):
        raise ValueError("Nothing to write down: fill in at least one thing.")
    current = _current(brew)
    check = BrewCheck(at=now, step_key=current.step_key if current else None, **read)
    brew.checks.append(check)
    session.flush()
    retime(session, brew, now=now)
    return check


def set_bread(
    session: Session, brew: Brew, grams: float, *, temp_c: float, since: datetime | None, now: datetime
) -> None:
    """The crusts are being made from this much fresh bread. A brew planned
    from dried crusts gets a drying step ahead of its toasting, begun at
    `since`; toasting that had been started has not really begun."""
    brew.bread_g, brew.dry_temp_c = grams, temp_c
    step = brew.step(DRYING)
    if step is None:
        said = words.STEPS[DRYING]
        toast = brew.step(TOAST)
        toast.actual_start = None
        first = toast.seq
        for one in brew.stage_logs:
            one.seq += 1
        begun = since or now
        step = BrewStep(
            seq=first, name=said.name, step_key=DRYING, planned_start=begun, actual_start=begun,
            hands_on=False, must_be_home=False, notes=said.notes,
            planned_min=round(_dry_h(temp_c) * 60),
        )
        brew.stage_logs.append(step)
        brew.started_at = min(brew.started_at or begun, begun)
        brew.status = BakeStatus.IN_PROGRESS
        session.flush()
        session.expire(brew, ["stage_logs"])
        step = brew.step(DRYING)
    step.planned_temp_c = temp_c
    if not step.is_running:
        step.planned_min = round(_dry_h(temp_c) * 60)
    write_uses(session, brew)
    retime(session, brew, now=now)
    followalong.replan(session, brew, now=now)


def set_crusts(session: Session, brew: Brew, grams: float) -> None:
    """What the crusts really weigh: the litres, and all else, follow."""
    litres = grams / brew.grist_per_l
    if not MIN_L <= litres <= MAX_L:
        raise ValueError(f"That would make {litres:.2g} litres, which is not a brew.")
    brew.litres = litres
    write_uses(session, brew)


def set_malt(session: Session, brew: Brew, grams: float) -> None:
    """Rye malt that went in with the crusts, in all; 0 for none."""
    brew.malt_g = grams or None
    write_uses(session, brew)


def scale_reading(session: Session, now: datetime, *, least: float = 200) -> float | None:
    """What was put on the kitchen scale in the last ten minutes, if it could
    be a vessel of kvas."""
    last = scale.latest_weight(session)
    if last is None or last.grams is None or last.grams < least:
        return None
    return last.grams if now - last.received_at <= timedelta(minutes=10) else None


# --- How far it has got -------------------------------------------------------


def _current(brew: Brew) -> BrewStep | None:
    """The step in hand: the one running, else the first not yet done."""
    running = next((one for one in brew.stage_logs if one.is_running), None)
    return running or next((one for one in brew.stage_logs if not one.is_done), None)


def _temps(session: Session, brew: Brew, start: datetime, until: datetime) -> list[tuple[datetime, float]]:
    """Its temperature from `start`, as (since when, °C). The box's own
    readings when it stands in the box, else what the checks said."""
    read = [(one.at, one.temp_c) for one in brew.checks if one.temp_c is not None]
    if brew.in_box:
        rows = session.execute(
            select(BoxReading.taken_at, BoxReading.air_c)
            .where(BoxReading.taken_at >= start, BoxReading.taken_at <= until,
                   BoxReading.air_c.is_not(None))
            .order_by(BoxReading.taken_at)
        )
        read = [(at, celsius) for at, celsius in rows] or read
    before = [temp for at, temp in read if at <= start]
    after = [(at, temp) for at, temp in read if start < at <= until]
    return [(start, before[-1] if before else brew.temp_c), *after]


@dataclass(frozen=True)
class Progress:
    """How much of the hours it needs have gone, and when they will have."""

    share: float
    ready_at: datetime
    temp_c: float


def _worked(session: Session, brew: Brew, step: BrewStep, now: datetime) -> Progress:
    end = step.actual_end or now
    temps = _temps(session, brew, step.actual_start, end)
    done_h = 0.0
    for (at, temp), (until, _) in zip(temps, [*temps[1:], (end, 0.0)], strict=True):
        done_h += (until - at).total_seconds() / 3600 * _rate(temp)
    needs, temp_c = _needs_h(brew, step.step_key), temps[-1][1]
    left_h = (needs - done_h) / _rate(temp_c)
    return Progress(done_h / needs, end + timedelta(hours=left_h), temp_c)


@dataclass(frozen=True)
class Drying:
    """Fresh bread on its way to being crusts."""

    bread_g: float
    now_g: float
    crusts_g: float
    share: float
    ready_at: datetime


def drying_of(brew: Brew, *, now: datetime) -> Drying | None:
    """How far the bread has dried: its water leaves by the same share each
    hour. A weight taken on the way says how fast this bread really goes."""
    step = brew.step(DRYING)
    if step is None or not brew.bread_g or step.actual_start is None:
        return None
    floor, wet = words.DRY_FLOOR, words.WET / (1 - words.WET)
    solid = brew.bread_g * (1 - words.WET)
    to_go = math.log((wet - floor) / (words.DRY / (1 - words.DRY) - floor))
    needs_h, crusts = _dry_h(brew.dry_temp_c), brew.bread_g * words.DRY_YIELD
    weighed = _last(brew, step, "weight_g")
    if weighed is not None:
        gone_h = (weighed.at - step.actual_start).total_seconds() / 3600
        if weighed.weight_g <= crusts:
            # Dry already, whatever the hours say.
            crusts, needs_h = weighed.weight_g, max(gone_h, 1 / 60)
        elif gone_h >= 0.25:
            left = min(max((weighed.weight_g / solid - 1 - floor) / (wet - floor), 1e-6), 0.98)
            needs_h = min(max(to_go * gone_h / -math.log(left), needs_h / 4), needs_h * 4)
    share = max(((step.actual_end or now) - step.actual_start).total_seconds() / 3600 / needs_h, 0.0)
    water = floor + (wet - floor) * math.exp(-to_go * min(share, 1.0))
    return Drying(
        brew.bread_g, max(solid * (1 + water), crusts) if share < 1 else crusts, crusts, share,
        step.actual_start + timedelta(hours=needs_h),
    )


def _last(brew: Brew, step: BrewStep, name: str) -> BrewCheck | None:
    """The newest check of this step that says anything of `name`."""
    return next(
        (one for one in reversed(brew.checks)
         if one.step_key == step.step_key and getattr(one, name) not in (None, False)),
        None,
    )


def _ferment(session: Session, brew: Brew, step: BrewStep, now: datetime) -> tuple[Progress, str | None]:
    """How far the ferment is, and what the baker's own reading says of it:
    "ready", "over", "early", or None when only the clock is speaking.

    The newest of the tastes and the pH readings speaks. "Still sweet"
    holds only until it has had time to change.
    """
    clock = _worked(session, brew, step, now)
    said = [one for one in (_last(brew, step, "taste"), _last(brew, step, "ph")) if one is not None]
    if not said:
        return clock, None
    check = max(said, key=lambda one: one.at)
    if check.taste:
        word = {"sweet": "early", "balanced": "ready", "sour": "over"}[check.taste]
    elif check.ph < words.PH_SHARP:
        word = "over"
    else:
        word = "ready" if check.ph <= words.PH_READY else "early"
    if word == "early":
        # Look again after another sixth of the ferment, two hours at least.
        again_h = max(2.0, _needs_h(brew, FERMENT) / 6 / _rate(clock.temp_c))
        ready_at = max(clock.ready_at, check.at + timedelta(hours=again_h))
        if now >= ready_at:
            return clock, None
        share = min(clock.share, words.READY_FROM - 0.05)
        return Progress(share, ready_at, clock.temp_c), word
    if word == "ready":
        share = min(max(clock.share, words.READY_FROM + 0.05), words.READY_TO - 0.05)
        return Progress(share, min(clock.ready_at, check.at), clock.temp_c), word
    return Progress(max(clock.share, words.READY_TO + 0.1), min(clock.ready_at, check.at), clock.temp_c), word


def retime(session: Session, brew: Brew, *, now: datetime) -> bool:
    """Move the running ferment's end, and every step after it, to where the
    temperature and the tasting now put it. True if anything moved."""
    step = _current(brew)
    if step is None or not step.is_running or step.step_key not in (DRYING, FERMENT, FIZZ):
        return False
    if step.step_key == DRYING and not brew.bread_g:
        return False
    if step.step_key == FERMENT:
        progress, _ = _ferment(session, brew, step, now)
    elif step.step_key == DRYING:
        progress = drying_of(brew, now=now)
    else:
        progress = _worked(session, brew, step, now)
        felt = _last(brew, step, "feel")
        if felt is not None and felt.feel != "soft":
            progress = Progress(1.0, min(progress.ready_at, felt.at), progress.temp_c)
    minutes = max(1, math.ceil((progress.ready_at - step.actual_start).total_seconds() / 60))
    if step.planned_min is not None and abs(minutes - step.planned_min) < RETIME_MIN:
        return False
    step.planned_min = minutes
    followalong.replan(session, brew, now=now)
    return True


# --- What the readings add up to ----------------------------------------------


@dataclass(frozen=True)
class Sugar:
    """What the vessel's lost weight says: gas out is sugar eaten."""

    lost_g: float
    eaten_g: float
    abv: float


def sugar_of(brew: Brew) -> Sugar | None:
    weighed = [one for one in brew.checks if one.weight_g and one.step_key == FERMENT]
    if len(weighed) < 2:
        return None
    lost = weighed[0].weight_g - weighed[-1].weight_g
    eaten = lost * words.SUGAR_PER_GAS
    # Gone up, or more than the sugar and the bread could give: it was not
    # the same vessel, or some was poured off.
    if lost < 0 or eaten > (brew.sugar_per_l + 40) * brew.volume_l:
        return None
    alcohol_ml = eaten * words.ALCOHOL_PER_SUGAR / words.ALCOHOL_G_ML
    return Sugar(lost, eaten, alcohol_ml / (brew.volume_l * 1000) * 100)


@dataclass(frozen=True)
class Zone:
    label: str
    tone: str  # "working", "ready" or "over"
    start: float  # 0..1 across the bar
    end: float


@dataclass(frozen=True)
class Dot:
    x: float
    check: BrewCheck


@dataclass(frozen=True)
class State:
    """How the brew is doing, in a word, a bar and the next thing to do."""

    key: str
    label: str
    tone: str = "working"
    todo: str = ""
    #: When the thing it is waiting for should come.
    ready_at: datetime | None = None
    ready_label: str = ""
    zones: tuple[Zone, ...] = ()
    x: float | None = None
    dots: tuple[Dot, ...] = ()
    temp_c: float | None = None
    sugar: Sugar | None = None
    ph: float | None = None
    #: 0 still to 4 lively, for the drawing.
    fizz: int = 0
    #: "crusts", "steep", "ferment" or "bottle", for the drawing.
    vessel: str = "steep"
    drying: Drying | None = None


def _bar(*parts: tuple[str, str, float]) -> tuple[Zone, ...]:
    """Zones from (label, tone, where it ends), ends rising to the scale."""
    scale_to, start, made = parts[-1][2], 0.0, []
    for label, tone, end in parts:
        made.append(Zone(label, tone, start / scale_to, end / scale_to))
        start = end
    return tuple(made)


def _at(share: float, scale_to: float) -> float:
    return min(max(share / scale_to, 0.0), 1.0)


_FERMENT_BAR = _bar(
    ("Fermenting", "working", words.READY_FROM), ("Bottle it", "ready", words.READY_TO),
    ("Going sour", "over", words.SCALE_TO),
)
_FIZZ_BAR = _bar(("Building fizz", "working", 0.85), ("Chill it", "ready", 1.2), ("Too long", "over", 1.6))
_DRY_BAR = _bar(("Drying", "working", 1.0), ("Crisp", "ready", 1.5))
_TOAST_BAR = _bar(("Toasting", "working", 0.8), ("Dark brown", "ready", 1.2), ("Burning", "over", 1.6))
_STEEP_BAR = _bar(("Steeping", "working", 0.9), ("Strain it", "ready", 1.5))
_CHILL_BAR = _bar(("Chilling", "working", 1.0), ("Drink it", "ready", 1.5))


def _clocked(step: BrewStep, now: datetime) -> float:
    if step.actual_start is None or not step.planned_min:
        return 0.0
    return ((step.actual_end or now) - step.actual_start).total_seconds() / 60 / step.planned_min


def _dots(brew, step, now, share, scale_to) -> tuple[Dot, ...]:
    """Every look taken, where it fell between the start and `share`, which
    is now: a taste that moved now has moved them with it."""
    gone = (now - step.actual_start).total_seconds() or 1
    return tuple(
        Dot(_at((one.at - step.actual_start).total_seconds() / gone * share, scale_to), one)
        for one in brew.checks
        if one.step_key == step.step_key and one.at >= step.actual_start
    )


def state_of(session: Session, brew: Brew, *, now: datetime) -> State:
    """Read the brew. Writes nothing."""
    if any(one.mould for one in brew.checks):
        return State("mould", "Throw it out", "over", "Mould has got into it.", vessel=_vessel(brew))
    if brew.status is BakeStatus.FAILED:
        return State("failed", "Failed", "over", vessel=_vessel(brew))
    step = _current(brew)
    if step is None or brew.status is BakeStatus.DONE:
        return _bottled(brew, now)

    key, running = step.step_key, step.is_running
    if key == FERMENT and running:
        return _fermenting(session, brew, step, now)
    if key == FIZZ and running:
        return _firming(session, brew, step, now)
    if key == CHILL and running:
        share = _clocked(step, now)
        ready = share >= 1
        return State(
            "ready" if ready else "chilling", "Ready to drink" if ready else "Chilling",
            "ready" if ready else "working", ready_at=step.planned_end, ready_label="Ready",
            zones=_CHILL_BAR, x=_at(share, 1.5), sugar=sugar_of(brew), vessel="bottle", fizz=1,
        )
    if key == DRYING and running:
        dry = drying_of(brew, now=now)
        share = dry.share if dry else _clocked(step, now)
        ready = share >= 1
        return State(
            "dried" if ready else "drying", "Dry enough" if ready else "Drying",
            "ready" if ready else "working", "See that a piece snaps." if ready else "",
            ready_at=dry.ready_at if dry else step.planned_end, ready_label="Dry",
            zones=_DRY_BAR, x=_at(share, 1.5), temp_c=brew.dry_temp_c, vessel="crusts", drying=dry,
        )
    if key == TOAST and running:
        share = _clocked(step, now)
        tone = "working" if share < 0.8 else "ready" if share < 1.2 else "over"
        return State(
            "toasting", {"working": "Toasting", "ready": "Look at them", "over": "Take them out"}[tone], tone,
            ready_at=step.planned_end, ready_label="Dark brown",
            zones=_TOAST_BAR, x=_at(share, 1.6), vessel="crusts",
        )
    if key == STEEP and running:
        share = _clocked(step, now)
        ready = share >= 0.9
        return State(
            "steeped" if ready else "steeping", "Ready to strain" if ready else "Steeping",
            "ready" if ready else "working", ready_at=step.planned_end, ready_label="Strain",
            zones=_STEEP_BAR, x=_at(share, 1.5), vessel="steep",
        )
    # Between two waits: the next thing to do is the state.
    began = brew.started_at is not None and any(one.actual_start for one in brew.stage_logs)
    return State(
        "doing" if began else "planned", step.name if began else "Not started",
        "ready" if began else "working", "" if began else step.name,
        ready_at=None if began else step.planned_start, ready_label="Starts",
        ph=_ph(brew), sugar=sugar_of(brew), vessel=_vessel(brew),
    )


def _vessel(brew: Brew) -> str:
    done = {one.step_key for one in brew.stage_logs if one.is_done}
    if "kvas_bottle" in done:
        return "bottle"
    if "kvas_strain" in done:
        return "ferment"
    pour = brew.step(POUR)
    return "crusts" if brew.style == "crusts" and pour and pour.actual_start is None else "steep"


def _ph(brew: Brew) -> float | None:
    return next((one.ph for one in reversed(brew.checks) if one.ph is not None), None)


def _fermenting(session: Session, brew: Brew, step: BrewStep, now: datetime) -> State:
    progress, said = _ferment(session, brew, step, now)
    seen = _last(brew, step, "bubbles")
    ph = _ph(brew)
    share = progress.share
    if share >= words.READY_TO:
        key, label, tone, todo = "over", "Going sour", "over", "Bottle it now and chill it."
    elif share >= words.READY_FROM:
        key, label, tone = "bottle", "Ready to bottle", "ready"
        todo = "" if said == "ready" else "Taste it first."
        if ph is not None and ph > words.PH_KEEPS:
            todo = f"At pH {ph:g} it is not sour enough to keep: chill it and drink it soon."
    else:
        key, label, tone, todo = "fermenting", "Fermenting", "working", ""
        if share < 0.12:
            key, label = "waking", "Just started"
        elif share > 0.4 and seen is not None and seen.bubbles is BubbleLevel.NONE:
            key, label, tone = "stuck", "No bubbles yet", "over"
            todo = "Move it somewhere warmer, or add a pinch of yeast."
    rate = {"waking": 1, "stuck": 0, "over": 1}.get(key, 3)
    return State(
        key, label, tone, todo, ready_at=progress.ready_at, ready_label="Bottle",
        zones=_FERMENT_BAR, x=_at(share, words.SCALE_TO), dots=_dots(brew, step, now, share, words.SCALE_TO),
        temp_c=progress.temp_c, sugar=sugar_of(brew), ph=ph,
        fizz=seen.bubbles.rank if seen is not None else rate, vessel="ferment",
    )


def _firming(session: Session, brew: Brew, step: BrewStep, now: datetime) -> State:
    progress = _worked(session, brew, step, now)
    felt = _last(brew, step, "feel")
    share = progress.share
    if felt is not None and felt.feel != "soft":
        share = max(share, 1.25 if felt.feel == "hard" else 0.9)
    over, ready = share >= 1.2, share >= 0.85
    return State(
        "over" if over else "chill" if ready else "firming",
        "Chill it now" if over else "Ready to chill" if ready else "Building fizz",
        "over" if over else "ready" if ready else "working",
        "A warm bottle can burst." if over else "",
        ready_at=progress.ready_at, ready_label="Chill",
        zones=_FIZZ_BAR, x=_at(share, 1.6), dots=_dots(brew, step, now, share, 1.6),
        temp_c=progress.temp_c, sugar=sugar_of(brew), ph=_ph(brew), fizz=3 if ready else 2, vessel="bottle",
    )


def _bottled(brew: Brew, now: datetime) -> State:
    chill = brew.step(CHILL)
    cold = chill.actual_end if chill else None
    best_by = cold + timedelta(days=words.KEEPS_DAYS) if cold else None
    past = best_by is not None and now > best_by
    if brew.status is BakeStatus.DONE:
        return State("done", "Done", "ready", ready_at=None if past else best_by, ready_label="Best by",
                     sugar=sugar_of(brew), ph=_ph(brew), vessel="bottle", fizz=1)
    return State(
        "past" if past else "ready", "Past its best" if past else "Ready to drink",
        "over" if past else "ready", ready_at=best_by, ready_label="Best by",
        sugar=sugar_of(brew), ph=_ph(brew), vessel="bottle", fizz=0 if past else 1,
    )


# --- Alerts -------------------------------------------------------------------


def due_moments(step: BrewStep) -> tuple[datetime, ...]:
    """A bake step's moments, and the end of the chill: it can be drunk."""
    moments = followalong.stage_due_moments(step)
    if step.step_key == CHILL and not step.is_done and step.planned_end is not None:
        return (step.planned_end,)
    return moments


def headline(alert: Alert) -> str:
    step = alert.brew_step
    if step is None:
        return "Kvas"
    if step.step_key == CHILL:
        return "The kvas is ready to drink"
    if step.step_key == FIZZ:
        return "Put the kvas in the fridge"
    return step.name


def reconcile_alerts(session: Session, now: datetime, result) -> None:
    """Make the alert table match what the live brews' steps want. As
    `alerts._reconcile_moments` does for a bake, and as idempotent."""
    grace = now - timedelta(hours=followalong.STAGE_GRACE_H)
    for brew in live_brews(session):
        # The box is read all night with nobody checking. Once the end has
        # come it has been said, and only the baker moves it again.
        current = _current(brew)
        if brew.in_box and current is not None and current.planned_end and current.planned_end > now:
            retime(session, brew, now=now)
        for step in brew.stage_logs:
            wanted = {moment for moment in due_moments(step) if moment >= grace}
            known = {
                alert.due_at: alert
                for alert in session.scalars(select(Alert).where(Alert.brew_step_id == step.id))
            }
            for due, alert in known.items():
                if alert.is_pending and due not in wanted:
                    session.delete(alert)
                    result.dropped += 1
            for due in sorted(wanted):
                alert = known.get(due)
                if alert is None:
                    alert = Alert(brew_step_id=step.id, kind=AlertKind.BREW_DUE, due_at=due)
                    session.add(alert)
                    session.flush()
                    result.created.append(alert)
                if alert.is_pending and now >= alert.effective_due_at:
                    alert.fired_at = now
                    result.fired.append(alert)


def acknowledge_alerts(session: Session, steps: Sequence[BrewStep], now: datetime) -> None:
    ids = [step.id for step in steps]
    for alert in session.scalars(select(Alert).where(
        Alert.brew_step_id.in_(ids), Alert.acknowledged_at.is_(None), Alert.fired_at.is_not(None)
    )):
        alert.acknowledged_at = now
    session.flush()
