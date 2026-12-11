"""Settings → AI assistant: how to connect Claude (or another MCP client) to
this notebook, and whether one has.

The endpoint itself is `app/routes/mcp.py`; this page only says how to reach
it. Everything here is under `/settings`, which a paired phone is never
served (`lan.LOCAL_ONLY`).
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import lan
from app.config import get_settings
from app.routes.deps import ViewContext, get_view_context
from app.services.assistant import bundle, server, tools
from app.templates_env import render

router = APIRouter(prefix="/settings/assistant")

Ctx = Annotated[ViewContext, Depends(get_view_context)]

#: How long ago "connected" still reads as now: the note is written at most
#: once a minute (server.SEEN_EVERY_S), so a little more than that.
RECENT_S = 5 * 60


def port_of(request: Request) -> int:
    """The port this notebook was reached on.

    The desktop app takes another port when 8420 is in use, and Docker can
    publish the app on any port, so the address the page was opened on is
    the one to give out; the configured port is only the fallback.
    """
    return request.url.port or get_settings().port


def endpoint_url(request: Request) -> str:
    """The address an assistant on this computer should use.

    Loopback always, unless the notebook answers the whole network, where
    the address the page was opened on works from another computer too.
    """
    host = "127.0.0.1"
    if lan.main_is_open() and request.url.hostname:
        host = request.url.hostname
        if ":" in host:
            host = f"[{host}]"
    return f"http://{host}:{port_of(request)}/mcp"


def _status(ctx: ViewContext) -> dict:
    name, seen = server.last_client(ctx.session)
    at = None
    if seen:
        try:
            at = datetime.fromisoformat(seen)
        except ValueError:
            at = None
    recent = at is not None and (ctx.now - at).total_seconds() <= RECENT_S
    return {"client": name, "seen_at": at, "recent": recent}


def snippets(url: str, token: str | None) -> dict[str, str]:
    """What to paste where: Claude Code's command and two JSON configs."""
    headers = {"Authorization": f"Bearer {token}"} if token else None
    claude = f"claude mcp add --transport http zakvaska {url}"
    if token:
        claude += f' --header "Authorization: Bearer {token}"'

    cursor: dict = {"url": url}
    vscode: dict = {"type": "http", "url": url}
    if headers:
        cursor["headers"] = headers
        vscode["headers"] = headers
    return {
        "claude_code": claude,
        "cursor": json.dumps({"mcpServers": {"zakvaska": cursor}}, indent=2),
        "vscode": json.dumps({"servers": {"zakvaska": vscode}}, indent=2),
    }


def _context(request: Request, ctx: ViewContext) -> dict:
    needs_token = lan.main_is_open()
    token = server.token(ctx.session) if needs_token else None
    url = endpoint_url(request)
    return {
        "title": "AI assistant",
        "url": url,
        "port": port_of(request),
        "needs_token": needs_token,
        "token": token,
        "status": _status(ctx),
        "snippets": snippets(url, token),
        "tool_count": len(tools.REGISTRY),
    }


@router.get("", response_class=HTMLResponse)
def assistant_page(request: Request, ctx: Ctx) -> HTMLResponse:
    return render(
        request=request, ctx=ctx, name="settings/assistant.html",
        context=_context(request, ctx),
    )


@router.get("/status", response_class=HTMLResponse)
def assistant_status(request: Request, ctx: Ctx) -> HTMLResponse:
    """The connection card alone, for the page to refresh."""
    return render(
        request=request, ctx=ctx, name="settings/assistant_status.html",
        context={"status": _status(ctx), "url": endpoint_url(request)},
    )


@router.post("/token")
def assistant_new_token(ctx: Ctx) -> RedirectResponse:
    """Throw the token away and make another; only offered when one is used."""
    if lan.main_is_open():
        server.new_token(ctx.session)
    return RedirectResponse("/settings/assistant#token", status_code=303)


@router.get("/" + bundle.FILENAME)
def assistant_bundle(request: Request) -> Response:
    """The Claude Desktop extension, with this notebook's port as its default."""
    return Response(
        content=bundle.build(port=port_of(request)),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{bundle.FILENAME}"',
            "Cache-Control": "no-store",
        },
    )
