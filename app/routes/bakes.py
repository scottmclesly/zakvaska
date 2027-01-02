"""Bake pages: the list, starting one, the running sheet, and the result."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.models.enums import (
    CRUMB_SUGGESTIONS,
    CRUST_SUGGESTIONS,
    RISE_SUGGESTIONS,
    TASTE_SUGGESTIONS,
    BakeMethod,
    BakeStatus,
    PhotoOwner,
)
from app.models import TubeSample
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import alerts as alert_service
from app.services import bakes as bake_service
from app.services import browse
from app.services import followalong
from app.services import gift, gift_photo
from app.services import ingredients as ingredient_service
from app.services import jars as jar_service
from app.services import measures
from app.services import photos as photo_service
from app.services import recipes as recipe_service
from app.services import retard
from app.services import ribbon as ribbon_service
from app.services import scaling
from app.services import supplies
from app.services import tubes
from app.services.units import temp_to_celsius
from app.templates_env import render, templates

router = APIRouter(prefix="/bakes")

Ctx = Annotated[ViewContext, Depends(get_view_context)]


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _load(ctx: ViewContext, bake_id: int):
    bake = bake_service.get_bake(ctx.session, bake_id)
    if bake is None:
        raise HTTPException(status_code=404, detail="No such bake")
    return bake


def _load_stage(ctx: ViewContext, bake, log_id: int):
    log = bake_service.get_stage(ctx.session, bake, log_id)
    if log is None:
        raise HTTPException(status_code=404, detail="No such stage on this bake")
    return log


# --- The list --------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
def list_bakes(
    request: Request,
    ctx: Ctx,
    recipe: int | None = None,
    jar: int | None = None,
    rating: int | None = None,
    status: str | None = None,
) -> HTMLResponse:
    chosen_status = BakeStatus(status) if f.opt_str(status) else None
    found = bake_service.list_bakes(
        ctx.session,
        recipe_id=recipe,
        jar_id=jar,
        min_rating=rating,
        status=chosen_status,
    )
    return render(
        request=request,
        ctx=ctx,
        name="bakes/list.html",
        context={
            "title": "Bakes",
            "bakes": found,
            # Each loaf with its photograph, and the line that sums them up.
            "cards": (cards := browse.bake_cards(ctx.session, found)),
            "summary": browse.bake_summary(cards),
            "options": bake_service.filter_options(ctx.session),
            "filters": {
                "recipe": recipe,
                "jar": jar,
                "rating": rating,
                "status": chosen_status.value if chosen_status else None,
            },
            "any_filter": any(
                value is not None for value in (recipe, jar, rating, chosen_status)
            ),
        },
    )


# --- Starting one ----------------------------------------------------------


def _defaults_for(version, unit: str) -> dict[str, str]:
    """What the recipe says to set the machine to, as form values.

    A seeded West Bend recipe knows its program, loaf size and crust, so
    the form opens with them already filled rather than sending the baker
    back to the manual. Anything the recipe does not say is left blank.
    """
    prefilled = {
        "equipment_program_id": version.default_program_id,
        "loaf_size": version.default_loaf_size,
        "crust_setting": version.default_crust,
    }
    filled = {key: str(value) for key, value in prefilled.items() if value}
    if filled:
        # A recipe that names a program is a bread-maker recipe.
        filled.setdefault("method", BakeMethod.BREAD_MAKER.value)
    if version.batch_flour_g:
        # A recipe written as real amounts already says how much flour it
        # makes, in the unit on display. Changing it rescales the bake.
        filled["total_flour_g"] = measures.input_total_text(
            version.batch_flour_g, unit
        )
    return filled


def _start_context(ctx: ViewContext, version, *, values=None, errors=None) -> dict:
    return {
        "title": f"Bake {version.recipe.name} {version.label}",
        "version": version,
        "recipe": version.recipe,
        "methods": list(BakeMethod),
        "programs": recipe_service.list_programs(ctx.session),
        "jars": jar_service.list_jars(ctx.session),
        "loaf_presets": scaling.loaf_presets(version.ingredients),
        # On a first visit the recipe's defaults fill the form; once the
        # form has been submitted, what the baker typed wins outright.
        "values": values
        if values is not None
        else _defaults_for(version, ctx.weight_unit),
        "flour_placeholder": measures.input_total_placeholder(
            ctx.weight_unit, flour=True
        ),
        "errors": errors or [],
        "now_local": f.utc_to_local_input(ctx.now, ctx.tz),
    }


@router.get("/new", response_class=HTMLResponse)
def new_bake_form(
    request: Request, ctx: Ctx, recipe_id: int, version: int
) -> HTMLResponse:
    found = recipe_service.get_version(ctx.session, recipe_id, version)
    if found is None:
        raise HTTPException(status_code=404, detail="No such recipe version")
    return render(
        request=request,
        ctx=ctx,
        name="bakes/start.html",
        context=_start_context(ctx, found),
    )


@router.post("/new")
def create_bake(
    request: Request,
    ctx: Ctx,
    recipe_id: Annotated[int, Form()],
    version: Annotated[int, Form()],
    method: Annotated[str, Form()] = BakeMethod.OVEN.value,
    jar_id: Annotated[str, Form()] = "",
    equipment_program_id: Annotated[str, Form()] = "",
    crust_setting: Annotated[str, Form()] = "",
    loaf_size: Annotated[str, Form()] = "",
    oven_temp: Annotated[str, Form()] = "",
    bake_min: Annotated[str, Form()] = "",
    total_flour_g: Annotated[str, Form()] = "",
    started_at: Annotated[str, Form()] = "",
    start_now: Annotated[str | None, Form()] = None,
):
    found = recipe_service.get_version(ctx.session, recipe_id, version)
    if found is None:
        raise HTTPException(status_code=404, detail="No such recipe version")

    errors: list[str] = []
    values = {
        "method": method, "jar_id": jar_id,
        "equipment_program_id": equipment_program_id,
        "crust_setting": crust_setting, "loaf_size": loaf_size,
        "oven_temp": oven_temp, "bake_min": bake_min,
        "total_flour_g": total_flour_g, "started_at": started_at,
        "start_now": f.checkbox(start_now),
    }

    try:
        flour = f.opt_total_weight(
            total_flour_g, ctx.weight_unit, field="Total flour", flour=True
        )
    except ValueError as exc:
        errors.append(str(exc))
        flour = None
    if flour is not None and flour < 0:
        errors.append("Total flour cannot be negative.")

    try:
        temp_c = temp_to_celsius(
            f.opt_float(oven_temp, field="Oven temperature"), ctx.temp_unit
        )
    except ValueError as exc:
        errors.append(str(exc))
        temp_c = None

    try:
        minutes = f.opt_int(bake_min, field="Bake time")
    except ValueError as exc:
        errors.append(str(exc))
        minutes = None

    begin = None
    if f.checkbox(start_now):
        begin = ctx.now
    elif f.opt_str(started_at):
        try:
            begin = f.local_to_utc(started_at, ctx.tz, default=ctx.now)
        except ValueError as exc:
            errors.append(str(exc))

    if errors:
        return render(
            request=request,
            ctx=ctx,
            name="bakes/start.html",
            context=_start_context(ctx, found, values=values, errors=errors),
            status_code=400,
        )

    bake = bake_service.start_bake(
        ctx.session,
        found,
        method=BakeMethod(method),
        jar_id=f.opt_int(jar_id, field="Jar"),
        equipment_program_id=f.opt_int(
            equipment_program_id, field="Equipment program"
        ),
        crust_setting=f.opt_str(crust_setting),
        loaf_size=f.opt_str(loaf_size),
        oven_temp_c=temp_c,
        bake_min=minutes,
        total_flour_g=flour,
        started_at=begin,
        status=BakeStatus.IN_PROGRESS if begin else BakeStatus.PLANNED,
    )
    # What it takes out of the cupboard: every line whose name is a
    # supply's is written down now, and the baker is asked about the rest.
    supplies.match_bake(ctx.session, bake)
    # Begun now: its steps go on the clock, so the page has a day to draw.
    followalong.lay_out(ctx.session, bake, now=ctx.now)
    ctx.session.commit()
    if supplies.bake_lines(ctx.session, bake) and ingredient_service.all_ingredients(ctx.session):
        return _see_other(f"/bakes/{bake.id}/supplies")
    return _see_other(f"/bakes/{bake.id}")


# --- What did you use? ----------------------------------------------------------


@router.get("/{bake_id}/supplies", response_class=HTMLResponse)
def bake_supplies_form(request: Request, ctx: Ctx, bake_id: int) -> HTMLResponse:
    """Each line of the scaled recipe against the supply it came from, the
    exact matches already filled in. Unmatched lines stay unmatched unless
    the baker says: nothing here guesses."""
    bake = _load(ctx, bake_id)
    return render(
        request=request,
        ctx=ctx,
        name="bakes/supplies.html",
        context={
            "title": "What did you use?",
            "bake": bake,
            "lines": supplies.bake_lines(ctx.session, bake),
            "supplies": ingredient_service.all_ingredients(ctx.session),
        },
    )


@router.post("/{bake_id}/supplies")
async def bake_supplies_save(request: Request, ctx: Ctx, bake_id: int):
    bake = _load(ctx, bake_id)
    form = await request.form()
    chosen: dict[int, int | None] = {}
    for line in supplies.bake_lines(ctx.session, bake):
        raw = str(form.get(f"line_{line.line}", "")).strip()
        chosen[line.line] = int(raw) if raw.isdigit() and int(raw) > 0 else None
    supplies.set_bake_uses(ctx.session, bake, chosen)
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


# --- The running sheet -----------------------------------------------------


def _follow_context(ctx: ViewContext, bake) -> dict:
    """The Now panel and the timeline, for a bake laid out on the clock.

    Both are worked out fresh on every render: planned times are stored,
    but what is underway and what clashes are read off the clock and the
    busy blocks, which may have been edited since the bake began.
    """
    if not followalong.on_the_clock(bake):
        return {
            "now_view": None, "timeline": None,
            "preheat_at": None, "preheat_lead_min": None,
            "next_day": None, "retarded": None,
        }

    intervals = followalong.busy_for(ctx.session, bake, now=ctx.now, tz=ctx.tz)
    steps = followalong.drawn_steps(bake, now=ctx.now, busy=intervals)
    first, last = ribbon_service.timeline_window(
        min(step.start for step in steps), max(step.reach for step in steps),
        ctx.now,
    )

    span = followalong.preheat_span(bake)
    preheat_log = followalong.preheat_log(bake)
    preheat = (
        ribbon_service.PreheatMark(
            start=span[0], end=span[1],
            lead_min=preheat_log.preheat_lead_min,
        )
        if span is not None and preheat_log is not None
        else None
    )
    return {
        "now_view": followalong.now_view(bake, now=ctx.now, busy=intervals),
        "timeline": ribbon_service.timeline(
            steps,
            start=first,
            end=last,
            now=ctx.now,
            tz=ctx.tz,
            busy=tuple(
                ribbon_service.BusyMark(
                    start=one.start, end=one.end, label=one.label
                )
                for one in intervals
            ),
            preheat=preheat,
        ),
        "preheat_at": span[0] if span else None,
        "preheat_lead_min": (
            preheat_log.preheat_lead_min if preheat_log is not None else None
        ),
        # "Bake next day", while it is still a choice, and the way back
        # once it has been made.
        "next_day": retard.offer(bake, now=ctx.now),
        "retarded": retard.retarded(bake),
    }


@router.get("/{bake_id}", response_class=HTMLResponse)
def bake_detail(request: Request, ctx: Ctx, bake_id: int) -> HTMLResponse:
    bake = _load(ctx, bake_id)
    return render(
        request=request,
        ctx=ctx,
        name="bakes/detail.html",
        context={
            "title": bake.label,
            "bake": bake,
            "scaled": bake_service.scaled(bake),
            "progress": bake_service.progress(bake),
            "planned_total_min": bake_service.planned_total_min(bake),
            "elapsed_min": bake_service.elapsed_min(bake, ctx.now),
            "statuses": list(BakeStatus),
            "photos": photo_service.list_for(ctx.session, PhotoOwner.BAKE, bake.id),
            # What this loaf's photos can be set beside. Read-only, and only
            # asked for once there is a finished loaf to compare.
            "compare": (
                photo_service.compare_partners(ctx.session, bake)
                if bake.status.is_finished
                else None
            ),
            "sticker": _sticker_context(ctx.session, bake),
            "tube_view": tubes.for_bake(ctx.session, bake, ctx.now, ctx.tz),
            **_follow_context(ctx, bake),
        },
    )


# --- a gift sticker -------------------------------------------------------------


def _sticker_context(session, bake) -> dict:
    job = gift.writer.job(bake.id)
    photo_on = gift_photo.enabled(session)
    has_photo = photo_on and gift_photo.photo_for(session, bake) is not None
    link = job.link if job is not None else gift.link_for(bake, photo=gift_photo.name_for(session, bake))
    flours = ", ".join(f"{name} {pct}%" for name, pct in gift.flours_of(bake))
    day = (bake.finished_at or bake.started_at or bake.created_at)
    summary = " · ".join(x for x in (bake.version.recipe.name, day.date().isoformat() if day else "", flours,
                                      "its photo" if has_photo else "") if x)
    return {
        "job": job,
        "link": link,
        "summary": summary,
        "blocker": gift.writer.blocker(),
        "photo": has_photo,
    }


def _sticker_part(request: Request, session, bake) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request, name="bakes/parts/sticker.html",
        context={"bake": bake, "sticker": _sticker_context(session, bake)},
    )


@router.get("/{bake_id}/sticker", response_class=HTMLResponse)
def sticker_status(request: Request, ctx: Ctx, bake_id: int) -> HTMLResponse:
    return _sticker_part(request, ctx.session, _load(ctx, bake_id))


@router.post("/{bake_id}/sticker")
def sticker_start(request: Request, ctx: Ctx, bake_id: int):
    """Wait for a blank sticker on the reader and write this loaf's link to
    it (services/gift.py). An htmx press gets the panel back; a plain form
    goes back to the page."""
    bake = _load(ctx, bake_id)
    # The photo first, if it is to go: a sticker is written with or
    # without it, and never waits on Netlify for longer than that takes.
    photo, note = None, None
    try:
        photo = gift_photo.publish(ctx.session, bake)
        ctx.session.commit()
    except gift_photo.PublishError as exc:
        ctx.session.rollback()
        note = f"The photo was not published: {exc}. The sticker will have everything else."
    gift.writer.start(bake, photo=photo, note=note)
    if request.headers.get("HX-Request"):
        return _sticker_part(request, ctx.session, bake)
    return RedirectResponse(f"/bakes/{bake_id}#gift-sticker", status_code=303)


@router.post("/{bake_id}/sticker/cancel")
def sticker_cancel(request: Request, ctx: Ctx, bake_id: int):
    bake = _load(ctx, bake_id)
    job = gift.writer.job(bake_id)
    if job is not None and job.state == gift.WAITING:
        gift.writer.cancel()
    if request.headers.get("HX-Request"):
        return _sticker_part(request, ctx.session, bake)
    return RedirectResponse(f"/bakes/{bake_id}#gift-sticker", status_code=303)


@router.post("/{bake_id}/stages/{log_id}/start")
def stage_start(ctx: Ctx, bake_id: int, log_id: int):
    bake = _load(ctx, bake_id)
    log = _load_stage(ctx, bake, log_id)
    bake_service.start_stage(ctx.session, bake, log, ctx.now)
    followalong.lay_out(ctx.session, bake, now=ctx.now)
    # Doing the step is as good an answer to its alert as dismissing it.
    alert_service.acknowledge_for_stage(ctx.session, log.id, ctx.now)
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


@router.post("/{bake_id}/stages/{log_id}/end")
def stage_end(ctx: Ctx, bake_id: int, log_id: int):
    bake = _load(ctx, bake_id)
    log = _load_stage(ctx, bake, log_id)
    bake_service.end_stage(ctx.session, bake, log, ctx.now)
    followalong.lay_out(ctx.session, bake, now=ctx.now)
    alert_service.acknowledge_for_stage(ctx.session, log.id, ctx.now)
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


@router.post("/{bake_id}/stages/{log_id}/sample")
def stage_sample(ctx: Ctx, bake_id: int, log_id: int, sample_id: Annotated[int, Form()]):
    """The baker says a sample standing in the box is this step's dough."""
    bake = _load(ctx, bake_id)
    log = _load_stage(ctx, bake, log_id)
    sample = ctx.session.get(TubeSample, sample_id)
    if sample is None or not sample.is_open or sample.stage_log_id is not None:
        raise HTTPException(status_code=404, detail="That sample is not waiting to be claimed")
    tubes.claim(ctx.session, sample, log)
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}#sample")


