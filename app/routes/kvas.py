"""Kvas pages: the shelf, planning a brew, following one, and its result."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.data import kvas as words
from app.models.brew import Brew, BrewCheck
from app.models.enums import BubbleLevel, PhotoOwner
from app.models.jar import Jar
from app.routes import followed
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import alerts as alert_service
from app.services import kvas
from app.services import bakes as bake_service
from app.services import box as box_service
from app.services import jars as jar_service
from app.services import measures
from app.services import photos as photo_service
from app.services import settings_store
from app.services.ferment import scale_reading
from app.services.units import temp_in, temp_to_celsius
from app.templates_env import render

router = APIRouter(prefix="/kvas")

Ctx = Annotated[ViewContext, Depends(get_view_context)]


def _back(brew: Brew) -> RedirectResponse:
    return RedirectResponse(f"/kvas/{brew.id}", status_code=303)


def _load(ctx: ViewContext, brew_id: int) -> Brew:
    brew = kvas.get_brew(ctx.session, brew_id)
    if brew is None:
        raise HTTPException(status_code=404, detail="No such brew")
    return brew


# --- The shelf ----------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
def shelf(request: Request, ctx: Ctx) -> HTMLResponse:
    brews = kvas.list_brews(ctx.session)
    covers = photo_service.photos_by_owner(ctx.session, PhotoOwner.BREW, [one.id for one in brews])
    cards = [
        {"brew": brew, "state": kvas.state_of(ctx.session, brew, now=ctx.now),
         "cover": (covers.get(brew.id) or [None])[0]}
        for brew in brews
    ]
    return render(request=request, ctx=ctx, name="kvas/index.html", context={
        "title": "Kvas",
        "live_cards": [one for one in cards if not one["brew"].status.is_finished],
        "past_cards": [one for one in cards if one["brew"].status.is_finished],
    })


# --- Planning one -------------------------------------------------------------


#: More malt than this alongside crusts is a slip of the hand.
MOST_MALT_G = 5_000


def _read_mix(ctx: ViewContext, params) -> tuple[kvas.Mix, dict, list[str]]:
    """The planner's fields over the usual values. Anything unreadable falls
    back and says so, as the bake planner's do."""
    again = params.get("again") or ""
    earlier = kvas.get_brew(ctx.session, int(again)) if again.isdigit() else None
    fields = followed.Fields(ctx, params, earlier)
    notes, pick, number, weight = fields.notes, fields.pick, fields.number, fields.weight

    style = pick("style", words.STYLES, "crusts")
    culture = pick("culture", words.CULTURES, "yeast")
    usual_style, usual_culture = words.STYLES[style], words.CULTURES[culture]
    # A ratio typed for crusts means nothing for malt: a changed choice goes
    # back to that choice's own figures.
    same_style = fields.same("style", style)
    same_culture = fields.same("culture", culture)

    def ratio(name: str, usual: float, keep: bool, high: float) -> float:
        if earlier is not None and name not in params:
            usual = getattr(earlier, name)
        return fields.ratio(name, usual, 0.0, high) if keep else usual

    grist = ratio("grist_per_l", usual_style.grist_g, same_style, 400) or usual_style.grist_g
    # Three litres to begin with, or as near as a gallon jar says it.
    usual_l = 0.75 * measures.litres_in(ctx.volume_unit) if ctx.volume_unit == measures.GALLON else 3.0
    litres = fields.volume("litres", earlier.litres if earlier else usual_l, kvas.MIN_L, kvas.MAX_L)
    # Typing the litres after the crusts means the litres.
    same_litres = fields.same("litres", params.get("litres"))
    fresh = style == "crusts" and (
        params["crusts"] == "fresh" if "crusts" in params else bool(earlier and earlier.bread_g)
    )
    same_crusts = fields.same("crusts", "fresh" if fresh else "dried")
    have = weight("have", None, 50_000) if same_style and same_litres and same_crusts else None
    if have:
        crusts = have * words.DRY_YIELD if fresh else have
        litres = min(max(crusts / grist, kvas.MIN_L), kvas.MAX_L)
    malt_g = None
    if style == "crusts":
        # An emptied field is none; one that was not on the form is the
        # earlier brew's.
        usual_malt = earlier.malt_g if earlier and "malt" not in params else None
        malt_g = weight("malt", usual_malt, MOST_MALT_G) or None
    dry_at = number("dry_temp", None, 0, 400) if fresh else None
    dry_c = (earlier.dry_temp_c if earlier else None) or words.DRY_AT_C
    if dry_at is not None:
        dry_c = min(max(temp_to_celsius(dry_at, ctx.temp_unit), 40.0), 110.0)

    usual_temp = earlier.temp_c if earlier else settings_store.default_ferment_temp_c(ctx.session)
    typed = number("temp", None, 0, 120)
    temp_c = usual_temp if typed is None else min(max(temp_to_celsius(typed, ctx.temp_unit), 5.0), 40.0)

    raw_jar = params.get("jar") or (str(earlier.jar_id or "") if earlier else "")
    jar = ctx.session.get(Jar, int(raw_jar)) if culture == "starter" and raw_jar.isdigit() else None
    in_box = params.get("in_box") == "1" if "style" in params else bool(earlier and earlier.in_box)
    mix = kvas.Mix(
        style=style, culture=culture,
        sourness=pick("sourness", words.SOURNESS, "medium"),
        litres=litres, grist_per_l=grist,
        sugar_per_l=ratio("sugar_per_l", usual_style.sugar_g, same_style, 200),
        culture_per_l=ratio("culture_per_l", usual_culture.per_l, same_culture, 200),
        temp_c=temp_c, in_box=in_box, jar_id=jar.id if jar else None,
        bread_g=(have or kvas.bread_for(grist * litres)) if fresh else None,
        dry_temp_c=dry_c if fresh else None,
        malt_g=malt_g,
    )
    return mix, {"have": params.get("have") if have else ""}, notes


