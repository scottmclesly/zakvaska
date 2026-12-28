"""Cheese pages: the shelf, planning a batch of cheese or kefir, following
one, and its result. Laid out as the kvas pages are."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.data import cheese as words
from app.models.cheese import Cheese, CheeseCheck
from app.models.enums import PhotoOwner
from app.routes import followed
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import alerts as alert_service
from app.services import bakes as bake_service
from app.services import box as box_service
from app.services import cheese as cheese_service
from app.services import cheese_recipes as recipe_service
from app.services import measures
from app.services import photos as photo_service
from app.services import settings_store
from app.services.ferment import scale_reading
from app.services.units import temp_in, temp_to_celsius
from app.templates_env import render

router = APIRouter(prefix="/cheese")

Ctx = Annotated[ViewContext, Depends(get_view_context)]


def _back(cheese: Cheese) -> RedirectResponse:
    return RedirectResponse(f"/cheese/{cheese.id}", status_code=303)


def _load(ctx: ViewContext, cheese_id: int) -> Cheese:
    cheese = cheese_service.get_cheese(ctx.session, cheese_id)
    if cheese is None:
        raise HTTPException(status_code=404, detail="No such cheese")
    return cheese


# --- The shelf ----------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
def shelf(request: Request, ctx: Ctx) -> HTMLResponse:
    found = cheese_service.list_cheeses(ctx.session)
    covers = photo_service.photos_by_owner(ctx.session, PhotoOwner.CHEESE, [one.id for one in found])
    cards = [
        {"cheese": one, "state": cheese_service.state_of(ctx.session, one, now=ctx.now),
         "cover": (covers.get(one.id) or [None])[0]}
        for one in found
    ]
    return render(request=request, ctx=ctx, name="cheese/index.html", context={
        "title": "Cheese",
        "types": recipe_service.cards(ctx.session, recipe_service.list_recipes(ctx.session)),
        "live_cards": [one for one in cards if not one["cheese"].status.is_finished],
        "past_cards": [one for one in cards if one["cheese"].status.is_finished],
    })


# --- Planning one -------------------------------------------------------------


#: The choices of `pressed`: how the curd ends up.
LOOSE, PRESSED = "0", "1"


def read_mix(ctx: ViewContext, params, base=None) -> tuple[cheese_service.Mix, list[str]]:
    """The planner's fields over `base` (a batch or a recipe's version), or
    over the usual values. The recipe form reads its own with this too."""
    fields = followed.Fields(ctx, params, base)
    kind = fields.pick("kind", words.KINDS, words.CHEESE)
    choices = cheese_service.coagulants_for(kind)
    asked = params.get("coagulant") or params.get("culture") or (base.coagulant if base and base.kind == kind else None)
    coagulant = asked if asked in choices else "grains" if kind == words.KEFIR else "kefir"
    method = choices[coagulant].method
    usual_of = words.METHODS[method]
    # What was typed for another coagulant means nothing for this one, and a
    # base made another way has nothing to say about it either.
    before = params.get("was_coagulant") or coagulant
    held = fields.same("kind", kind) and before in choices and choices[before].method == method
    mine = base if base is not None and base.kind == kind and base.method == method else None

    def usual(name: str, otherwise=None):
        """What an empty field means: the base's while the form has not said
        anything, else the usual."""
        return getattr(mine, name) if mine is not None and name not in params else otherwise

    culture = coagulant if method == words.SOUR else words.NONE
    acid = coagulant if method == words.ACID else None
    if method == words.RENNET:
        culture = params.get("culture") or (mine.culture if mine else words.NONE)
        culture = culture if culture in ("kefir", "buttermilk") else words.NONE
        acid = params.get("acid") or (mine.acid if mine else None)
        acid = acid if acid in words.ACIDS else None

    culture_per_l = acid_per_l = 0.0
    if culture != words.NONE:
        own = words.CULTURE_WITH_RENNET if method == words.RENNET else words.CULTURES[culture].per_l[kind]
        if mine is not None and mine.culture == culture:
            own = mine.culture_per_l
        same = held and fields.same("culture", culture)
        culture_per_l = (fields.dose("culture_per_l", own, words.CULTURES[culture].name, 1000) if same else own) or own
    if acid:
        said = words.ACIDS[acid]
        own = said.with_rennet if method == words.RENNET else said.alone
        if mine is not None and mine.acid == acid:
            own = mine.acid_per_l or own
        same = held and fields.same("acid", acid)
        acid_per_l = (fields.dose("acid_per_l", own, said.name, 300) if same else own) or own

    def hours(name: str, usually: float, low: float, high: float) -> float | None:
        return fields.hours(name, usually, usual(name), low, high) if held else usual(name)

    def temp(name: str, otherwise: float, low: float, high: float) -> float:
        start = getattr(mine, name if name != "temp" else "temp_c", None) or otherwise
        return fields.temp(name, start, low, high) if held else start

    gallons = ctx.volume_unit == measures.GALLON
    batch_l = (
        measures.LITRES_PER_WORD["gal" if kind == words.CHEESE else "qt"] if gallons else words.KINDS[kind].litres
    )
    usual_l = base.litres if base is not None and base.kind == kind and "litres" not in params else batch_l
    low_c, high_c = {words.SOUR: (5.0, 45.0), words.RENNET: (15.0, 60.0), words.ACID: (60.0, 99.0)}[method]
    in_box = params.get("in_box") == "1" if "kind" in params else bool(getattr(base, "in_box", False))
    milk = params.get("milk") or (base.milk if base else None)
    quick = method != words.SOUR
    common = {
        "kind": kind, "culture": culture, "culture_per_l": culture_per_l,
        "milk": milk if milk in words.MILKS else "whole",
        "litres": fields.volume("litres", usual_l, cheese_service.MIN_L, cheese_service.MAX_L)
        if fields.same("kind", kind) else usual_l,
        "vessel_l": fields.volume(
            "vessel_l", getattr(base, "vessel_l", None) if "vessel_l" not in params else None, 0.1, 200),
        "temp_c": temp("temp", usual_of.temp_c, low_c, high_c),
        "in_box": in_box and not quick,
    }
    common["set_h"] = hours(
        "set_h", cheese_service.usual_set_h(cheese_service.Mix(**common, rennet=method == words.RENNET, acid=acid)),
        0.02 if quick else 1, 6 if quick else 120)
    common["keeps_days"] = getattr(mine, "keeps_days", None)
    if "keeps_days" in params:
        days = fields.number("keeps_days", None, 1, 365)
        common["keeps_days"] = round(days) if days else None
    if kind == words.KEFIR:
        return cheese_service.Mix(**common), fields.notes

    warmed = params["warm"] == "1" if "warm" in params else bool(mine and mine.warm_c)
    ends = params.get("pressed")
    if ends not in (LOOSE, PRESSED, *words.FINISHES):
        ends = (mine.finish or (PRESSED if mine.pressed else LOOSE)) if mine else LOOSE
    # Only a curd set with rennet stretches, and only a soured one is creamed.
    if ends == "stretch" and method != words.RENNET or ends == "cream" and method != words.SOUR:
        ends = LOOSE
    pressed, finish = ends == PRESSED, ends if ends in words.FINISHES else None
    warmed = warmed and method != words.ACID and finish != "stretch"

    # A stretched cheese has no curd to weigh: its salt goes by the milk.
    by_milk = finish == "stretch" or bool(mine and mine.salt_per_l)
    salt_pct, salt_per_l = 0.0, None
    if by_milk:
        own = (mine.salt_per_l if mine else None) or words.SALT_PER_L
        salt_per_l = (fields.dose("salt_per_l", own, "Salt", 60) if held else own) or None
    else:
        salt_pct = (mine.salt_pct if mine else 0.0) if mine and "salt_pct" not in params \
            else cheese_service.usual_salt(pressed)
        if held and fields.same("pressed", ends):
            salt_pct = fields.number("salt_pct", salt_pct, 0, words.SALT_MOST)
    cream = None
    if finish == "cream":
        own = (mine.cream_per_l if mine else None) or words.CREAM_PER_L
        cream = (fields.dose("cream_per_l", own, "Light cream", 500) if held else own) or own
    warm_min = cool_min = hold = None
    if warmed:
        spent = hours("warm_min", usual_of.warm_min / 60, 0.05, 6) if "warm_min" in params else None
        warm_min = round(spent * 60) if spent else mine.warm_min if mine else None
        # Empty is "not cooled": said, once the form has the field at all.
        spent = hours("cool_min", words.COOL_MIN / 60, 0.05, 24) if "cool_min" in params else None
        cool_min = round(spent * 60) if spent else None if "cool_min" in params else mine.cool_min if mine else None
    if method == words.ACID:
        spent = fields.hours("hold_min", 0.5, None, 0, 3) if held and "hold_min" in params else None
        hold = round(spent * 60) if spent else None if "hold_min" in params else mine.hold_min if mine else None
    return cheese_service.Mix(
        **common,
        rennet=method == words.RENNET, acid=acid, acid_per_l=acid_per_l or None,
        tablet_l=fields.volume("tablet_l", cheese_service.tablet_sets(ctx.session, ctx.volume_unit), 0.5, 1000)
        if method == words.RENNET else None,
        add_c=temp("add_c", 31.0, 15.0, 45.0) if finish == "stretch" else None,
        hold_min=hold,
        warm_c=temp("warm_c", usual_of.warm_c, 30.0, 65.0) if warmed else None, warm_min=warm_min, cool_min=cool_min,
        drain_h=hours("drain_h", usual_of.drain_h, 0.05, 96) if finish != "stretch" else None,
        pressed=pressed, press_h=hours("press_h", words.PRESS_H, 0.25, 96) if pressed else None,
        finish=finish, cream_per_l=cream, salt_pct=salt_pct, salt_per_l=salt_per_l,
        flavour=(f.opt_str(params.get("flavour")) or usual("flavour", "") or "")[:120] or None,
    ), fields.notes


def field_context(ctx: ViewContext, mix: cheese_service.Mix) -> dict:
    """What `cheese/fields.html` is drawn from."""
    usual = words.METHODS[mix.method]
    return {
        "mix": mix, "words": words, "coagulants": cheese_service.coagulants_for(mix.kind),
        "ends": mix.finish or (PRESSED if mix.pressed else LOOSE),
        "usual_set_h": cheese_service.usual_set_h(mix), "usual_method": usual,
        "dose_unit": measures.dose_unit(ctx.weight_unit, ctx.volume_unit),
        "dose": lambda per_l, of: followed.dose_text(per_l, ctx, of),
        "shown_temp": lambda celsius: round(temp_in(celsius, ctx.temp_unit)),
    }


def _made_from(ctx: ViewContext, params):
    """What the planner starts from: (an earlier batch, a recipe's version)."""
    def number(name: str) -> int | None:
        raw = params.get(name) or ""
        return int(raw) if raw.isdigit() else None

    earlier = cheese_service.get_cheese(ctx.session, number("again")) if number("again") else None
    if earlier is not None:
        return earlier, earlier.recipe_version
    if number("version"):
        return None, recipe_service.get_version(ctx.session, number("version"))
    recipe = recipe_service.get_recipe(ctx.session, number("recipe")) if number("recipe") else None
    return None, recipe.latest if recipe else None


def _read_plan(ctx: ViewContext, params):
    earlier, version = _made_from(ctx, params)
    mix, notes = read_mix(ctx, params, earlier or version)
    # A kefir is not a batch of the cheese it was a moment ago.
    if version is not None and version.kind != mix.kind:
        version = None
    return mix, notes, earlier, version


def _plan_context(ctx: ViewContext, params) -> dict:
    mix, notes, earlier, version = _read_plan(ctx, params)
    return {
        **followed.plan_context(ctx, params, cheese_service.specs(mix), notes),
        **field_context(ctx, mix),
        "title": version.recipe.name if version else "Make cheese or kefir",
        "planner_url": "/cheese", "weigh_part": "cheese/weigh.html",
        "start_label": "Start this kefir" if mix.kind == words.KEFIR else "Start this cheese",
        "lines": cheese_service.lines(mix), "vessels": cheese_service.vessels(mix),
        "earlier": earlier, "version": version,
        "tablet_known": settings_store.get_setting(ctx.session, cheese_service.TABLET_SETTING) is not None,
        "box": box_service.seen(ctx.session),
    }


@router.get("/new", response_class=HTMLResponse)
def plan_page(request: Request, ctx: Ctx) -> HTMLResponse:
    return render(request=request, ctx=ctx, name="cheese/plan.html",
                  context=_plan_context(ctx, dict(request.query_params)))


@router.get("/new/form", response_class=HTMLResponse)
def plan_part(request: Request, ctx: Ctx) -> HTMLResponse:
    """The whole planner again, as a field changes."""
    return render(request=request, ctx=ctx, name="cheese/planner.html",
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
    mix, notes, earlier, version = _read_plan(ctx, params)
    _, made, _ = followed.on_the_clock(ctx, params, cheese_service.specs(mix), notes)
    cheese = cheese_service.start_from_plan(
        ctx.session, mix, made, now=ctx.now,
        recipe_version_id=version.id if version else None, from_id=earlier.id if earlier else None,
    )
    if mix.tablet_l and "tablet_l" in params:
        # Read off the packet once, and remembered.
        settings_store.set_setting(ctx.session, cheese_service.TABLET_SETTING, repr(mix.tablet_l))
    alert_service.reconcile(ctx.session, ctx.now)
    # Nobody needs telling to begin what they have just begun.
    cheese_service.acknowledge_alerts(ctx.session, cheese.stage_logs, ctx.now)
    ctx.session.commit()
    return _back(cheese)


# --- Two beside each other ----------------------------------------------------


@router.get("/compare", response_class=HTMLResponse)
def compare_page(request: Request, ctx: Ctx, a: int, b: int) -> HTMLResponse:
    first, second = _load(ctx, a), _load(ctx, b)
    made_to, came_out = recipe_service.compare(first, second)
    return render(request=request, ctx=ctx, name="cheese/compare.html", context={
        "title": f"{first.label} and {second.label}", "pair": [first, second],
        "others": [one for one in cheese_service.list_cheeses(ctx.session) if one.kind == first.kind],
        "changed": [row for row in made_to if row.differs],
        "same": [row for row in made_to if not row.differs], "came_out": came_out,
        "states": [cheese_service.state_of(ctx.session, one, now=ctx.now) for one in (first, second)],
    })


# --- One batch ----------------------------------------------------------------


def _checks_open(cheese: Cheese, step) -> dict[str, bool]:
    """Which readings mean anything at the step in hand."""
    if step is None or not step.is_running:
        return {}
    if step.step_key in cheese_service.SETTING:
        # Nobody tastes or measures a set that is over in half an hour.
        return dict.fromkeys(("look", "taste", "ph", "temp") if cheese.method == words.SOUR else ("look",), True)
    return {"temp": True} if step.step_key in (cheese_service.WARM, cheese_service.COOL) else {}


@router.get("/{cheese_id}", response_class=HTMLResponse)
def cheese_page(request: Request, ctx: Ctx, cheese_id: int) -> HTMLResponse:
    cheese = _load(ctx, cheese_id)
    days = followed.drawn(ctx, cheese)
    drain = cheese.step(cheese_service.DRAIN)
    state = cheese_service.state_of(ctx.session, cheese, now=ctx.now)
    return render(request=request, ctx=ctx, name="cheese/cheese.html", context={
        **days,
        "title": cheese.label, "cheese": cheese, "words": words, "looks": cheese_service.looks(cheese),
        "step_base": f"/cheese/{cheese.id}", "thing": cheese.kind,
        "state": state, "panel": followed.panel(ctx, cheese, state, section="/cheese"),
        "lines": cheese_service.lines(cheese), "vessels": cheese_service.vessels(cheese),
        "made": cheese_service.yield_of(cheese), "keeps_until": cheese_service.keeps_until(cheese),
        "ready_ph": cheese_service.ready_ph(cheese),
        "dose_unit": measures.dose_unit(ctx.weight_unit, ctx.volume_unit),
        "beside": recipe_service.beside(ctx.session, cheese),
        "ideas": recipe_service.ideas(cheese, temp_unit=ctx.temp_unit) if cheese.status.is_finished else [],
        "photos": photo_service.list_for(ctx.session, PhotoOwner.CHEESE, cheese.id),
        "asks": {} if cheese.status.is_finished else _checks_open(cheese, days["now_view"].running),
        "ask_curd": drain is not None and drain.actual_start is not None,
        "on_scale": scale_reading(ctx.session, ctx.now),
    })


followed.add_step_routes(router, load=_load, acknowledge=cheese_service.acknowledge_alerts)


@router.post("/{cheese_id}/curd")
def curd(
    ctx: Ctx, cheese_id: int, grams: Annotated[str, Form()] = "",
    whey: Annotated[str, Form()] = "", salt: Annotated[str, Form()] = "",
):
    """What the drained curd weighs, and the whey: the salt follows the curd."""
    cheese = _load(ctx, cheese_id)
    if cheese.step(cheese_service.DRAIN) is None:
        raise HTTPException(status_code=409, detail="Kefir has no curd to weigh")
    try:
        percent = f.opt_float(salt, field="Salt")
        cheese_service.set_curd(
            ctx.session, cheese,
            # Sent back as they were drawn, they are what they were.
            curd_g=cheese.curd_g if grams and grams == measures.input_total_text(cheese.curd_g, ctx.weight_unit)
            else f.opt_total_weight(grams, ctx.weight_unit, field="Curd"),
            whey_l=measures.volume_from(whey, ctx.volume_unit, kept=cheese.whey_l),
            salt_pct=cheese.salt_pct if percent is None else percent,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    ctx.session.commit()
    return _back(cheese)


@router.post("/{cheese_id}/checks")
def check(
    ctx: Ctx, cheese_id: int,
    temp: Annotated[str, Form()] = "", ph: Annotated[str, Form()] = "",
    look: Annotated[str, Form()] = "", taste: Annotated[str, Form()] = "",
    spoiled: Annotated[str | None, Form()] = None,
):
    cheese = _load(ctx, cheese_id)
    try:
        acid = f.opt_float(ph, field="pH")
        if acid is not None and not 3 <= acid <= 7.5:
            raise ValueError("pH of milk and curd is between 3 and 7.5.")
        temp_c = temp_to_celsius(f.opt_float(temp, field="Temperature"), ctx.temp_unit)
        if temp_c is not None and not 0 <= temp_c <= 100:
            raise ValueError("That temperature is not one milk can be at.")
        cheese_service.add_check(
            ctx.session, cheese, now=ctx.now, temp_c=temp_c, ph=acid,
            look=look if look in cheese_service.looks(cheese) else None,
            taste=taste if taste in words.TASTES else None,
            spoiled=f.checkbox(spoiled),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    # Looking at it is an answer to the alert that asked for a look.
    cheese_service.acknowledge_alerts(ctx.session, cheese.stage_logs, ctx.now)
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _back(cheese)


@router.post("/{cheese_id}/checks/{check_id}/undo")
def undo_check(ctx: Ctx, cheese_id: int, check_id: int):
    cheese = _load(ctx, cheese_id)
    found = ctx.session.get(CheeseCheck, check_id)
    if found is None or found.cheese_id != cheese.id:
        raise HTTPException(status_code=404, detail="No such check on this cheese")
    cheese.checks.remove(found)
    ctx.session.flush()
    cheese_service.retime(ctx.session, cheese, now=ctx.now)
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _back(cheese)


# --- The result ---------------------------------------------------------------


@router.get("/{cheese_id}/result", response_class=HTMLResponse)
def result_form(request: Request, ctx: Ctx, cheese_id: int) -> HTMLResponse:
    cheese = _load(ctx, cheese_id)
    return render(request=request, ctx=ctx, name="cheese/result.html",
                  context={"title": f"How was the {cheese.kind}?", "cheese": cheese})


@router.post("/{cheese_id}/result")
def save_result(
    ctx: Ctx, cheese_id: int,
    rating: Annotated[str, Form()] = "", taste: Annotated[str, Form()] = "",
    texture: Annotated[str, Form()] = "", next_time: Annotated[str, Form()] = "",
):
    """Written up is finished: the verdict is the last thing it needs."""
    cheese = _load(ctx, cheese_id)
    cheese.rating = int(rating) if rating in ("1", "2", "3", "4", "5") else None
    cheese.taste = (f.opt_str(taste) or "")[:120] or None
    cheese.texture = (f.opt_str(texture) or "")[:120] or None
    cheese.next_time = f.opt_str(next_time)
    if not cheese.status.is_finished:
        bake_service.finish_bake(ctx.session, cheese, ctx.now)
        cheese_service.acknowledge_alerts(ctx.session, cheese.stage_logs, ctx.now)
    ctx.session.commit()
    return _back(cheese)
