"""The tools and the prompt, as a Model Context Protocol server.

Built on the official `mcp` package's low-level `Server`, so the tools stay
exactly as `tools.REGISTRY` describes them: no second description of any
of them is written here. Each call runs on a worker thread with its own
database session, because the services are synchronous SQLAlchemy and the
endpoint is served on the app's event loop.

Also here: the access token wanted when the notebook answers the network
(`ZAKVASKA_HOST=0.0.0.0`), and the note of which assistant connected last.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
import time
from typing import Any

import anyio
import mcp_types as types
from mcp.server.lowlevel import Server
from sqlalchemy.orm import Session

from app import __version__
from app.db import get_sessionmaker
from app.models.base import utcnow
from app.services import settings_store
from app.services.assistant import prompts, tools

log = logging.getLogger("zakvaska.assistant")

#: Settings keys. The token is a secret (`SECRET_SETTINGS`): never logged,
#: never exported, rendered only on the settings page of this computer.
TOKEN_KEY = "mcp_token"
LAST_CLIENT_KEY = "mcp_last_client"
LAST_SEEN_KEY = "mcp_last_seen"

#: The last-seen time is written at most this often, so an assistant
#: calling ten tools in a row is one write, not ten.
SEEN_EVERY_S = 60.0

INSTRUCTIONS = (
    "Zakvaska is one baker's lab notebook: sourdough starter jars and their "
    "feedings, versioned recipes in baker's percentages, and bakes followed "
    "step by step. Call whats_happening first. Times are the kitchen's own "
    "clock (its zone is in whats_happening); weights and temperatures come "
    "back in the units the baker reads, and amounts may be written out "
    "(\"50 g\", \"1/4 cup\"). Write only what the baker has told you "
    "happened, and correct an entry only when the baker says it is wrong; "
    "nothing can be deleted from here."
)


# --- The token ---------------------------------------------------------------


def token(session: Session) -> str:
    """The access token, made the first time it is asked for."""
    stored = settings_store.get_setting(session, TOKEN_KEY)
    if stored:
        return stored
    made = secrets.token_urlsafe(32)
    settings_store.set_setting(session, TOKEN_KEY, made)
    session.commit()
    return made


def new_token(session: Session) -> str:
    """Throw the old token away: every assistant given it must be given the
    new one."""
    made = secrets.token_urlsafe(32)
    settings_store.set_setting(session, TOKEN_KEY, made)
    session.commit()
    return made


def token_matches(session: Session, offered: str | None) -> bool:
    stored = settings_store.get_setting(session, TOKEN_KEY)
    if not stored or not offered:
        return False
    return hmac.compare_digest(stored.encode(), offered.encode())


# --- Who connected -----------------------------------------------------------


class _Seen:
    """When the last-seen note was last written, so it is written seldom."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.at = 0.0
        self.name: str | None = None

    def due(self, name: str | None) -> bool:
        with self.lock:
            moment = time.monotonic()
            if name is not None and name != self.name:
                self.name = name
            elif moment - self.at < SEEN_EVERY_S:
                return False
            self.at = moment
            return True

    def reset(self) -> None:
        with self.lock:
            self.at, self.name = 0.0, None


seen = _Seen()


def record_client(name: str | None) -> None:
    """Write down that an assistant connected, and what it called itself."""
    if not seen.due(name):
        return
    try:
        with get_sessionmaker()() as session:
            if name:
                settings_store.set_setting(session, LAST_CLIENT_KEY, name[:120])
            settings_store.set_setting(session, LAST_SEEN_KEY, utcnow().isoformat())
            session.commit()
    except Exception:  # a note about a visit must never fail the visit
        log.exception("could not note the assistant's visit")


def last_client(session: Session) -> tuple[str | None, str | None]:
    """The last assistant's name, and when it was last heard from (UTC ISO)."""
    return (
        settings_store.get_setting(session, LAST_CLIENT_KEY) or None,
        settings_store.get_setting(session, LAST_SEEN_KEY) or None,
    )


