"""What the kvas and the cheese pages do alike: reading a planner's fields,
putting its steps on the clock, and the buttons of a running sheet."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse

from app.models.enums import BakeStatus
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import alerts as alert_service
from app.services import bakeplan, followalong
from app.services import bakes as bake_service
from app.services import busy as busy_service
from app.services import ribbon as ribbon_service
from app.services.units import temp_to_celsius

Ctx = Annotated[ViewContext, Depends(get_view_context)]

SLIDER_HOURS = 48


# --- A planner's fields -------------------------------------------------------


class Fields:
    """A planner's fields over the usual values, or over an earlier batch's.
    Anything unreadable falls back and says so in `notes`, as the bake
    planner's do."""

    def __init__(self, ctx: ViewContext, params, earlier=None):
        self.ctx, self.params, self.earlier = ctx, params, earlier
        self.notes: list[str] = []

    def same(self, name: str, now: str) -> bool:
        """Whether a choice is still the one the form was drawn with. A
        figure typed for another choice means nothing for this one."""
        return self.params.get(f"was_{name}") in (None, "", now)

    def pick(self, name: str, options, usual: str) -> str:
        raw = self.params.get(name) or (getattr(self.earlier, name) if self.earlier else usual)
        return raw if raw in options else usual

    def number(self, name: str, usual: float | None, low: float, high: float) -> float | None:
        raw = self.params.get(name)
        try:
            value = f.opt_float(raw, field=name)
            if value is not None and not math.isfinite(value):
                raise ValueError
        except ValueError:
            value = None
            self.notes.append(f"{raw} is not a number, so the usual one was used.")
        if value is None:
            return usual
        held = min(max(value, low), high)
        if held != value:
            self.notes.append(f"{value:g} is out of range, so it was taken as {held:g}.")
        return held

    def weight(self, name: str, usual: float | None, high: float) -> float | None:
        try:
            value = f.opt_weight(self.params.get(name), self.ctx.weight_unit, field="Weight")
        except ValueError as exc:
            self.notes.append(str(exc))
            return usual
        return usual if value is None else min(max(value, 0.0), high)

    def temp(self, name: str, usual_c: float, low_c: float, high_c: float) -> float:
        """A temperature typed in the unit on display, as °C."""
        typed = self.number(name, None, 0, 400)
        if typed is None:
            return usual_c
        return min(max(temp_to_celsius(typed, self.ctx.temp_unit), low_c), high_c)


def timeline(ctx: ViewContext, steps, start, end, intervals):
    return ribbon_service.timeline(
        steps, start=start, end=end, now=ctx.now, tz=ctx.tz,
        busy=tuple(
            ribbon_service.BusyMark(start=one.start, end=one.end, label=one.label)
            for one in intervals
        ),
    )


def on_the_clock(ctx: ViewContext, params, specs, notes: list[str]):
    """The steps forwards from a start or back from a deadline."""
    mode = "ready" if params.get("mode") == "ready" else "start"
    at = None
    try:
        at = f.local_to_utc(params.get("at"), ctx.tz, default=ctx.now) if params.get("at") else None
        if params.get("offset"):
            at = ctx.now + timedelta(minutes=int(float(params["offset"])))
    except (ValueError, OverflowError):
        notes.append("That was not a time I could read.")
    length = timedelta(minutes=bakeplan.chain_minutes(specs))
    # Swapping which end is given keeps the batch where it was.
    if at is not None and params.get("was_mode") not in (None, "", mode) and not params.get("offset"):
        at = at + length if mode == "ready" else at - length
    if at is None:
        at = ctx.now + length if mode == "ready" else ctx.now
    first = at - length if mode == "ready" else at
    intervals = busy_service.busy_intervals(
        ctx.session, first - timedelta(hours=2), first + length + timedelta(hours=2), ctx.tz
    )
    made = (bakeplan.backward if mode == "ready" else bakeplan.forward)(specs, at, busy=intervals)
    return mode, made, intervals


