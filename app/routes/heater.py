"""The proofing box's heater: its one form.

`/box/heater` (Settings, Proofing box) shows `partials/heater_panel.html`,
and that panel posts here. Whatever is typed, the answer is a redirect back: a bad
value is not saved, the one before it is kept, and the panel says what was
wrong (the message is held in memory by `services/heater.py`).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import heater, settings_store, shelly
from app.services.units import format_temp, temp_to_celsius
from app.templates_env import render

router = APIRouter(prefix="/box")

Ctx = Annotated[ViewContext, Depends(get_view_context)]


@router.get("/heater", response_class=HTMLResponse)
def heater_page(request: Request, ctx: Ctx) -> HTMLResponse:
    return render(
        request=request, ctx=ctx, name="box/heater.html",
        context={"title": "The box's heater", "heater": heater.panel(ctx.session, ctx.now)},
    )


@router.post("/heater")
def save_heater(
    ctx: Ctx,
    enabled: Annotated[str | None, Form()] = None,
    ip: Annotated[str, Form()] = "",
    target: Annotated[str, Form()] = "",
) -> RedirectResponse:
    """The switch, the plug's address, and a target to hold instead of the
    schedule's. The target is typed in the unit on display."""
    session = ctx.session
    before = heater.config(session)
    errors: list[str] = []

    address = before.ip
    if not ip.strip():
        address = ""
    else:
        try:
            address = shelly.clean_address(ip)
        except shelly.ShellyError as exc:
            errors.append(str(exc))

    override = "" if before.override_c is None else f"{before.override_c:.2f}"
    try:
        typed = f.opt_float(target, field="The target")
        celsius = temp_to_celsius(typed, ctx.temp_unit)
        if celsius is None:
            override = ""
        elif heater.MIN_TARGET_C <= celsius <= heater.MAX_TARGET_C:
            override = f"{celsius:.2f}"
        else:
            low = format_temp(heater.MIN_TARGET_C, ctx.temp_unit)
            high = format_temp(heater.MAX_TARGET_C, ctx.temp_unit)
            errors.append(f"The target must be between {low} and {high}")
    except ValueError as exc:
        errors.append(str(exc))

    # Off is always taken: it is the safe direction. On is taken only from
    # a form with nothing wrong in it and a plug to switch.
    switch_on = f.checkbox(enabled)
    if switch_on and not address and not errors:
        errors.append("The heater needs the plug's address before it can be switched on")
    if switch_on and errors:
        switch_on = before.enabled and bool(address)

    settings_store.set_setting(session, "heater_shelly_ip", address)
    settings_store.set_setting(session, "heater_target_c", override)
    settings_store.set_setting(session, "heater_enabled", "1" if switch_on else "0")
    session.commit()
    heater.set_form_error(". ".join(errors) if errors else None)

    if not switch_on:
        # One OFF now, if we had it on, rather than at the next tick.
        heater.tick(session, ctx.now)
    return RedirectResponse("/box/heater", status_code=303)
