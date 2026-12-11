"""Answering the network: a second door, opened on request, and its sign.

Zakvaska listens to the computer it runs on and nothing else, because the
notebook has no login. A counter node on Wi-Fi has to reach it, so there is
one setting, `lan_access`, and this module is what it switches
(`docs/node-protocol.md`, section 4):

- **A second listener, for nodes only.** On every address of this machine,
  on its own port (8421, or the next free one), answering three requests
  and nothing else (`Door`): a node's lines, its health check and its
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

- **Phones, once paired** (`phone_access`, off by default). With it on, the
  same second listener also lets in a browser that holds a paired device's
  cookie (`app/services/devices.py`), and serves `/pair/<token>` to one
  that does not have a cookie yet. Such a browser gets the notebook, except
  what stays on this computer whatever cookie is shown (`LOCAL_ONLY`):
  Settings, backup and restore, everything about nodes, and the pairing
  page itself. A request that changes anything must come from a page this
  listener served (`Origin`). While it is on, the machine is also given a
  name, `zakvaska.local`, by the same system tools as the sign, so the QR
  code has something better than an address to say. In the
  `ZAKVASKA_HOST=0.0.0.0` mode none of this applies: there is no door, the
  notebook is as open as its owner made it, and pairing is not used.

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
from app.services import devices, settings_store

log = logging.getLogger("zakvaska.lan")

KEY = "lan_access"
PHONE_KEY = "phone_access"
ID_KEY = "server_id"
EVERY_ADDRESS = "0.0.0.0"
#: Where the second listener goes, and how far past it to look for a gap.
NETWORK_PORT, PORT_TRIES = 8421, 20
SERVICE, SERVICE_NAME = "_zakvaska._tcp", "Zakvaska"
#: How long to wait for the listener to come up, or to go.
START_S, STOP_S = 5.0, 5.0

_ID = re.compile(r"^[a-z0-9]{8,12}$")

#: The name the machine is given on the network while phones are let in,
#: and how many others of that name it will step aside for.
HOSTNAME, HOSTNAME_TRIES = "zakvaska", 5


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


def phone_wanted(session: Session) -> bool:
    return settings_store.get_setting(session, PHONE_KEY) == "1"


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

#: What a paired phone is never served, whatever cookie it shows: these
#: stay on the computer the notebook runs on. A path is one of these, or
#: under one. Settings takes the node pages, the network switch and the
#: pairing page with it, because they are all at `/settings/...`.
LOCAL_ONLY = (
    "/settings", "/backup", "/api/nodes", "/demo", "/docs", "/redoc", "/openapi.json",
    # The AI assistant's endpoint: it can write to the notebook and has no
    # login of its own on this computer (app/routes/mcp.py).
    "/mcp",
)
#: Where a phone that is not yet paired brings its token.
_PAIR = re.compile(rb"/pair/[A-Za-z0-9_-]{20,64}")
#: The counter's tap tag: an unpaired phone may open it and ask from there
#: (routes/tap.py). Nothing else is served to it.
_TAP = re.compile(rb"/tap(/pair)?")
_SAFE_METHODS = ("GET", "HEAD")

_FORBIDDEN = (
    b"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'>"
    b"<title>Not from a phone</title><body style='font:16px system-ui;margin:2rem;max-width:32rem'>"
    b"<h1 style='font-size:1.25rem'>That is done at the notebook itself</h1>"
    b"<p>Settings, backups and the nodes are changed on the computer Zakvaska runs on, "
    b"not from a phone.</p><p><a href='/supplies'>Supplies and barcode scanning</a> "
    b"&middot; <a href='/'>Back to the jars</a></p>"
)
_TOO_FAST = b'{"detail":"Too many tries. Wait a few minutes."}'


def _header(scope: dict, name: bytes) -> str | None:
    for key, value in scope.get("headers") or ():
        if key == name:
            return value.decode("latin-1")
    return None


def _cookie(scope: dict, name: str) -> str | None:
    for part in (_header(scope, b"cookie") or "").split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return None


def same_origin(scope: dict) -> bool:
    """Whether a request that changes something came from a page this
    listener served: its `Origin` (or, from a browser that sends none, its
    `Referer`) names the host it was sent to. Neither is a refusal."""
    host = _header(scope, b"host")
    if not host:
        return False
    origin = _header(scope, b"origin")
    if origin is not None:
        return origin == f"http://{host}"
    referer = _header(scope, b"referer")
    return referer is not None and referer.startswith(f"http://{host}/")


def _local_only(path: str) -> bool:
    return any(path == stem or path.startswith(stem + "/") for stem in LOCAL_ONLY)


class Door:
    """The app, as the network sees it.

    This stands in front of the whole app on the second listener. It does
    not ask a route which door a request came through; a request that is
    not let in never reaches a route at all. Three kinds are let in: a
    node's three endpoints (which check the node's token themselves), a
    phone bringing a pairing token, and a paired phone's browser."""

    def __init__(self, app: Any) -> None:
        self.app = app

    @staticmethod
    def _plain(scope: dict) -> bytes | None:
        """The path as it arrived, if it is plain text that needs no
        decoding, tidying or following; else None. What arrived and what
        the router will be shown must be the same: a path that needed
        decoding is not one of ours."""
        raw = scope.get("raw_path")
        path = scope.get("path")
        if not isinstance(raw, bytes | bytearray) or not isinstance(path, str):
            return None
        raw = bytes(raw).split(b"?", 1)[0]
        if raw != path.encode("utf-8", "surrogatepass") or scope.get("root_path"):
            return None
        if b"//" in raw or b"/." in raw or b"\\" in raw or b"%" in raw or b";" in raw:
            return None
        return raw

    @classmethod
    def allows(cls, scope: dict) -> bool:
        """A node's request: one of the three, spelled exactly."""
        if scope.get("type") != "http":
            return False
        raw = cls._plain(scope)
        if raw is None:
            return False
        method = scope.get("method")
        return any(method == verb and pattern.fullmatch(raw) for verb, pattern in ALLOWED)

    @classmethod
    def phone(cls, scope: dict) -> int:
        """What a request that is not a node's gets: 200 to go through, or
        the status it is turned away with. 404 is the answer to everyone
        who is not known, so the door says nothing about what is behind
        it; 403 is only ever said to a paired phone."""
        raw = cls._plain(scope) if scope.get("type") == "http" else None
        method = scope.get("method")
        if raw is None or method not in ("GET", "HEAD", "POST"):
            return 404
        path = raw.decode("ascii", "replace")
        with get_sessionmaker()() as session:
            if not phone_wanted(session):
                return 404
            if _PAIR.fullmatch(raw):
                if method == "HEAD":
                    return 404
                client = scope.get("client") or ("?", 0)
                if not devices.allow_attempt(str(client[0])):
                    return 429
                return 200 if method == "GET" or same_origin(scope) else 403
            device = devices.device_for(session, _cookie(scope, devices.COOKIE))
            if device is None:
                if _TAP.fullmatch(raw) and method in ("GET", "POST"):
                    if method == "POST" and raw != b"/tap/pair":
                        return 404
                    client = scope.get("client") or ("?", 0)
                    if method == "POST" and not devices.allow_attempt(str(client[0])):
                        return 429
                    if method == "POST" and not same_origin(scope):
                        return 403
                    scope["zakvaska.unpaired"] = True
                    return 200
                return 404
            if session.dirty:
                session.commit()   # that it was seen
            scope["zakvaska.device_id"] = device.id
        if method not in _SAFE_METHODS and not same_origin(scope):
            return 403
        return 403 if _local_only(path) else 200

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if self.allows(scope):
            await self.app(scope, receive, send)
            return
        if scope.get("type") == "http":
            status = await asyncio.to_thread(self.phone, scope)
            if status == 200:
                await self.app(scope, receive, send)
                return
            body, kind = {
                403: (_FORBIDDEN, b"text/html; charset=utf-8"),
                429: (_TOO_FAST, b"application/json"),
            }.get(status, (_NOT_FOUND, b"application/json"))
            await send({
                "type": "http.response.start", "status": status,
                "headers": [(b"content-type", kind),
                            (b"content-length", str(len(body)).encode())],
            })
            await send({"type": "http.response.body", "body": body})
        elif scope.get("type") == "websocket":
            await send({"type": "websocket.close", "code": 1008})


