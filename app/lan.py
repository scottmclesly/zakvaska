"""Answering the network: a second door, opened on request, and its sign.

Zakvaska listens to the computer it runs on and nothing else, because the
notebook has no login. A counter node on Wi-Fi has to reach it, so there is
one setting, `lan_access`, and this module is what it switches
(`docs/node-protocol.md`, section 4):

- **A second listener, for nodes only.** On every address of this machine,
  on its own port (8421, or the next free one), answering three requests
  and nothing else (`NodesOnly`): a node's lines, its health check and its
  firmware, each of which wants a paired node's token. Every other path is
  a 404 before the app ever sees it: no pages, no static files, no other
  API. The notebook itself stays on 127.0.0.1, where the desktop window
  and the bridge go on using it exactly as before. It starts the moment the setting is switched
  on, stops the moment it is switched off, and starts by itself at launch
  while the setting is on. It is a second `uvicorn.Server` run as a task on
  the app's own event loop, with the lifespan off, so the scheduler is not
  started twice, and with no signal handlers of its own, so Ctrl-C still
  belongs to the server that owns the process.
- **No second listener where the first already answers the network**
  (`ZAKVASKA_HOST=0.0.0.0`: the Docker image, or a run.sh told to). Then the
  network port is simply the main one, and there is nothing to switch.
- **The sign.** Whenever the network can reach the app, it is advertised as
  `_zakvaska._tcp` on that port with `id=<server_id>`, which is how a node
  finds its server whatever address the router has handed out today. No
  library: the system's own tool is kept running for as long as the sign is
  up (`dns-sd` on macOS, `avahi-publish-service` on Linux). Without either,
  nothing is advertised and the node uses the address it was given.

`server_id` is made once for a notebook and kept in the settings table.

Everything that starts a process goes through `spawn_advert`, which is the
one thing a test replaces. Nothing in the suite may start those tools.
"""

from __future__ import annotations

import asyncio
import atexit
import contextlib
import ipaddress
import logging
import re
import secrets
import shutil
import socket
import string
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_sessionmaker
from app.services import settings_store

log = logging.getLogger("zakvaska.lan")

KEY = "lan_access"
ID_KEY = "server_id"
EVERY_ADDRESS = "0.0.0.0"
#: Where the second listener goes, and how far past it to look for a gap.
NETWORK_PORT, PORT_TRIES = 8421, 20
SERVICE, SERVICE_NAME = "_zakvaska._tcp", "Zakvaska"
#: How long to wait for the listener to come up, or to go.
START_S, STOP_S = 5.0, 5.0

_ID = re.compile(r"^[a-z0-9]{8,12}$")


class LanError(Exception):
    """The network listener could not be started, in words worth showing."""


def is_loopback(host: str | None) -> bool:
    """Whether `host` is this machine talking to itself."""
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]").split("%")[0]).is_loopback
    except ValueError:
        return False


def primary_host() -> str:
    """The address the app's own server was started on."""
    return get_settings().host


def main_is_open() -> bool:
    """The first listener already answers the network: nothing to add."""
    return not is_loopback(primary_host())


# --- who this notebook is ----------------------------------------------------------


def server_id(session: Session) -> str:
    """This notebook's name for itself on the network, made the first time
    it is asked for."""
    stored = settings_store.get_setting(session, ID_KEY)
    if stored and _ID.match(stored):
        return stored
    made = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(10))
    settings_store.set_setting(session, ID_KEY, made)
    session.commit()
    return made


def wanted(session: Session) -> bool:
    return settings_store.get_setting(session, KEY) == "1"


# --- the sign ------------------------------------------------------------------------


def advert_command(port: int, ident: str) -> list[str] | None:
    """The program that advertises the service on this system, or None."""
    text = f"id={ident}"
    if sys.platform == "darwin" and shutil.which("dns-sd"):
        return ["dns-sd", "-R", SERVICE_NAME, SERVICE, "local", str(port), text]
    if sys.platform.startswith("linux") and shutil.which("avahi-publish-service"):
        return ["avahi-publish-service", SERVICE_NAME, SERVICE, str(port), text]
    return None


#: Runs the tool, and ends it when the line it is waiting on closes. That
#: line is a pipe from this process, so the tool goes when the app does,
#: however the app goes: there is nothing to clean up after a crash.
_LEASH = '"$@" & child=$!; read _; kill "$child" 2>/dev/null; wait "$child" 2>/dev/null'


