"""`/tap`: the one link on the counter's phone tap tag.

The counter node writes `http://<this notebook>/tap` onto its ST25DV64
(firmware `src/st25dv.cpp`); a phone held to the tag opens it. A paired
phone is sent on at once to wherever the counter says it is wanted
(`services/tap.py`). A phone that is not paired is shown how to ask, and
once a person at the notebook allows it, it is paired and sent on the same
way: the tap carries on where it was going.

The network listener lets an unpaired phone reach these three addresses and
nothing more (`app/lan.py`). On the notebook's own computer, and where the
app already answers the whole network, there is no pairing to do.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.routes.deps import ViewContext, get_view_context
from app.services import devices
from app.services import tap as tap_service
from app.templates_env import templates

router = APIRouter()

Ctx = Annotated[ViewContext, Depends(get_view_context)]

UNPAIRED = "zakvaska.unpaired"


def _unpaired(request: Request) -> bool:
    """Let in by the door as a phone with no cookie (app/lan.py)."""
    return bool(request.scope.get(UNPAIRED))


def _page(request: Request, state: str, code: str | None = None, status_code: int = 200) -> HTMLResponse:
    page = templates.TemplateResponse(
        request=request, name="tap_pair.html", context={"state": state, "code": code},
        status_code=status_code,
    )
    page.headers["Cache-Control"] = "no-store"
    page.headers["Referrer-Policy"] = "same-origin"
    return page


def _go_on(ctx: ViewContext) -> RedirectResponse:
    answer = RedirectResponse(tap_service.destination(ctx.session, ctx.now), status_code=303)
    answer.headers["Cache-Control"] = "no-store"
    return answer


def _unpaired_answer(request: Request, ctx: ViewContext):
    secret = request.cookies.get(devices.REQUEST_COOKIE)
    state, code = devices.requests.state(secret)
    if state == "allowed":
        cookie = devices.requests.spend(ctx.session, secret, ctx.now)
        if cookie is not None:
            ctx.session.commit()
            # Paired: straight on to where the tap was going.
            answer = RedirectResponse("/tap", status_code=303)
            answer.set_cookie(devices.COOKIE, cookie, max_age=devices.COOKIE_MAX_AGE, path="/",
                              httponly=True, samesite="lax")
            answer.delete_cookie(devices.REQUEST_COOKIE, path="/tap")
            return answer
    return _page(request, state if state == "waiting" else "ask", code)


@router.get("/tap")
def tap(request: Request, ctx: Ctx):
    if _unpaired(request):
        return _unpaired_answer(request, ctx)
    return _go_on(ctx)


@router.get("/tap/pair")
def tap_pair_status(request: Request, ctx: Ctx):
    if _unpaired(request):
        return _unpaired_answer(request, ctx)
    return _go_on(ctx)


@router.post("/tap/pair")
def tap_pair_ask(request: Request, ctx: Ctx, name: Annotated[str, Form()] = ""):
    """The phone asks to be paired. A yes is given at the notebook."""
    if not _unpaired(request):
        return _go_on(ctx)
    asked = devices.requests.ask(name)
    if asked is None:
        return _page(request, "full", status_code=429)
    secret, _code = asked
    answer = RedirectResponse("/tap", status_code=303)
    answer.set_cookie(devices.REQUEST_COOKIE, secret, max_age=int(devices.REQUEST_TTL_S), path="/tap",
                      httponly=True, samesite="lax")
    return answer