def _plan_context(ctx: ViewContext, params) -> dict:
    mix, typed, notes = _read_mix(ctx, params)
    return {
        **followed.plan_context(ctx, params, kvas.specs(mix), notes),
        "title": "Plan a brew", "planner_url": "/kvas", "weigh_part": "kvas/weigh.html",
        "start_label": "Start this brew",
        "mix": mix, "have": typed["have"], "words": words, "lines": kvas.lines(mix),
        "temp_display": round(temp_in(mix.temp_c, ctx.temp_unit)),
        "dry_display": round(temp_in(mix.dry_temp_c or words.DRY_AT_C, ctx.temp_unit)),
        "jars": jar_service.list_jars(ctx.session),
        "box": box_service.seen(ctx.session),
    }


@router.get("/new", response_class=HTMLResponse)
def plan_page(request: Request, ctx: Ctx) -> HTMLResponse:
    return render(request=request, ctx=ctx, name="kvas/plan.html",
                  context=_plan_context(ctx, dict(request.query_params)))


@router.get("/new/form", response_class=HTMLResponse)
def plan_part(request: Request, ctx: Ctx) -> HTMLResponse:
    """The whole planner again, as a field changes: one choice can move the
    ratios, the litres and the times together."""
    return render(request=request, ctx=ctx, name="kvas/planner.html",
                  context=_plan_context(ctx, dict(request.query_params)))


@router.get("/new/steps", response_class=HTMLResponse)
def plan_steps(request: Request, ctx: Ctx) -> HTMLResponse:
    """Just the answer, for the slider, and the time it moved the start to."""
    return render(request=request, ctx=ctx, name="partials/batch/plan_result.html",
                  context={**_plan_context(ctx, dict(request.query_params)), "swap_at": True})


@router.post("/start")
async def start(request: Request, ctx: Ctx):
    params = {key: str(value) for key, value in (await request.form()).items()}
    params.pop("offset", None)
    mix, _, notes = _read_mix(ctx, params)
    _, made, _ = followed.on_the_clock(ctx, params, kvas.specs(mix), notes)
    brew = kvas.start_from_plan(ctx.session, mix, made, now=ctx.now)
    alert_service.reconcile(ctx.session, ctx.now)
    # Nobody needs telling to begin what they have just begun.
    kvas.acknowledge_alerts(ctx.session, brew.stage_logs, ctx.now)
    ctx.session.commit()
    return _back(brew)