def door(app: Any) -> Door:
    """The ASGI app the network listener serves."""
    return Door(app)


# --- a name for the machine, while phones are let in ---------------------------------


def lan_ip() -> str | None:
    """This machine's address on the network it would reach the world by.
    Nothing is sent: a UDP socket is only pointed, to see which address the
    system would use. None with no network."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 9))  # TEST-NET-1: never a real host
        ip = probe.getsockname()[0]
    except OSError:
        return None
    finally:
        probe.close()
    return None if is_loopback(ip) or ip == EVERY_ADDRESS else ip


def name_taken(name: str, ip: str) -> bool:
    """Whether `name`.local is already somebody else on this network. Asked
    of the system's resolver, and not waited on for long: no answer is "no"."""
    found: list[str] = []

    def ask() -> None:
        with contextlib.suppress(OSError):
            found.extend(
                info[4][0] for info in socket.getaddrinfo(f"{name}.local", None, socket.AF_INET)
            )

    asking = threading.Thread(target=ask, daemon=True)
    asking.start()
    asking.join(2.5)
    return bool(found) and ip not in found


def hostname_command(name: str, port: int, ip: str) -> list[str] | None:
    """The program that gives this machine `name`.local at `ip`, or None."""
    if sys.platform == "darwin" and shutil.which("dns-sd"):
        return ["dns-sd", "-P", SERVICE_NAME, "_http._tcp", "local", str(port),
                f"{name}.local", ip]
    if sys.platform.startswith("linux") and shutil.which("avahi-publish"):
        return ["avahi-publish", "-a", "-R", f"{name}.local", ip]
    return None