@router.post("/{bake_id}/replan")
def replan(ctx: Ctx, bake_id: int):
    """Shift everything still to come, chained from this moment."""
    bake = _load(ctx, bake_id)
    followalong.replan(ctx.session, bake, now=ctx.now)
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


# --- Bake next day -------------------------------------------------------------


def _next_day_page(
    request: Request, ctx: ViewContext, bake, found, *,
    value: str | None = None, error: str | None = None, status_code: int = 200,
) -> HTMLResponse:
    bake_at = found.default_bake_at
    if value:
        try:
            bake_at = f.local_to_utc(value, ctx.tz, default=bake_at)
        except ValueError:
            pass
    low, high = found.window
    return render(
        request=request,
        ctx=ctx,
        name="bakes/next_day.html",
        context={
            "title": "Bake next day",
            "bake": bake,
            "offer": found,
            "value": value or f.utc_to_local_input(bake_at, ctx.tz),
            "verdict": retard.judge(found, bake_at),
            "error": error,
            "earliest": found.fridge_from + timedelta(hours=low),
            "latest": found.fridge_from + timedelta(hours=high),
        },
        status_code=status_code,
    )


@router.get("/{bake_id}/next-day", response_class=HTMLResponse)
def next_day_form(request: Request, ctx: Ctx, bake_id: int):
    """"When do you want to bake?", opened on a night in the fridge."""
    bake = _load(ctx, bake_id)
    found = retard.offer(bake, now=ctx.now)
    if found is None:
        return _see_other(f"/bakes/{bake.id}")
    return _next_day_page(request, ctx, bake, found)