def spawn_advert(command: list[str]) -> Any | None:
    """Start the advertising tool and return its process, or None."""
    try:
        return subprocess.Popen(  # noqa: S603 - a fixed program, no shell input
            ["/bin/sh", "-c", _LEASH, "sh", *command],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except OSError:
        return None


def _stop_advert(process: Any | None) -> None:
    if process is None:
        return
    try:
        if process.stdin is not None:
            process.stdin.close()  # the leash: the tool is told to go
        process.wait(timeout=2.0)
    except Exception:  # noqa: BLE001 - it would not go quietly
        with contextlib.suppress(Exception):
            process.kill()


# --- the listener ----------------------------------------------------------------------

#: Everything the network listener answers. Method and path, matched whole
#: against the bytes that arrived: nothing is decoded, tidied or followed
#: first, so there is no second spelling of a path to get past this with.
ALLOWED: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("POST", re.compile(rb"/api/nodes/lines")),
    ("GET", re.compile(rb"/api/nodes/health")),
    ("GET", re.compile(rb"/api/nodes/firmware/[a-z0-9][a-z0-9_-]{0,31}\.bin")),
)

_NOT_FOUND = b'{"detail":"Not Found"}'


class NodesOnly:
    """The app, as the network sees it: the node's three endpoints.

    This stands in front of the whole app on the second listener. It does
    not ask a route which door a request came through; a request that is
    not on the list never reaches a route at all."""

    def __init__(self, app: Any) -> None:
        self.app = app

    @staticmethod
    def allows(scope: dict) -> bool:
        if scope.get("type") != "http":
            return False
        raw = scope.get("raw_path")
        path = scope.get("path")
        if not isinstance(raw, bytes | bytearray) or not isinstance(path, str):
            return False
        raw = bytes(raw).split(b"?", 1)[0]
        # What arrived and what the router will be shown must be the same
        # plain text: a path that needed decoding is not one of ours.
        if raw != path.encode("utf-8", "surrogatepass") or scope.get("root_path"):
            return False
        method = scope.get("method")
        return any(method == verb and pattern.fullmatch(raw) for verb, pattern in ALLOWED)

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if self.allows(scope):
            await self.app(scope, receive, send)
            return
        if scope.get("type") == "http":
            await send({
                "type": "http.response.start", "status": 404,
                "headers": [(b"content-type", b"application/json"),
                            (b"content-length", str(len(_NOT_FOUND)).encode())],
            })
            await send({"type": "http.response.body", "body": _NOT_FOUND})
        elif scope.get("type") == "websocket":
            await send({"type": "websocket.close", "code": 1008})


def door(app: Any) -> NodesOnly:
    """The ASGI app the network listener serves."""
    return NodesOnly(app)



@dataclass(frozen=True)
class Status:
    """Whether the network can reach the app, and how."""

    wanted: bool           # the setting
    up: bool               # something answers the network right now
    port: int | None       # on this port
    main: bool             # ...because the app was started that way
    advertised: bool       # and the service is on mDNS
    error: str | None = None


class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.app: Any = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.server: Any = None
        self.task: asyncio.Task | None = None
        self.port: int | None = None
        self.advert: Any = None
        self.advertised = False
        self.error: str | None = None


_state = _State()


def status(session: Session) -> Status:
    main = main_is_open()
    with _state.lock:
        up = main or _state.server is not None
        port = get_settings().port if main else _state.port
        return Status(
            wanted=wanted(session), up=up, port=port if up else None, main=main,
            advertised=up and _state.advertised, error=_state.error,
        )


def network_port() -> int | None:
    """The port a node should be sent to, or None when none is open."""
    if main_is_open():
        return get_settings().port
    with _state.lock:
        return _state.port if _state.server is not None else None


def _bind(preferred: int, avoid: int) -> socket.socket:
    """A listening socket on every address, at `preferred` or just after."""
    for port in range(preferred, preferred + PORT_TRIES):
        if port == avoid:
            continue
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform != "win32":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((EVERY_ADDRESS, port))
        except OSError:
            sock.close()
            continue
        sock.set_inheritable(False)
        return sock
    raise LanError(
        f"No free port between {preferred} and {preferred + PORT_TRIES - 1} to listen on."
    )


