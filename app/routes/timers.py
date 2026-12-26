"""Start and stop a kitchen timer. Both come back to the clock."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException
from fastapi.responses import RedirectResponse

from app.models.timer import Timer
from app.routes.deps import ViewContext, get_view_context
from app.services import scheduler
from app.services import timers as timer_service

router = APIRouter()

Ctx = Annotated[ViewContext, Depends(get_view_context)]


def _whole(raw: str) -> int:
    raw = raw.strip()
    if not raw:
        return 0
    if not raw.isascii() or not raw.isdigit() or len(raw) > 5:
        raise HTTPException(status_code=400, detail="How long must be a whole number")
    return int(raw)


@router.post("/timers")
def start(
    ctx: Ctx,
    label: Annotated[str, Form()] = "",
    preset: Annotated[str, Form()] = "",
    hours: Annotated[str, Form()] = "",
    minutes: Annotated[str, Form()] = "",
):
    length = _whole(preset) or _whole(hours) * 60 + _whole(minutes)
    try:
        timer_service.start(ctx.session, minutes=length, label=label, now=ctx.now)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    ctx.session.commit()
    scheduler.wake_for_timers(ctx.session, ctx.now)
    return RedirectResponse("/", status_code=303)


@router.post("/timers/{timer_id}/stop")
def stop(ctx: Ctx, timer_id: int):
    timer = ctx.session.get(Timer, timer_id)
    if timer is None:
        raise HTTPException(status_code=404, detail="No such timer")
    timer_service.stop(ctx.session, timer, ctx.now)
    ctx.session.commit()
    return RedirectResponse("/", status_code=303)
