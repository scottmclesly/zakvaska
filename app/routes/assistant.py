"""Settings → AI assistant: how to connect Claude (or another MCP client) to
this notebook, and whether one has; and the "Use in Zakvaska" card, which
sets up the assistant panel (a provider, a key, a model).

The endpoint itself is `app/routes/mcp.py`; this page only says how to reach
it. Everything here is under `/settings`, which a paired phone is never
served (`lan.LOCAL_ONLY`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from app import lan
from app.config import get_settings
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
import calendar

from app.services.assistant import bundle, chat, nudges, providers, server, tools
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


@dataclass(frozen=True)
class Agent:
    """One more assistant's card: where its setting goes, and what to put
    there. Every one of these was checked against the app's own documentation
    (linked from its card) on 2026-12-10; each connects to /mcp directly over
    HTTP, so none needs the Claude Desktop relay."""

    key: str
    name: str
    where: str
    snippet: str
    doc: str
    command: str = ""
    note: str = ""


def more_agents(url: str, token: str | None) -> list[Agent]:
    """Gemini CLI, Codex, Windsurf (now Devin Desktop), Zed and LM Studio."""
    bearer = f"Bearer {token}" if token else None

    def server(**fields) -> dict:
        if bearer:
            fields["headers"] = {"Authorization": bearer}
        return fields

    def as_json(doc: dict) -> str:
        return json.dumps(doc, indent=2)

    gemini_cmd = f"gemini mcp add --transport http --scope user zakvaska {url}"
    if bearer:
        gemini_cmd += f' --header "Authorization: {bearer}"'

    codex_toml = f'[mcp_servers.zakvaska]\nurl = "{url}"'
    if bearer:
        codex_toml += f'\nhttp_headers = {{ "Authorization" = "{bearer}" }}'
    # Codex's command takes a token only from an environment variable, so
    # with a token the file is the one way to give it.
    codex_cmd = "" if bearer else f"codex mcp add zakvaska --url {url}"

    return [
        Agent(
            key="gemini",
            name="Gemini CLI",
            command=gemini_cmd,
            where="or in ~/.gemini/settings.json",
            snippet=as_json({"mcpServers": {"zakvaska": server(httpUrl=url)}}),
            doc="https://geminicli.com/docs/tools/mcp-server/",
            note=(
                "The key is httpUrl: in Gemini CLI a plain url means the older "
                "SSE transport. Check it with gemini mcp list."
            ),
        ),
        Agent(
            key="codex",
            name="Codex (CLI, IDE extension and the ChatGPT desktop app)",
            command=codex_cmd,
            where="or in ~/.codex/config.toml" if codex_cmd else "In ~/.codex/config.toml",
            snippet=codex_toml,
            doc="https://learn.chatgpt.com/docs/extend/mcp?surface=cli",
            note=(
                "The three share this one setting. Restart the app or the "
                "extension after changing it. ChatGPT on the web cannot use it."
            ),
        ),
        Agent(
            key="windsurf",
            name="Windsurf (now Devin Desktop)",
            command=f"devin mcp add -s user zakvaska {url}" if not bearer else "",
            where=(
                "or in ~/.config/devin/mcp_config.json "
                "(Windows: %APPDATA%\\devin\\mcp_config.json)"
                if not bearer else
                "In ~/.config/devin/mcp_config.json "
                "(Windows: %APPDATA%\\devin\\mcp_config.json)"
            ),
            snippet=as_json({"mcpServers": {"zakvaska": server(url=url, transport="http")}}),
            doc="https://docs.devin.ai/desktop/cascade/mcp",
            note=(
                "Or in the app: Customize → MCPs, install for This computer, "
                "and switch it on. It asks before each tool call."
            ),
        ),
        Agent(
            key="zed",
            name="Zed",
            where="In Zed's settings.json (zed: open settings file), at the top level",
            snippet=as_json({"context_servers": {"zakvaska": server(url=url)}}),
            doc="https://zed.dev/docs/ai/mcp",
            note=(
                "Or Settings → AI → MCP Servers → Add Server → Add Remote "
                "Server. A green dot means it is connected."
            ),
        ),
        Agent(
            key="lmstudio",
            name="LM Studio",
            where=(
                "In mcp.json (Program tab → Install → Edit mcp.json; "
                "the file is ~/.lmstudio/mcp.json)"
            ),
            snippet=as_json({"mcpServers": {"zakvaska": server(url=url)}}),
            doc="https://lmstudio.ai/docs/app/mcp",
            note=(
                "Needs LM Studio 0.3.17 or later. If the file already has other "
                "servers, add only the zakvaska entry inside mcpServers. It "
                "starts when the file is saved."
            ),
        ),
    ]


def panel_context(ctx: ViewContext) -> dict:
    """What the "Use in Zakvaska" card shows. Never the key: its last four."""
    cfg = chat.config(ctx.session)
    return {
        "panel": cfg,
        "providers": list(providers.PROVIDERS.values()),
        "compatible_bases": providers.COMPATIBLE_BASES,
        "panel_spend": spend(ctx),
        "nudges_on": nudges.enabled(ctx.session),
        "nudge_cap": nudges.cap(ctx.session),
        "nudges_today": nudges.used_today(ctx.session, ctx.now),
    }


def spend(ctx: ViewContext) -> dict:
    """This month's tokens, from what the providers reported, and what they
    come to at the providers' list prices (providers.PRICES), so far and at
    this rate by the month's end. Only an estimate: the bill is the
    provider's."""
    local = ctx.now.astimezone(ctx.tz)
    used = chat.usage_for(ctx.session, f"{local:%Y-%m}")
    calls = sum(row[2] for row in used.values())
    tokens_in = sum(row[0] for row in used.values())
    tokens_out = sum(row[1] for row in used.values())
    dollars = 0.0
    priced = False
    unpriced = []
    for model, (t_in, t_out, _n) in sorted(used.items()):
        price = providers.PRICES.get(model)
        if price is None:
            if t_in or t_out:
                unpriced.append(model)
            continue
        priced = True
        dollars += t_in / 1e6 * price[0] + t_out / 1e6 * price[1]
    days = calendar.monthrange(local.year, local.month)[1]
    elapsed = max(1.0, local.day - 1 + local.hour / 24)
    return {
        "calls": calls,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "dollars": dollars,
        "priced": priced,
        "month_end": dollars / elapsed * days,
        "unpriced": unpriced,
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
        "agents": more_agents(url, token),
        "tool_count": len(tools.REGISTRY),
        **panel_context(ctx),
    }


