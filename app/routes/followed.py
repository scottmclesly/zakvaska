"""What the kvas and the cheese pages do alike: reading a planner's fields,
putting its steps on the clock, and the buttons of a running sheet."""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse

from app.models.brew import Brew
from app.models.enums import BakeStatus
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import alerts as alert_service
from app.services import bakeplan, followalong, measures, timing
from app.services import bakes as bake_service
from app.services import busy as busy_service
from app.services import ribbon as ribbon_service
from app.templates_env import per_volume
from app.services.units import temp_in, temp_to_celsius

Ctx = Annotated[ViewContext, Depends(get_view_context)]

#: The page a button was pressed on (`partials/bake_now.html`).
Back = Annotated[str, Form(alias="back")]

SLIDER_HOURS = 48


def dose_text(per_l: float, ctx: ViewContext, of: str) -> str:
    """Grams to a litre as an amount to the volume on display."""
    unit = measures.dose_unit(ctx.weight_unit, ctx.volume_unit)
    said = measures.input_text(per_l * measures.litres_in(ctx.volume_unit), unit, name=of)
    return f"{said} g" if unit == measures.METRIC else said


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

    def volume(self, name: str, usual_l: float | None, low: float, high: float) -> float | None:
        """Litres, from a volume typed in the unit on display. A field left
        as it was drawn is the very volume it was drawn from (`exact_…`)."""
        try:
            litres = measures.volume_from(
                self.params.get(name), self.ctx.volume_unit, kept=self._exact(name)
            )
        except ValueError as exc:
            self.notes.append(str(exc))
            return usual_l
        return usual_l if litres is None else min(max(litres, low), high)

    def ratio(self, name: str, usual: float, low: float, high: float) -> float:
        """Grams to a litre, typed as grams to the volume on display."""
        kept, each = self._exact(name), measures.litres_in(self.ctx.volume_unit)
        if kept is not None and (self.params.get(name) or "").strip() == per_volume(kept, self.ctx.volume_unit):
            return min(max(kept, low), high)
        typed = self.number(name, None, low * each, high * each)
        return usual if typed is None else typed / each

    def dose(self, name: str, usual: float, of: str, high: float) -> float:
        """Grams to a litre, typed as an amount to the volume on display:
        "1 cup" to a gallon, "60 g" to a litre."""
        text, kept = (self.params.get(name) or "").strip(), self._exact(name)
        if kept is not None and text == dose_text(kept, self.ctx, of):
            return min(max(kept, 0.0), high)
        try:
            grams = measures.parse_quantity(
                text, measures.dose_unit(self.ctx.weight_unit, self.ctx.volume_unit), name=of
            )
        except ValueError as exc:
            self.notes.append(str(exc))
            return usual
        if grams is None:
            return usual
        return min(max(grams / measures.litres_in(self.ctx.volume_unit), 0.0), high)

    def hours(self, name: str, usual_h: float, own: float | None, low: float, high: float) -> float | None:
        """Hours typed as "30 min", "12 h" or a bare number, which is in
        whichever of the two the usual one is told in. Empty is `own`."""
        raw, kept = (self.params.get(name) or "").strip(), self._exact(name)
        if not raw:
            return own
        if kept is not None and raw == timing.span_text(kept):
            return min(max(kept, low), high)
        found = re.fullmatch(r"([\d.,]+)\s*(m|mins?|minutes?|h|hrs?|hours?)?\.?", raw.lower())
        try:
            if found is None:
                raise ValueError
            value = float(found[1].replace(",", "."))
        except ValueError:
            self.notes.append(f"{raw} is not a length of time, so the usual one was used.")
            return own
        in_minutes = found[2].startswith("m") if found[2] else usual_h < timing.MINUTES_UNDER_H
        value = value / 60 if in_minutes else value
        held = min(max(value, low), high)
        if held != value:
            self.notes.append(f"{raw} is out of range, so it was taken as {timing.span_text(held)}.")
        return held

    def _exact(self, name: str) -> float | None:
        try:
            value = float(self.params.get(f"exact_{name}") or "nan")
        except ValueError:
            return None
        return value if math.isfinite(value) else None

    def temp(self, name: str, usual_c: float, low_c: float, high_c: float) -> float:
        """A temperature typed in the unit on display, as °C."""
        kept = self._exact(name)
        if kept is not None and (self.params.get(name) or "").strip() == str(round(temp_in(kept, self.ctx.temp_unit))):
            return min(max(kept, low_c), high_c)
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


