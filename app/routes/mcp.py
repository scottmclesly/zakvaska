"""`/mcp`: the notebook as a Model Context Protocol server, for AI assistants.

Streamable HTTP, stateless, answered as plain JSON: every request stands on
its own, which is what both the 2025-11-25 handshake and the 2026-07-28
stateless protocol want, and the SDK's session manager tells the two apart
by the request's protocol-version header. The tools and the prompt are in
`app/services/assistant/`.

Who gets in, decided here before the SDK sees anything:

* **This computer, when the notebook listens only to it** (the default,
  `ZAKVASKA_HOST=127.0.0.1`): a request from a loopback address, sent to a
  loopback host name. A page from any website that tries to reach it from a
  browser on this machine is turned away by its `Origin`, and a phone or a
  node on the network never reaches this route at all: `/mcp` is in
  `lan.LOCAL_ONLY`, and the network door lets nothing else through.
* **Anyone with the token, when the notebook answers the network**
  (`ZAKVASKA_HOST=0.0.0.0`, the Docker image): a bearer token, made on
  first use and shown on the settings page of the notebook. Nothing without
  it, this machine included.
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import AsyncIterator

import anyio
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.routing import Route

from app import lan
from app.db import get_sessionmaker
from app.services.assistant import server as mcp_server

log = logging.getLogger("zakvaska.mcp")

PATH = "/mcp"

_LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]", "::1")


def _header(scope: dict, name: bytes) -> str | None:
    for key, value in scope.get("headers") or ():
        if key == name:
            return value.decode("latin-1")
    return None


def _host_name(value: str | None) -> str | None:
    """The name in a Host header or an origin, without scheme or port."""
    if not value:
        return None
    value = value.split("://", 1)[-1].split("/", 1)[0]
    if value.startswith("["):
        return value.split("]", 1)[0] + "]"
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def _bearer(scope: dict) -> str | None:
    raw = _header(scope, b"authorization") or ""
    kind, _, value = raw.partition(" ")
    return value.strip() if kind.lower() == "bearer" and value.strip() else None


def admits(scope: dict) -> tuple[int, str] | None:
    """None to let a request in, else the status and the words to send back.

    Synchronous and reads the database, so it is run off the event loop.
    """
    # The network door has already turned these away; this says so again in
    # case a request ever reaches here through it.
    if "zakvaska.device_id" in scope or "zakvaska.unpaired" in scope:
        return 403, "The assistant endpoint is only for this computer."
    if lan.main_is_open():
        with get_sessionmaker()() as session:
            if mcp_server.token_matches(session, _bearer(scope)):
                return None
        return 401, (
            "This notebook answers the network, so an assistant needs its token: "
            "Settings, AI assistant."
        )
    client = (scope.get("client") or ("", 0))[0]
    if not lan.is_loopback(client):
        return 403, "The assistant endpoint is only for this computer."
    if _host_name(_header(scope, b"host")) not in _LOOPBACK_NAMES:
        return 403, "The assistant endpoint answers only to 127.0.0.1 or localhost."
    origin = _header(scope, b"origin")
    if origin is not None and _host_name(origin) not in _LOOPBACK_NAMES:
        return 403, "Not from a web page."
    return None


async def _refuse(send, status: int, message: str) -> None:
    body = json.dumps(
        {"jsonrpc": "2.0", "id": None, "error": {"code": -32001, "message": message}}
    ).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]
    if status == 401:
        headers.append((b"www-authenticate", b'Bearer realm="zakvaska"'))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class Endpoint:
    """The ASGI app at `/mcp`: the gate, then the SDK's session manager.

    The manager can be run once only, and the app's lifespan can run many
    times in one process (each test client starts it), so a fresh server
    and manager are made for each lifespan by `running`.
    """

    def __init__(self) -> None:
        self.manager: StreamableHTTPSessionManager | None = None

    @contextlib.asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        manager = StreamableHTTPSessionManager(
            app=mcp_server.build(),
            json_response=True,
            stateless=True,
            # The gate above does this job, for both ways of listening; the
            # SDK's own check knows only fixed host lists.
            security_settings=TransportSecuritySettings(
                enable_dns_rebinding_protection=False
            ),
        )
        async with manager.run():
            self.manager = manager
            try:
                yield
            finally:
                self.manager = None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        refused = await anyio.to_thread.run_sync(admits, scope)
        if refused is not None:
            await _refuse(send, *refused)
            return
        if self.manager is None:
            await _refuse(send, 503, "The notebook is still starting.")
            return
        await self.manager.handle_request(scope, receive, send)


endpoint = Endpoint()


def route() -> Route:
    return Route(PATH, endpoint=endpoint, methods=["GET", "POST", "DELETE"])