def plan_context(ctx: ViewContext, params, specs, notes: list[str]) -> dict:
    """What a planner's answer is drawn from: the days, the slider, and the
    nearest time that works if this one does not."""
    mode, made, intervals = on_the_clock(ctx, params, specs, notes)
    workable = None
    if not made.works:
        length = timedelta(minutes=bakeplan.chain_minutes(specs))
        ahead = busy_service.busy_intervals(
            ctx.session, ctx.now, ctx.now + timedelta(hours=bakeplan.SEARCH_HOURS) + length, ctx.tz
        )
        workable = bakeplan.find_workable(specs, from_moment=ctx.now, busy=ahead)
    start, end = ribbon_service.timeline_window(made.start, made.end, ctx.now)
    at = made.end if mode == "ready" else made.start
    return {
        "notes": notes, "plan": made, "mode": mode, "workable": workable,
        "timeline": timeline(ctx, made.steps, start, end, intervals),
        "at_input": f.utc_to_local_input(at, ctx.tz),
        "slider_min": 0 if mode == "start" else int(made.total_min),
        "slider_max": SLIDER_HOURS * 60 + (0 if mode == "start" else int(made.total_min)),
        "slider_value": int((at - ctx.now).total_seconds() // 60),
    }


# --- One batch ----------------------------------------------------------------


def drawn(ctx: ViewContext, batch) -> dict:
    """The day chart and the Now panel of a batch under way."""
    intervals = followalong.busy_for(ctx.session, batch, now=ctx.now, tz=ctx.tz)
    steps = followalong.drawn_steps(batch, now=ctx.now, busy=intervals)
    days = None
    if steps:
        first, last = min(step.start for step in steps), max(step.reach for step in steps)
        # A batch long gone is not drawn all the way to today.
        until = last if batch.status.is_finished else ctx.now
        days = timeline(ctx, steps, *ribbon_service.timeline_window(first, last, until), intervals)
    return {
        "bake": batch, "now_view": followalong.now_view(batch, now=ctx.now, busy=intervals),
        "timeline": days,
        "progress": bake_service.progress(batch),
        "planned_total_min": bake_service.planned_total_min(batch),
        "elapsed_min": bake_service.elapsed_min(batch, ctx.now),
        "statuses": list(BakeStatus),
    }


def add_step_routes(router: APIRouter, *, load: Callable, acknowledge: Callable) -> None:
    """The running sheet's own buttons, and putting the batch away.
    `load(ctx, id)` finds it or answers 404."""

    def back(batch) -> RedirectResponse:
        return RedirectResponse(f"{router.prefix}/{batch.id}", status_code=303)

    def step_of(batch, step_id: int):
        step = next((one for one in batch.stage_logs if one.id == step_id), None)
        if step is None:
            raise HTTPException(status_code=404, detail="No such step here")
        return step

    def follow(ctx: ViewContext, batch) -> None:
        """It runs for days, so what follows a tap moves with it. Whoever
        tapped is standing over it, so nothing already due needs saying."""
        followalong.replan(ctx.session, batch, now=ctx.now)
        alert_service.reconcile(ctx.session, ctx.now)
        acknowledge(ctx.session, batch.stage_logs, ctx.now)
        ctx.session.commit()

    @router.post("/{batch_id}/stages/{step_id}/start")
    def step_start(ctx: Ctx, batch_id: int, step_id: int):
        batch = load(ctx, batch_id)
        bake_service.start_stage(ctx.session, batch, step_of(batch, step_id), ctx.now)
        follow(ctx, batch)
        return back(batch)

    @router.post("/{batch_id}/stages/{step_id}/end")
    def step_end(ctx: Ctx, batch_id: int, step_id: int):
        batch = load(ctx, batch_id)
        bake_service.end_stage(ctx.session, batch, step_of(batch, step_id), ctx.now)
        follow(ctx, batch)
        return back(batch)

    @router.post("/{batch_id}/stages/{step_id}/clear")
    def step_clear(ctx: Ctx, batch_id: int, step_id: int):
        batch = load(ctx, batch_id)
        bake_service.clear_stage(ctx.session, step_of(batch, step_id))
        ctx.session.commit()
        return back(batch)

    @router.post("/{batch_id}/stages/{step_id}/note")
    def step_note(ctx: Ctx, batch_id: int, step_id: int, notes: Annotated[str, Form()] = ""):
        batch = load(ctx, batch_id)
        bake_service.annotate_stage(ctx.session, step_of(batch, step_id), f.opt_str(notes))
        ctx.session.commit()
        return back(batch)

    @router.post("/{batch_id}/replan")
    def replan(ctx: Ctx, batch_id: int):
        batch = load(ctx, batch_id)
        followalong.replan(ctx.session, batch, now=ctx.now)
        alert_service.reconcile(ctx.session, ctx.now)
        ctx.session.commit()
        return back(batch)

    @router.post("/{batch_id}/finish")
    def finish(ctx: Ctx, batch_id: int, status: Annotated[str, Form()] = BakeStatus.DONE.value):
        batch = load(ctx, batch_id)
        chosen = BakeStatus(status)
        if chosen.is_finished:
            bake_service.finish_bake(ctx.session, batch, ctx.now, status=chosen)
            acknowledge(ctx.session, batch.stage_logs, ctx.now)
        else:
            bake_service.reopen_bake(ctx.session, batch)
        ctx.session.commit()
        return back(batch)

    @router.post("/{batch_id}/archive")
    def archive(ctx: Ctx, batch_id: int, archived: Annotated[str, Form()] = "1"):
        batch = load(ctx, batch_id)
        batch.archived = archived == "1"
        if batch.archived:
            acknowledge(ctx.session, batch.stage_logs, ctx.now)
        ctx.session.commit()
        return back(batch)