@router.get("", response_class=HTMLResponse)
def assistant_page(request: Request, ctx: Ctx) -> HTMLResponse:
    return render(
        request=request, ctx=ctx, name="settings/assistant.html",
        context=_context(request, ctx),
    )


@router.post("/panel")
def assistant_panel_save(
    request: Request,
    ctx: Ctx,
    provider: Annotated[str, Form()] = "anthropic",
    model: Annotated[str, Form()] = "",
    base_url: Annotated[str, Form()] = "",
    key: Annotated[str, Form()] = "",
    forget_key: Annotated[str | None, Form()] = None,
    enabled: Annotated[str | None, Form()] = None,
    nudges_on: Annotated[str | None, Form()] = None,
    nudge_cap: Annotated[str, Form()] = "",
):
    """Keep the panel's provider, model and key.

    The key box always arrives empty, because the page never holds the
    saved key: a blank keeps it, and forgetting it is its own tick box.
    """
    try:
        cap = nudges.clean_cap(nudge_cap)
        chat.save_config(
            ctx.session,
            provider=provider,
            model=model,
            base_url=base_url,
            key=key,
            enabled=f.checkbox(enabled),
            forget_key=f.checkbox(forget_key),
            nudges=f.checkbox(nudges_on),
            nudge_cap=cap,
        )
    except chat.ConfigError as exc:
        ctx.session.rollback()
        context = _context(request, ctx)
        context["panel_errors"] = [str(exc)]
        return render(
            request=request, ctx=ctx, name="settings/assistant.html",
            context=context, status_code=400,
        )
    ctx.session.commit()
    return RedirectResponse("/settings/assistant#use-in-zakvaska", status_code=303)


@router.post("/panel/check", response_class=HTMLResponse)
def assistant_panel_check(request: Request, ctx: Ctx) -> HTMLResponse:
    """One small request with the saved settings, to see that they work.

    Works with the switch off, so it can be tried first. Answers the line
    that says how it went.
    """
    cfg = chat.config(ctx.session)
    missing = cfg.missing
    if missing:
        outcome = {"ok": False, "message": missing}
    else:
        try:
            said = chat.check(cfg)
        except providers.ProviderError as exc:
            outcome = {"ok": False, "message": str(exc)}
        else:
            outcome = {"ok": True, "message": f"It works. {cfg.model_or_default} said: {said}"}
    if request.headers.get("HX-Request"):
        return render(
            request=request, ctx=ctx, name="settings/assistant_check.html",
            context={"panel_check": outcome},
        )
    context = _context(request, ctx)
    context["panel_check"] = outcome
    return render(request=request, ctx=ctx, name="settings/assistant.html", context=context)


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