def _publish_host() -> None:
    """Make the name match what is wanted: up at this machine's present
    address while phones are let in and the listener is up, down otherwise.
    Called at every change, and from the scheduler's tick, which is how a
    new address from the router is noticed."""
    with _state.host_lock:
        with _state.lock:
            want = _state.phone and _state.server is not None
            port, old = _state.port, _state.host_advert
            same_ip = _state.host_ip
        ip = lan_ip() if want else None
        if want and ip is not None and ip == same_ip and old is not None:
            return
        _stop_advert(old)
        process = name = None
        if want and ip is not None and port is not None:
            for nth in range(1, HOSTNAME_TRIES + 1):
                candidate = HOSTNAME if nth == 1 else f"{HOSTNAME}-{nth}"
                if not name_taken(candidate, ip):
                    name = candidate
                    break
            command = hostname_command(name, port, ip) if name else None
            process = spawn_advert(command) if command is not None else None
        with _state.lock:
            _state.host_advert = process
            _state.hostname = f"{name}.local" if process is not None else None
            _state.host_ip = ip if process is not None else None


def tick() -> None:
    """From the scheduler, once a minute: the address may have changed."""
    with _state.lock:
        idle = not _state.phone or _state.server is None
    if not idle:
        _publish_host()


@dataclass(frozen=True)
class PhoneStatus:
    """Whether phones are let in, and what to tell one to open."""

    wanted: bool            # the setting
    main: bool              # the app already answers the network: pairing is not used
    up: bool                # the listener is there for them
    port: int | None
    hostname: str | None    # "zakvaska.local", when the name is published
    ip: str | None          # the address, for a phone that cannot find the name


def phone_status(session: Session) -> PhoneStatus:
    main = main_is_open()
    on = phone_wanted(session)
    with _state.lock:
        up = on and not main and _state.server is not None
        return PhoneStatus(
            wanted=on, main=main, up=up, port=_state.port if up else None,
            hostname=_state.hostname if up else None, ip=lan_ip() if up else None,
        )


def pair_urls(status: PhoneStatus, token: str) -> tuple[str | None, str | None]:
    """The two addresses a pairing QR code can hold: by name, and by number."""
    if not status.up or status.port is None:
        return None, None
    by_name = f"http://{status.hostname}:{status.port}/pair/{token}" if status.hostname else None
    by_ip = f"http://{status.ip}:{status.port}/pair/{token}" if status.ip else None
    return by_name, by_ip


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
        # Phones: the setting as last made so, and the machine's name.
        self.phone = False
        self.host_lock = threading.Lock()
        self.host_advert: Any = None
        self.hostname: str | None = None
        self.host_ip: str | None = None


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


async def _apply(nodes: bool, phones: bool) -> None:
    """Make the listener and the machine's name match the two settings."""
    with _state.lock:
        _state.phone = phones
    if nodes or phones:
        await _open()
    else:
        await _close()
    await asyncio.to_thread(_publish_host)


async def _close() -> None:
    with _state.lock:
        server, task, advert = _state.server, _state.task, _state.advert
        _state.server = _state.task = _state.port = _state.advert = None
        _state.advertised = False
    await asyncio.to_thread(_stop_advert, advert)
    await asyncio.to_thread(_publish_host)   # no listener, no name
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
            _on_loop(_apply(on, phone_wanted(session)), START_S + STOP_S + 5.0)
        except LanError as exc:
            settings_store.set_setting(session, KEY, "0")
            session.commit()
            with _state.lock:
                _state.error = str(exc)
            raise
    return status(session)


def switch_phone(session: Session, on: bool) -> PhoneStatus:
    """Let paired phones in, or stop. Made so now: the listener starts if
    the nodes had not already started it, and when phones are switched off
    it goes back to being for nodes only, or stops if no node needs it.
    Raises LanError when it cannot be started; the setting is then left
    off. Where the app already answers the network there is nothing to do."""
    if main_is_open():
        return phone_status(session)
    settings_store.set_setting(session, PHONE_KEY, "1" if on else "0")
    session.commit()
    try:
        _on_loop(_apply(wanted(session), on), START_S + STOP_S + 8.0)
    except LanError:
        settings_store.set_setting(session, PHONE_KEY, "0")
        session.commit()
        with _state.lock:
            _state.phone = False
        raise
    return phone_status(session)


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
            nodes, phones = wanted(session), phone_wanted(session)
        if nodes or phones:
            await _apply(nodes, phones)
    except Exception as exc:  # noqa: BLE001 - the app must start with or without this
        log.warning("could not answer the network: %s", exc)
        with _state.lock:
            _state.error = str(exc) if isinstance(exc, LanError) else "It could not be started."


async def shutdown() -> None:
    with _state.lock:
        _state.phone = False
    await _close()
    _state.app = _state.loop = None


@atexit.register
def _at_exit() -> None:
    # A last resort for an exit that skipped the lifespan. The leash covers
    # the exits that skip this too.
    _stop_advert(_state.advert)
    _stop_advert(_state.host_advert)