@router.get("/{bake_id}/next-day/check", response_class=HTMLResponse)
def next_day_check(
    request: Request, ctx: Ctx, bake_id: int, bake_at: str = ""
) -> HTMLResponse:
    """The fridge time and any warning, for the hour typed so far."""
    bake = _load(ctx, bake_id)
    found = retard.offer(bake, now=ctx.now)
    verdict = None
    if found is not None:
        try:
            moment = f.local_to_utc(bake_at, ctx.tz, default=found.default_bake_at)
        except ValueError:
            moment = None
        if moment is not None:
            verdict = retard.judge(found, moment)
    return templates.TemplateResponse(
        request=request,
        name="bakes/parts/next_day_readout.html",
        context={"verdict": verdict, "offer": found},
    )


@router.post("/{bake_id}/next-day")
def next_day_save(
    request: Request, ctx: Ctx, bake_id: int,
    bake_at: Annotated[str, Form()] = "",
):
    bake = _load(ctx, bake_id)
    found = retard.offer(bake, now=ctx.now)
    if found is None:
        return _see_other(f"/bakes/{bake.id}")
    try:
        moment = f.local_to_utc(bake_at, ctx.tz, default=found.default_bake_at)
        retard.bake_next_day(
            ctx.session, bake, bake_at=moment, now=ctx.now, tz=ctx.tz
        )
    except ValueError as exc:
        ctx.session.rollback()
        return _next_day_page(
            request, ctx, bake, found, value=bake_at, error=str(exc),
            status_code=422,
        )
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