@dataclass(frozen=True)
class Panel:
    """What "Right now" is drawn from (`partials/batch/now.html`), wherever
    it stands: on the batch's own page, on its section's, or on the page of
    a brew that was poured into it."""

    batch: Any
    view: followalong.NowView
    state: Any
    #: Where its buttons post, and its own page.
    url: str
    #: Where its planner is, for making it again.
    planner: str
    again: str
    #: The page to come back to, when that is not the batch's own. The panel
    #: names its batch there.
    back: str = ""
    #: Counter mode covers the page with one step, so only where there is one.
    counter: bool = True

    @property
    def is_over(self) -> bool:
        return self.batch.status.is_finished or self.view.is_done


def panel(ctx: ViewContext, batch, state, *, section: str, back: str = "", counter: bool = True) -> Panel:
    busy = followalong.busy_for(ctx.session, batch, now=ctx.now, tz=ctx.tz)
    return Panel(
        batch=batch, view=followalong.now_view(batch, now=ctx.now, busy=busy), state=state,
        url=f"{section}/{batch.id}", planner=f"{section}/new?again={batch.id}",
        again="Brew it again" if section == "/kvas" else "Make it again", back=back, counter=counter,
    )


def drawn(ctx: ViewContext, batch, *, only_done: bool = False) -> dict:
    """The day chart and the Now panel of a batch under way. `only_done`
    leaves out the steps that never happened and never will."""
    intervals = followalong.busy_for(ctx.session, batch, now=ctx.now, tz=ctx.tz)
    steps = followalong.drawn_steps(batch, now=ctx.now, busy=intervals)
    if only_done:
        steps = [step for step in steps if step.state == followalong.DONE]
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

    def back(batch, to: str = "") -> RedirectResponse:
        """To the page the button was on: the batch's own unless it said
        otherwise, and never anywhere but this section."""
        if not re.fullmatch(rf"{router.prefix}(/\d+)?", to):
            to = f"{router.prefix}/{batch.id}"
        return RedirectResponse(to, status_code=303)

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
    def step_start(ctx: Ctx, batch_id: int, step_id: int, to: Back = ""):
        batch = load(ctx, batch_id)
        bake_service.start_stage(ctx.session, batch, step_of(batch, step_id), ctx.now)
        follow(ctx, batch)
        return back(batch, to)

    @router.post("/{batch_id}/stages/{step_id}/end")
    def step_end(ctx: Ctx, batch_id: int, step_id: int, to: Back = ""):
        batch = load(ctx, batch_id)
        bake_service.end_stage(ctx.session, batch, step_of(batch, step_id), ctx.now)
        follow(ctx, batch)
        return back(batch, to)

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
    def replan(ctx: Ctx, batch_id: int, to: Back = ""):
        batch = load(ctx, batch_id)
        followalong.replan(ctx.session, batch, now=ctx.now)
        alert_service.reconcile(ctx.session, ctx.now)
        ctx.session.commit()
        return back(batch, to)

    @router.post("/{batch_id}/finish")
    def finish(ctx: Ctx, batch_id: int, status: Annotated[str, Form()] = BakeStatus.DONE.value):
        batch = load(ctx, batch_id)
        chosen = BakeStatus(status)
        if chosen is not BakeStatus.DONE and isinstance(batch, Brew):
            batch.joined_id = None  # Under way or failed, it is its own again.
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