def _quiet_server(config: Any) -> Any:
    import uvicorn

    class Second(uvicorn.Server):
        """A server that leaves the process's signals alone: they belong to
        the one that was started first, and that one stops this one."""

        @contextlib.contextmanager
        def capture_signals(self):
            yield

        def install_signal_handlers(self) -> None:  # older uvicorn
            return None

    return Second(config)


def _advertise(port: int) -> None:
    with get_sessionmaker()() as session:
        ident = server_id(session)
    command = advert_command(port, ident)
    process = spawn_advert(command) if command is not None else None
    with _state.lock:
        _state.advert, _state.advertised = process, process is not None


async def _open() -> int:
    """Start the second listener. Runs on the app's loop."""
    import uvicorn

    if _state.server is not None:
        return _state.port
    sock = _bind(NETWORK_PORT, get_settings().port)
    port = sock.getsockname()[1]
    # lifespan off: the app is already running, and its startup (the
    # scheduler, the migration) must not happen a second time. log_config
    # None: the logging the first server set up is left as it is.
    config = uvicorn.Config(
        door(_state.app), lifespan="off", log_config=None, access_log=False, use_colors=False,
        # A node's heartbeat is every 10 s; uvicorn's default drops an idle
        # connection after 5, which would cost every heartbeat a reconnect.
        timeout_keep_alive=30,
    )
    server = _quiet_server(config)
    task = asyncio.get_running_loop().create_task(server.serve(sockets=[sock]))
    waited = 0.0
    while not server.started and not task.done() and waited < START_S:
        await asyncio.sleep(0.02)
        waited += 0.02
    if not server.started:
        server.should_exit = True
        with contextlib.suppress(Exception):
            sock.close()
        raise LanError("The network listener did not start.")
    with _state.lock:
        _state.server, _state.task, _state.port, _state.error = server, task, port, None
    await asyncio.to_thread(_advertise, port)
    log.info("answering the network on port %d", port)
    return port


async def _close() -> None:
    with _state.lock:
        server, task, advert = _state.server, _state.task, _state.advert
        _state.server = _state.task = _state.port = _state.advert = None
        _state.advertised = False
    await asyncio.to_thread(_stop_advert, advert)
    if server is None:
        return
    server.should_exit = True
    if task is not None:
        try:
            await asyncio.wait_for(asyncio.shield(task), STOP_S)
        except TimeoutError:
            server.force_exit = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, STOP_S)
        except Exception:  # noqa: BLE001 - it has stopped, which is all that was asked
            pass
    log.info("no longer answering the network")


def _on_loop(coroutine: Any, timeout: float) -> Any:
    """Run `coroutine` on the app's loop, from a request's worker thread."""
    loop = _state.loop
    if loop is None or not loop.is_running():
        coroutine.close()
        raise LanError("Zakvaska is still starting. Try again in a moment.")
    return asyncio.run_coroutine_threadsafe(coroutine, loop).result(timeout)


def switch(session: Session, on: bool) -> Status:
    """Turn the setting on or off and make it so, now. Raises LanError when
    the listener cannot be started; the setting is then left off."""
    settings_store.set_setting(session, KEY, "1" if on else "0")
    session.commit()
    with _state.lock:
        _state.error = None
    if not main_is_open():
        try:
            _on_loop(_open() if on else _close(), START_S + STOP_S + 5.0)
        except LanError as exc:
            settings_store.set_setting(session, KEY, "0")
            session.commit()
            with _state.lock:
                _state.error = str(exc)
            raise
    return status(session)


# --- with the app ------------------------------------------------------------------------


async def startup(app: Any) -> None:
    """Called from the app's lifespan: remember the app and its loop, and
    open the door if the notebook says it should be open."""
    _state.app, _state.loop = app, asyncio.get_running_loop()
    try:
        if main_is_open():
            await asyncio.to_thread(_advertise, get_settings().port)
            return
        with get_sessionmaker()() as session:
            on = wanted(session)
        if on:
            await _open()
    except Exception as exc:  # noqa: BLE001 - the app must start with or without this
        log.warning("could not answer the network: %s", exc)
        with _state.lock:
            _state.error = str(exc) if isinstance(exc, LanError) else "It could not be started."


async def shutdown() -> None:
    await _close()
    _state.app = _state.loop = None


@atexit.register
def _at_exit() -> None:
    # A last resort for an exit that skipped the lifespan. The leash covers
    # the exits that skip this too.
    _stop_advert(_state.advert)