@router.post("/{bake_id}/next-day/undo")
def next_day_undo(ctx: Ctx, bake_id: int):
    """Back to tonight: the proof as it was, the evening re-planned."""
    bake = _load(ctx, bake_id)
    try:
        retard.back_to_tonight(ctx.session, bake, now=ctx.now)
    except retard.NotNow:
        return _see_other(f"/bakes/{bake.id}")
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


@router.post("/{bake_id}/stages/{log_id}/peak")
def stage_peak(
    ctx: Ctx, bake_id: int, log_id: int, at_peak: Annotated[str, Form()] = "1"
):
    """Answer "was it at its peak?" about a rise that has just ended."""
    bake = _load(ctx, bake_id)
    followalong.answer_peak(
        ctx.session, _load_stage(ctx, bake, log_id), at_peak=at_peak == "1"
    )
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


@router.post("/{bake_id}/stages/{log_id}/clear")
def stage_clear(ctx: Ctx, bake_id: int, log_id: int):
    bake = _load(ctx, bake_id)
    bake_service.clear_stage(ctx.session, _load_stage(ctx, bake, log_id))
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


@router.post("/{bake_id}/stages/{log_id}/note")
def stage_note(
    ctx: Ctx, bake_id: int, log_id: int, notes: Annotated[str, Form()] = ""
):
    bake = _load(ctx, bake_id)
    bake_service.annotate_stage(
        ctx.session, _load_stage(ctx, bake, log_id), f.opt_str(notes)
    )
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


