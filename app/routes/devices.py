"""Settings → Devices, and the page a phone opens to be paired.

Phone notifications (ntfy) are a section of the Devices page too; their
forms post to `/settings/push`, in routes/settings.py, which answers with
this page.

Two halves that never meet on one listener. **Settings → Devices** is at
`/settings/devices`, which the network listener serves to nobody
(`lan.LOCAL_ONLY`): only a person at the notebook can switch phone access
on, show a pairing code or revoke a phone. **`/pair/<token>`** is what the
code in the QR opens on the phone, and is the one page the network
listener serves to a browser with no cookie.

A token is not spent by being looked at. Phone cameras and link previews
fetch an address before anyone has agreed to anything, so the GET only
asks what to call the phone; it is the form's POST that spends the token
and sets the cookie (`services/devices.py`).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app import lan
from app.models.device import Device
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import devices, qr
from app.services import push as push_service
from app.templates_env import render, templates

router = APIRouter()

Ctx = Annotated[ViewContext, Depends(get_view_context)]

PAGE = "/settings/devices"


def _qr(text: str | None) -> dict | None:
    grid = qr.matrix(text) if text else None
    if grid is None:
        return None
    path, side = qr.svg_path(grid)
    return {"path": path, "side": side, "url": text}


def push_context(ctx: ViewContext) -> dict:
    """What the phone section shows. The token is not in it: the page says
    only whether one is saved."""
    cfg = push_service.config(ctx.session)
    # The QR holds the plain https address. An iPhone's camera reads an
    # `ntfy://` address as "No data"; only Android's ntfy app answers to it.
    grid = qr.matrix(cfg.publish_url) if cfg.topic else None
    path, side = qr.svg_path(grid) if grid else ("", 0)
    return {
        "enabled": cfg.enabled,
        "server": cfg.server,
        "topic": cfg.topic,
        # Offered, not saved: nothing is written by looking at the page.
        "suggested_topic": "" if cfg.topic else push_service.suggest_topic(),
        "has_token": cfg.has_token,
        "base_url": cfg.base_url,
        "app_link": cfg.app_link if cfg.topic else "",
        # The ntfy app has to be told the server only when it is not its own.
        "own_server": cfg.server != push_service.DEFAULT_SERVER,
        "web_link": cfg.publish_url if cfg.topic else "",
        "qr_path": path,
        "qr_side": side,
        "failure": push_service.last_failure(ctx.session),
    }


def page(request: Request, ctx: ViewContext, *, token: str | None = None,
         error: str | None = None, errors: list[str] | None = None,
         push_test: dict | None = None, status_code: int = 200) -> HTMLResponse:
    status = lan.phone_status(ctx.session)
    by_name, by_ip = lan.pair_urls(status, token) if token else (None, None)
    return render(
        request=request,
        ctx=ctx,
        name="settings/devices.html",
        context={
            "title": "Devices",
            "tab": "devices",
            "phone": status,
            "devices": devices.all_devices(ctx.session),
            "asking": devices.requests.waiting(),
            "pairing": token is not None,
            # The name first; a phone that cannot find a `.local` name
            # (older Android) has the number to fall back on.
            "qr_main": _qr(by_name or by_ip),
            "qr_other": _qr(by_ip) if by_name else None,
            "minutes": int(devices.TOKEN_TTL.total_seconds() // 60),
            "error": error,
            "push": push_context(ctx),
            "push_test": push_test,
            "errors": errors or [],
        },
        status_code=status_code,
    )


@router.get(PAGE, response_class=HTMLResponse)
def devices_page(request: Request, ctx: Ctx) -> HTMLResponse:
    return page(request, ctx)


@router.post(f"{PAGE}/access")
def set_access(request: Request, ctx: Ctx, enabled: Annotated[str | None, Form()] = None):
    """Let paired phones in, or stop. Made so before this returns."""
    try:
        lan.switch_phone(ctx.session, f.checkbox(enabled))
    except lan.LanError as exc:
        return page(request, ctx, error=str(exc), status_code=503)
    return RedirectResponse(PAGE, status_code=303)


@router.post(f"{PAGE}/pair", response_class=HTMLResponse)
def pair_a_phone(request: Request, ctx: Ctx) -> HTMLResponse:
    """Make a token and show it, once, as QR codes. Not a redirect: the
    token is in this answer and nowhere else, so reloading makes another."""
    if not lan.phone_status(ctx.session).up:
        return page(request, ctx, error="Switch phone access on first.", status_code=409)
    token = devices.new_token(ctx.session, ctx.now)
    ctx.session.commit()
    answer = page(request, ctx, token=token)
    answer.headers["Cache-Control"] = "no-store"
    return answer


def _device(ctx: ViewContext, device_id: int) -> Device:
    device = ctx.session.get(Device, device_id)
    if device is None or device.revoked_at is not None:
        raise HTTPException(status_code=404, detail="No such device")
    return device


@router.post(f"{PAGE}/asking/{{key}}/{{answer}}")
def answer_asking(key: str, answer: str):
    """Allow or refuse a phone that asked from the counter's tap tag."""
    if answer not in ("allow", "refuse") or not devices.requests.answer(key, answer == "allow"):
        raise HTTPException(status_code=404, detail="No such request")
    return RedirectResponse(PAGE, status_code=303)


@router.post(f"{PAGE}/{{device_id}}/revoke")
def revoke(ctx: Ctx, device_id: int):
    devices.revoke(ctx.session, _device(ctx, device_id), ctx.now)
    ctx.session.commit()
    return RedirectResponse(PAGE, status_code=303)


@router.post(f"{PAGE}/{{device_id}}/rename")
def rename(ctx: Ctx, device_id: int, name: Annotated[str, Form()] = ""):
    devices.rename(ctx.session, _device(ctx, device_id), name)
    ctx.session.commit()
    return RedirectResponse(PAGE, status_code=303)


# --- on the phone ---------------------------------------------------------------------


def _pair_page(request: Request, *, token: str | None, status_code: int = 200) -> HTMLResponse:
    """Its own small page, with its styles in it: a phone that is not paired
    yet is served nothing else, the stylesheet included."""
    page = templates.TemplateResponse(
        request=request, name="pair.html", context={"token": token}, status_code=status_code
    )
    page.headers["Cache-Control"] = "no-store"
    page.headers["Referrer-Policy"] = "same-origin"
    return page


@router.get("/pair/{token}", response_class=HTMLResponse)
def pair_form(request: Request, ctx: Ctx, token: str) -> HTMLResponse:
    """Ask what to call this phone. Spends nothing: see the module's note."""
    if lan.main_is_open() or not lan.phone_wanted(ctx.session):
        raise HTTPException(status_code=404)
    if not devices.token_is_good(ctx.session, token, ctx.now):
        return _pair_page(request, token=None, status_code=410)
    return _pair_page(request, token=token)


@router.post("/pair/{token}")
def pair(request: Request, ctx: Ctx, token: str, name: Annotated[str, Form()] = ""):
    """Spend the token: this browser becomes a paired device."""
    if lan.main_is_open() or not lan.phone_wanted(ctx.session):
        raise HTTPException(status_code=404)
    cookie = devices.redeem(ctx.session, token, name, ctx.now)
    if cookie is None:
        return _pair_page(request, token=None, status_code=410)
    ctx.session.commit()
    answer = RedirectResponse("/", status_code=303)
    answer.set_cookie(
        devices.COOKIE, cookie, max_age=devices.COOKIE_MAX_AGE, path="/",
        httponly=True, samesite="lax",
    )
    return answer
