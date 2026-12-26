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
from app.services import measures
from app.services import photos as photo_service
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
        "live_cards": [one for one in cards if not one["cheese"].status.is_finished],
        "past_cards": [one for one in cards if one["cheese"].status.is_finished],
    })


# --- Planning one -------------------------------------------------------------


def _read_mix(ctx: ViewContext, params) -> tuple[cheese_service.Mix, list[str]]:
    """The planner's fields over the usual values, or over an earlier batch's."""
    again = params.get("again") or ""
    earlier = cheese_service.get_cheese(ctx.session, int(again)) if again.isdigit() else None
    fields = followed.Fields(ctx, params, earlier)

    kind = fields.pick("kind", words.KINDS, words.CHEESE)
    cultures = cheese_service.cultures_for(kind)
    culture = fields.pick("culture", cultures, "grains" if kind == words.KEFIR else "kefir")
    same_kind = fields.same("kind", kind)

    def usual(name: str, otherwise):
        """What an empty field means: the earlier batch's while the form has
        not said anything, else the usual."""
        return getattr(earlier, name) if earlier is not None and name not in params else otherwise

    def volume(name: str, otherwise: float | None) -> float | None:
        try:
            litres = measures.parse_volume(params.get(name), ctx.weight_unit)
        except ValueError as exc:
            fields.notes.append(str(exc))
            return otherwise
        return otherwise if litres is None else min(max(litres, cheese_service.MIN_L), cheese_service.MAX_L)

    usual_l = usual("litres", words.KINDS[kind].litres)
    dose = usual("culture_per_l", cultures[culture].per_l[kind])
    if same_kind and fields.same("culture", culture):
        dose = fields.number("culture_per_l", dose, 1, 1000)

    own_set_h = fields.number("set_h", usual("set_h", None), 1, 120) if same_kind else None
    common = {
        "kind": kind, "culture": culture, "culture_per_l": dose, "set_h": own_set_h,
        "litres": volume("litres", usual_l) if same_kind else usual_l,
        "vessel_l": volume("vessel_l", usual("vessel_l", None)),
        "temp_c": fields.temp("temp", earlier.temp_c if earlier else words.REF_TEMP_C, 5.0, 45.0),
        "in_box": params.get("in_box") == "1" if "kind" in params else bool(earlier and earlier.in_box),
    }
    if kind == words.KEFIR:
        return cheese_service.Mix(**common), fields.notes

    def chosen(name: str, before: bool) -> bool:
        return params[name] == "1" if name in params else before

    warmed = chosen("warm", bool(earlier and earlier.warm_c))
    pressed = chosen("pressed", bool(earlier and earlier.pressed))
    salt = usual("salt_pct", cheese_service.usual_salt(pressed))
    if fields.same("pressed", "1" if pressed else "0"):
        salt = fields.number("salt_pct", salt, 0, words.SALT_MOST)
    return cheese_service.Mix(
        **common,
        warm_c=fields.temp("warm_c", (earlier and earlier.warm_c) or words.WARM_C, 30.0, 65.0) if warmed else None,
        drain_h=fields.number("drain_h", usual("drain_h", None), 0.25, 96),
        pressed=pressed,
        press_h=fields.number("press_h", usual("press_h", None), 0.25, 96) if pressed else None,
        salt_pct=salt,
        flavour=(f.opt_str(params.get("flavour")) or usual("flavour", "") or "")[:120] or None,
    ), fields.notes


def _plan_context(ctx: ViewContext, params) -> dict:
    mix, notes = _read_mix(ctx, params)
    return {
        **followed.plan_context(ctx, params, cheese_service.specs(mix), notes),
        "title": "Make cheese or kefir", "section": "/cheese", "weigh_part": "cheese/weigh.html",
        "start_label": "Start this kefir" if mix.kind == words.KEFIR else "Start this cheese",
        "mix": mix, "words": words, "lines": cheese_service.lines(mix),
        "vessels": cheese_service.vessels(mix),
        "cultures": cheese_service.cultures_for(mix.kind),
        "usual_set_h": cheese_service.usual_set_h(mix.kind, mix.temp_c),
        "temp_display": round(temp_in(mix.temp_c, ctx.temp_unit)),
        "warm_display": round(temp_in(mix.warm_c or words.WARM_C, ctx.temp_unit)),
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
    mix, notes = _read_mix(ctx, params)
    _, made, _ = followed.on_the_clock(ctx, params, cheese_service.specs(mix), notes)
    cheese = cheese_service.start_from_plan(ctx.session, mix, made, now=ctx.now)
    alert_service.reconcile(ctx.session, ctx.now)
    # Nobody needs telling to begin what they have just begun.
    cheese_service.acknowledge_alerts(ctx.session, cheese.stage_logs, ctx.now)
    ctx.session.commit()
    return _back(cheese)


# --- One batch ----------------------------------------------------------------


def _checks_open(step) -> dict[str, bool]:
    """Which readings mean anything at the step in hand."""
    if step is None or not step.is_running:
        return {}
    if step.step_key in cheese_service.SOURING:
        return dict.fromkeys(("look", "taste", "ph", "temp"), True)
    return {"temp": True} if step.step_key == cheese_service.WARM else {}


@router.get("/{cheese_id}", response_class=HTMLResponse)
def cheese_page(request: Request, ctx: Ctx, cheese_id: int) -> HTMLResponse:
    cheese = _load(ctx, cheese_id)
    days = followed.drawn(ctx, cheese)
    drain = cheese.step(cheese_service.DRAIN)
    return render(request=request, ctx=ctx, name="cheese/cheese.html", context={
        **days,
        "title": cheese.label, "cheese": cheese, "words": words, "looks": words.LOOKS[cheese.kind],
        "step_base": f"/cheese/{cheese.id}", "thing": cheese.kind,
        "state": cheese_service.state_of(ctx.session, cheese, now=ctx.now),
        "lines": cheese_service.lines(cheese), "vessels": cheese_service.vessels(cheese),
        "made": cheese_service.yield_of(cheese), "keeps_until": cheese_service.keeps_until(cheese),
        "ready_ph": cheese_service.ready_ph(cheese),
        "gallon_l": measures.LITRES_PER_WORD["gallon"],
        "photos": photo_service.list_for(ctx.session, PhotoOwner.CHEESE, cheese.id),
        "asks": {} if cheese.status.is_finished else _checks_open(days["now_view"].running),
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
            curd_g=f.opt_total_weight(grams, ctx.weight_unit, field="Curd"),
            whey_l=measures.parse_volume(whey, ctx.weight_unit),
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
            look=look if look in words.LOOKS[cheese.kind] else None,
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