@router.post("/{bake_id}/finish")
def finish(ctx: Ctx, bake_id: int, status: Annotated[str, Form()] = BakeStatus.DONE.value):
    bake = _load(ctx, bake_id)
    chosen = BakeStatus(status)
    if chosen.is_finished:
        bake_service.finish_bake(ctx.session, bake, ctx.now, status=chosen)
        # Nothing is still due on a bake that is out of the oven.
        alert_service.acknowledge_for_bake(ctx.session, bake, ctx.now)
    else:
        bake_service.reopen_bake(ctx.session, bake)
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


@router.post("/{bake_id}/archive")
def archive(ctx: Ctx, bake_id: int, archived: Annotated[str, Form()] = "1"):
    bake = _load(ctx, bake_id)
    bake_service.set_archived(ctx.session, bake, archived == "1")
    if archived == "1":
        alert_service.acknowledge_for_bake(ctx.session, bake, ctx.now)
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")


# --- The result ------------------------------------------------------------


def _result_values(bake) -> dict:
    """Editing a result starts from what is already recorded."""
    result = bake.result
    if result is None:
        return {}
    return {
        "rating": result.rating,
        "crust": result.crust or "",
        "crumb": result.crumb or "",
        "taste": result.taste or "",
        "rise": result.rise or "",
        "next_time": result.next_time or "",
    }


