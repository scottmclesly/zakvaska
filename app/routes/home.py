"""The dashboard: one card per jar, the ones needing attention first."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from app.routes.deps import ViewContext, get_view_context
from app.services import (
    charts,
    demo as demo_service,
    followalong,
    jars as jar_service,
    kitchen_clock,
    timers as timer_service,
    plan as plan_service,
    box as box_service,
    rise_compare,
)
from app.templates_env import render

router = APIRouter()

Ctx = Annotated[ViewContext, Depends(get_view_context)]


@router.api_route("/", methods=["GET", "HEAD"], response_class=HTMLResponse)
def home(request: Request, ctx: Ctx) -> HTMLResponse:
    cards = jar_service.dashboard(ctx.session, ctx.now)
    # Two jars side by side is the point of the notebook (CLAUDE.md), so
    # the dashboard overlays them rather than making you open each one.
    rise = charts.rise_chart(
        jar_service.rise_series(ctx.session, [card.jar for card in cards]),
        tz=ctx.tz,
    )
    # Stacked ribbons on one time axis: the jars can be read against each
    # other, and a feed planned at four in the morning is visible as such.
    feeding_ribbon, plans = plan_service.build_ribbon(
        ctx.session, [card.jar for card in cards], now=ctx.now, tz=ctx.tz
    )
    # A loaf underway is the other thing worth knowing at a glance. Read
    # only: the same Now view the bake's own page works out.
    underway = []
    for bake in followalong.live_bakes(ctx.session):
        view = None
        if followalong.has_plan(bake):
            view = followalong.now_view(
                bake,
                now=ctx.now,
                busy=followalong.busy_for(
                    ctx.session, bake, now=ctx.now, tz=ctx.tz
                ),
            )
        underway.append({"bake": bake, "view": view})
    return render(
        request=request,
        ctx=ctx,
        name="home.html",
        context={
            "title": "zakvaska",
            "cards": cards,
            "rise_chart": rise,
            "ribbon": feeding_ribbon,
            "plans": plans,
            "clock": kitchen_clock.read(
                ctx.session, now=ctx.now, tz=ctx.tz, cards=cards, plans=plans, underway=underway
            ),
            "timer_presets": timer_service.PRESETS,
            # The proofing box, once it has ever reported.
            "box": box_service.glance(ctx.session, ctx.now),
            # Each jar's level as the box reads it now, for the shelf.
            "rises": {card.jar.id: box_service.rise_now(ctx.session, card.jar, ctx.now) for card in cards},
            # What the plan projected against what the box saw, for comparison.
            "compare": rise_compare.compare(ctx.session, [card.jar for card in cards], now=ctx.now, tz=ctx.tz),
            # Just fed, and the level they were fed at not known yet.
            "settling": {card.jar.id for card in cards if box_service.settling(ctx.session, card.jar, ctx.now)},
            # Offered on the empty shelf only, and only until the first jar.
            "demo_offer": not cards and demo_service.can_load(ctx.session),
            "archived": [
                jar
                for jar in jar_service.list_jars(ctx.session, include_archived=True)
                if jar.archived
            ],
        },
    )