# --- One brew -----------------------------------------------------------------


def _checks_open(brew: Brew, step) -> dict[str, bool]:
    """Which readings mean anything at the step in hand."""
    key = step.step_key if step is not None and step.is_running else None
    if key == kvas.DRYING:
        return {"bread": True}
    ferment, fizz = key == kvas.FERMENT, key == kvas.FIZZ
    # Once fermented it can be tasted at any moment, also between two steps.
    # After the last step the result asks.
    fermented = brew.step(kvas.FERMENT)
    tasted = (
        fermented is not None and fermented.is_done
        and any(not one.is_done for one in brew.stage_logs)
    )
    return {
        "taste": ferment, "bubbles": ferment, "ph": ferment, "weight": ferment,
        "feel": fizz, "temp": ferment or fizz, "verdict": tasted,
    } if ferment or fizz or tasted else {}


@router.get("/{brew_id}", response_class=HTMLResponse)
def brew_page(request: Request, ctx: Ctx, brew_id: int) -> HTMLResponse:
    brew = _load(ctx, brew_id)
    carried = kvas.carried_by(brew)
    joined = carried is not brew
    days = followed.drawn(ctx, brew, only_done=joined)
    view = days["now_view"]
    state = kvas.state_of(ctx.session, brew, now=ctx.now)
    straining = next((one for one in brew.stage_logs if one.step_key == "kvas_strain"), None)
    ferment = brew.step(kvas.FERMENT)
    drying, pour = brew.step(kvas.DRYING), brew.step(kvas.POUR)
    before_water = (
        brew.style == "crusts" and not brew.status.is_finished
        and pour is not None and pour.actual_start is None
    )
    is_drying = bool(view.running and view.running.step_key == kvas.DRYING)
    return render(request=request, ctx=ctx, name="kvas/brew.html", context={
        **days,
        "title": brew.label, "brew": brew, "words": words,
        "step_base": f"/kvas/{brew.id}", "thing": "brew",
        "state": state, "lines": kvas.lines(brew),
        "panel": followed.panel(
            ctx, carried, kvas.state_of(ctx.session, carried, now=ctx.now) if joined else state,
            section="/kvas", back=f"/kvas/{brew.id}" if joined else "",
        ),
        "sheet_steps": [one for one in brew.stage_logs if one.actual_start] if joined else brew.stage_logs,
        # What it can be poured into: any other brew under way, and the one
        # it went into, whatever that is doing now.
        "pour_choices": [
            one for one in kvas.live_brews(ctx.session) if one.id not in (brew.id, brew.joined_id)
        ] + ([brew.joined] if joined else []),
        "photos": photo_service.list_for(ctx.session, PhotoOwner.BREW, brew.id),
        "asks": {} if brew.status.is_finished else _checks_open(brew, view.running),
        "on_scale": scale_reading(ctx.session, ctx.now, least=20 if is_drying else 200),
        # Fresh bread can still be said until it is dry and toasted, and the
        # crusts weighed until the water goes on.
        "ask_bread": before_water and not (drying and drying.is_done)
        and not (brew.step(kvas.TOAST) and brew.step(kvas.TOAST).is_done),
        # Malt can go in as long as it all still steeps.
        "ask_malt": _malt_can_go_in(brew),
        "ask_crusts": before_water and (drying is None or drying.is_done),
        "has_drying": drying is not None,
        "bread_g": brew.bread_g or kvas.bread_for(brew.grist_per_l * brew.litres),
        "dry_display": round(temp_in(brew.dry_temp_c or words.DRY_AT_C, ctx.temp_unit)),
        "now_input": f.utc_to_local_input(ctx.now, ctx.tz),
        "bubbles": list(BubbleLevel),
        "ask_litres": (
            not brew.status.is_finished and straining is not None and ferment is not None
            and (straining.actual_start is not None) and ferment.actual_start is None
        ),
    })


followed.add_step_routes(router, load=_load, acknowledge=kvas.acknowledge_alerts)