@router.get("/{bake_id}/result", response_class=HTMLResponse)
def result_form(request: Request, ctx: Ctx, bake_id: int) -> HTMLResponse:
    bake = _load(ctx, bake_id)
    return render(
        request=request,
        ctx=ctx,
        name="bakes/result.html",
        context={
            "title": f"How was {bake.label}?",
            "bake": bake,
            "values": _result_values(bake),
            "errors": [],
            "crusts": CRUST_SUGGESTIONS,
            "crumbs": CRUMB_SUGGESTIONS,
            "tastes": TASTE_SUGGESTIONS,
            "rises": RISE_SUGGESTIONS,
        },
    )


@router.post("/{bake_id}/result")
def save_result(
    request: Request,
    ctx: Ctx,
    bake_id: int,
    rating: Annotated[str, Form()] = "",
    crust: Annotated[str, Form()] = "",
    crumb: Annotated[str, Form()] = "",
    taste: Annotated[str, Form()] = "",
    rise: Annotated[str, Form()] = "",
    next_time: Annotated[str, Form()] = "",
):
    bake = _load(ctx, bake_id)
    errors: list[str] = []

    try:
        stars = f.opt_int(rating, field="Rating")
    except ValueError as exc:
        errors.append(str(exc))
        stars = None
    if stars is not None and not 1 <= stars <= 5:
        errors.append("Rating goes from 1 to 5.")

    if errors:
        return render(
            request=request,
            ctx=ctx,
            name="bakes/result.html",
            context={
                "title": f"How was {bake.label}?",
                "bake": bake,
                "values": {
                    "rating": rating, "crust": crust, "crumb": crumb,
                    "taste": taste, "rise": rise, "next_time": next_time,
                },
                "errors": errors,
                "crusts": CRUST_SUGGESTIONS,
                "crumbs": CRUMB_SUGGESTIONS,
                "tastes": TASTE_SUGGESTIONS,
                "rises": RISE_SUGGESTIONS,
            },
            status_code=400,
        )

    bake_service.save_result(
        ctx.session,
        bake,
        rating=stars,
        crust=f.opt_str(crust),
        crumb=f.opt_str(crumb),
        taste=f.opt_str(taste),
        rise=f.opt_str(rise),
        next_time=f.opt_str(next_time),
        now=ctx.now,
    )
    ctx.session.commit()
    return _see_other(f"/bakes/{bake.id}")