def _client_name(ctx: Any) -> str | None:
    info = None
    if ctx.method == "initialize":
        info = (ctx.params or {}).get("clientInfo")
    else:
        params = getattr(ctx.session, "client_params", None)
        if params is not None and params.client_info is not None:
            info = {
                "name": params.client_info.name,
                "version": params.client_info.version,
            }
    if not isinstance(info, dict) or not isinstance(info.get("name"), str):
        return None
    version = info.get("version")
    return f"{info['name']} {version}".strip() if isinstance(version, str) else info["name"]


async def _note_visit(ctx: Any, call_next: Any) -> Any:
    if ctx.request_id is not None:
        await anyio.to_thread.run_sync(record_client, _client_name(ctx))
    return await call_next(ctx)


# --- The protocol ------------------------------------------------------------


def _annotations(one: tools.Tool) -> types.ToolAnnotations:
    return types.ToolAnnotations(
        title=one.title,
        read_only_hint=one.read_only,
        # Nothing here deletes, archives or overwrites what happened.
        destructive_hint=False,
        idempotent_hint=one.idempotent,
        # The notebook is a closed world: no tool reaches anything outside it.
        open_world_hint=False,
    )


def tool_list() -> list[types.Tool]:
    return [
        types.Tool(
            name=one.name,
            title=one.title,
            description=one.description,
            input_schema=one.input_schema,
            annotations=_annotations(one),
        )
        for one in tools.REGISTRY.values()
    ]


def run_tool(name: str, arguments: dict[str, Any] | None) -> types.CallToolResult:
    """One call, start to finish, on whatever thread it is given."""
    try:
        with get_sessionmaker()() as session:
            answer = tools.call(name, arguments, session=session)
    except tools.ToolError as exc:
        return types.CallToolResult(
            content=[types.TextContent(text=str(exc))], is_error=True
        )
    except Exception:
        log.exception("tool %s failed", name)
        return types.CallToolResult(
            content=[
                types.TextContent(
                    text="Something went wrong in the notebook and nothing was "
                    "written. The app's log says what."
                )
            ],
            is_error=True,
        )
    return types.CallToolResult(
        content=[
            types.TextContent(text=json.dumps(answer, ensure_ascii=False, default=str))
        ],
        structured_content=answer,
    )


def get_prompt(name: str, arguments: dict[str, str] | None) -> types.GetPromptResult:
    if name != prompts.BAKE_COACH.name:
        raise tools.ToolError(f"There is no prompt called {name!r}.")
    with get_sessionmaker()() as session:
        description, text = prompts.bake_coach(session, arguments)
        session.rollback()
    return types.GetPromptResult(
        description=description,
        messages=[
            types.PromptMessage(role="user", content=types.TextContent(text=text))
        ],
    )


async def _list_tools(ctx, params) -> types.ListToolsResult:
    return types.ListToolsResult(tools=tool_list())


async def _call_tool(ctx, params) -> types.CallToolResult:
    return await anyio.to_thread.run_sync(run_tool, params.name, params.arguments)


async def _list_prompts(ctx, params) -> types.ListPromptsResult:
    return types.ListPromptsResult(
        prompts=[
            types.Prompt(
                name=one.name,
                title=one.title,
                description=one.description,
                arguments=[
                    types.PromptArgument(
                        name=arg.name, description=arg.description, required=arg.required
                    )
                    for arg in one.arguments
                ],
            )
            for one in prompts.PROMPTS.values()
        ]
    )


async def _get_prompt(ctx, params) -> types.GetPromptResult:
    from mcp.shared.exceptions import MCPError

    try:
        return await anyio.to_thread.run_sync(get_prompt, params.name, params.arguments)
    except tools.ToolError as exc:
        raise MCPError(code=types.INVALID_PARAMS, message=str(exc)) from None


def build() -> Server:
    """A fresh server. One per app lifespan, with the endpoint's manager."""
    server = Server(
        "zakvaska",
        version=__version__,
        title="Zakvaska",
        description="A sourdough baking lab notebook: jars, feedings, recipes and bakes.",
        instructions=INSTRUCTIONS,
        website_url="https://github.com/scottmclesly/zakvaska",
        on_list_tools=_list_tools,
        on_call_tool=_call_tool,
        on_list_prompts=_list_prompts,
        on_get_prompt=_get_prompt,
    )
    server.middleware.append(_note_visit)
    return server