@router.post("/{brew_id}/pour")
def pour(ctx: Ctx, brew_id: int, into: Annotated[str, Form()] = ""):
    """It was poured into another brew, which is followed for both; or, with
    nothing picked, it was not."""
    brew = _load(ctx, brew_id)
    try:
        kvas.pour_into(ctx.session, brew, _load(ctx, int(into)) if into else None, now=ctx.now)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _back(brew)


@router.post("/{brew_id}/strained")
def strained(ctx: Ctx, brew_id: int, litres: Annotated[str, Form()] = ""):
    """What came through the strainer: the sugar and the culture follow it."""
    brew = _load(ctx, brew_id)
    try:
        value = measures.volume_from(litres, ctx.volume_unit, kept=brew.strained_l)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if value is not None and not kvas.MIN_L <= value <= kvas.MAX_L:
        raise HTTPException(status_code=400, detail="That is not a volume a brew can have")
    brew.strained_l = value
    kvas.write_uses(ctx.session, brew)
    ctx.session.commit()
    return _back(brew)


def _malt_can_go_in(brew: Brew) -> bool:
    strain = brew.step("kvas_strain")
    return (
        brew.style == "crusts" and not brew.status.is_finished
        and strain is not None and strain.actual_start is None
    )


@router.post("/{brew_id}/malt")
def malt(ctx: Ctx, brew_id: int, grams: Annotated[str, Form()] = ""):
    """Rye malt steeped along with the crusts."""
    brew = _load(ctx, brew_id)
    if not _malt_can_go_in(brew):
        raise HTTPException(status_code=409, detail="This brew is past steeping")
    try:
        weight = f.opt_weight(grams, ctx.weight_unit, field="Rye malt") or 0.0
        if not 0 <= weight <= MOST_MALT_G:
            raise ValueError("That is not an amount of malt for a brew.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    kvas.set_malt(ctx.session, brew, weight)
    ctx.session.commit()
    return _back(brew)


def _before_water(brew: Brew) -> None:
    pour = brew.step(kvas.POUR)
    if brew.style != "crusts" or pour is None or pour.actual_start is not None:
        raise HTTPException(status_code=409, detail="The water is already on this brew's crusts")


@router.post("/{brew_id}/bread")
def bread(
    ctx: Ctx, brew_id: int, grams: Annotated[str, Form()] = "",
    temp: Annotated[str, Form()] = "", since: Annotated[str, Form()] = "",
):
    """The fresh bread that went in to dry."""
    brew = _load(ctx, brew_id)
    _before_water(brew)
    if any(one.step_key in (kvas.DRYING, kvas.TOAST) and one.is_done for one in brew.stage_logs):
        raise HTTPException(status_code=409, detail="The crusts are dry already: weigh them instead")
    try:
        weight = f.opt_weight(grams, ctx.weight_unit, field="Fresh bread")
        if weight is None or not 20 <= weight <= 50_000:
            raise ValueError("Say how much fresh bread went in.")
        temp_c = temp_to_celsius(f.opt_float(temp, field="Temperature"), ctx.temp_unit)
        if temp_c is None:
            temp_c = brew.dry_temp_c or words.DRY_AT_C
        if not 30 <= temp_c <= 120:
            raise ValueError("Bread is dried between 30 and 120 °C (86 and 248 °F).")
        begun = min(f.local_to_utc(since, ctx.tz, default=ctx.now) if since else ctx.now, ctx.now)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    kvas.set_bread(ctx.session, brew, weight, temp_c=temp_c, since=begun, now=ctx.now)
    alert_service.reconcile(ctx.session, ctx.now)
    kvas.acknowledge_alerts(ctx.session, brew.stage_logs, ctx.now)
    ctx.session.commit()
    return _back(brew)


@router.post("/{brew_id}/crusts")
def crusts(ctx: Ctx, brew_id: int, grams: Annotated[str, Form()] = ""):
    """What the crusts weigh: the litres follow."""
    brew = _load(ctx, brew_id)
    _before_water(brew)
    try:
        weight = f.opt_weight(grams, ctx.weight_unit, field="Crusts")
        if weight is None:
            raise ValueError("Say what the crusts weigh.")
        kvas.set_crusts(ctx.session, brew, weight)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    ctx.session.commit()
    return _back(brew)


def _judge(brew: Brew, rating: str, taste: str, fizz: str) -> None:
    brew.rating = int(rating) if rating in ("1", "2", "3", "4", "5") else None
    brew.taste = (f.opt_str(taste) or "")[:120] or None
    brew.fizz = (f.opt_str(fizz) or "")[:120] or None


@router.post("/{brew_id}/checks")
def check(
    ctx: Ctx, brew_id: int,
    temp: Annotated[str, Form()] = "", ph: Annotated[str, Form()] = "",
    weight: Annotated[str, Form()] = "", taste: Annotated[str, Form()] = "",
    feel: Annotated[str, Form()] = "", bubbles: Annotated[str, Form()] = "",
    mould: Annotated[str | None, Form()] = None, verdict: Annotated[str, Form()] = "",
    rating: Annotated[str, Form()] = "", tasted: Annotated[str, Form()] = "",
    fizz: Annotated[str, Form()] = "",
):
    brew = _load(ctx, brew_id)
    try:
        acid = f.opt_float(ph, field="pH")
        if acid is not None and not 2 <= acid <= 8:
            raise ValueError("pH of kvas is between 2 and 8.")
        temp_c = temp_to_celsius(f.opt_float(temp, field="Temperature"), ctx.temp_unit)
        if temp_c is not None and not 0 <= temp_c <= 60:
            raise ValueError("That temperature is not one kvas can be at.")
        grams = f.opt_weight(weight, ctx.weight_unit, field="Weight")
        if grams is not None and grams <= 0:
            raise ValueError("A weight is more than nothing.")
        read = dict(
            temp_c=temp_c, ph=acid, weight_g=grams,
            taste=taste if taste in words.TASTES else None,
            feel=feel if feel in words.FEELS else None,
            bubbles=BubbleLevel(bubbles) if bubbles else None,
            mould=f.checkbox(mould),
        )
        # The result's own fields, said early: the brew goes on.
        if verdict:
            _judge(brew, rating, tasted, fizz)
        if not verdict or any(value is not None and value is not False for value in read.values()):
            kvas.add_check(ctx.session, brew, now=ctx.now, **read)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    # Looking at it is an answer to the alert that asked for a look.
    kvas.acknowledge_alerts(ctx.session, brew.stage_logs, ctx.now)
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _back(brew)


@router.post("/{brew_id}/checks/{check_id}/undo")
def undo_check(ctx: Ctx, brew_id: int, check_id: int):
    brew = _load(ctx, brew_id)
    found = ctx.session.get(BrewCheck, check_id)
    if found is None or found.brew_id != brew.id:
        raise HTTPException(status_code=404, detail="No such check on this brew")
    brew.checks.remove(found)
    ctx.session.flush()
    kvas.retime(ctx.session, brew, now=ctx.now)
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _back(brew)


# --- The result ---------------------------------------------------------------


@router.get("/{brew_id}/result", response_class=HTMLResponse)
def result_form(request: Request, ctx: Ctx, brew_id: int) -> HTMLResponse:
    brew = _load(ctx, brew_id)
    return render(request=request, ctx=ctx, name="kvas/result.html",
                  context={"title": "How was the kvas?", "brew": brew, "words": words})


@router.post("/{brew_id}/result")
def save_result(
    ctx: Ctx, brew_id: int,
    rating: Annotated[str, Form()] = "", taste: Annotated[str, Form()] = "",
    fizz: Annotated[str, Form()] = "", next_time: Annotated[str, Form()] = "",
):
    """Written up is finished: the verdict is the last thing a brew needs."""
    brew = _load(ctx, brew_id)
    _judge(brew, rating, taste, fizz)
    brew.next_time = f.opt_str(next_time)
    if not brew.status.is_finished:
        bake_service.finish_bake(ctx.session, brew, ctx.now)
        kvas.acknowledge_alerts(ctx.session, brew.stage_logs, ctx.now)
    ctx.session.commit()
    return _back(brew)
