"""Connecting a node: from a board on a USB cable to "online at 192.168.1.23".

The counter node gets onto Wi-Fi by being told, once, over USB
(`docs/node-protocol.md`). This module is the telling. One button on the
Settings page starts `connect`, which runs in the background and says where
it has got to in words a page can show:

    find the board -> ask who it is -> (a new board: put the firmware on)
    -> the board scans -> pick a network this computer knows
    -> its password, from the Keychain or from the form
    -> make a token -> provision -> write the node down
    -> wait for its first post over Wi-Fi

Connecting again is the same thing and makes a new token. Two more jobs
live here: an update over USB, and asking a node on Wi-Fi to fetch one
(`request_update`). Every update is refused while a guided feed is in
progress.

**One job at a time**, and its state (`job()`) is a plain record under a
lock: the page polls it. Nothing about a job is stored. In particular a
Wi-Fi password is a local variable in the thread that sends it, on its way
from the Keychain or the form to the board, and is in no record, log line or
error.

The serial port, the firmware bundle and esptool belong to three other
modules (`node_serial`, `node_firmware`, `node_flash`). They are imported
when first needed, so an install without them (no USB in a container) still
has a Settings page, and the page offers the browser's own serial port
instead (`static/js/node_web.js`).
"""

from __future__ import annotations

import sys
import ipaddress
import logging
import re
import secrets
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import lan
from app.config import get_settings
from app.db import get_sessionmaker
from app.models.node import BOX_NODE, COUNTER_NODE, NODE_KINDS, Node
from app.services import bridges, node_lines, wifi_known
from app.services.node_lines import registry
from app.services.wifi_known import Seen

log = logging.getLogger("zakvaska.nodes")

#: Asked twice, a second and a half each: three seconds of silence is a
#: board with nothing on it, or something that is not a node.
HELLO_TRIES, HELLO_TIMEOUT_S = 2, 1.5
#: A scan takes up to 8 s and joining a network up to 20 (the node's own
#: limits), so each is given a little longer than that.
SCAN_TIMEOUT_S, PROVISION_TIMEOUT_S = 12.0, 30.0
#: How long to wait for the first post over Wi-Fi. Longer than the minute a
#: node stays quiet after being turned away.
ONLINE_WAIT_S = 90.0
#: A board that has just been written to, or has restarted into a new
#: image, takes a moment to come back on USB.
RESTART_TRIES, RESTART_PAUSE_S = 10, 2.0

FEEDING = "A feed is being weighed out. Finish or leave it first, then try again."
NO_USB = "This Zakvaska cannot see USB devices."
NO_ANSWER = "No answer from the board."

#: The box the system puts up to release a saved password is the system's
#: own: on a Mac it names "security", its tool for the keychain, and never
#: Zakvaska, and its words cannot be changed. So the card says what is
#: coming before it comes, and that refusing is fine.
PASSWORD_STEP = (
    "Getting the Wi-Fi password. macOS is about to show a box that says "
    "\u201csecurity wants to make changes\u201d and asks for your Mac's password: "
    "that is Zakvaska reading the saved Wi-Fi password to hand to the board. "
    "It is not kept. Press Deny there to type the Wi-Fi password yourself instead"
    if sys.platform == "darwin" else
    "Getting the Wi-Fi password. Your computer may ask you to allow it: that is "
    "Zakvaska reading the saved password to hand to the board. It is not kept"
)

STEPS = {
    "look": "Looking for the board",
    "hello": "Asking the board who it is",
    "chip": "The board did not answer, so finding out what it is",
    "flash": "Putting the firmware on the new board",
    "scan": "The board is looking for Wi-Fi networks",
    "password": PASSWORD_STEP,
    "join": "Joining the network",
    "wait": "Waiting to hear from the board over Wi-Fi",
    "update": "Sending the new firmware",
    "restart": "Waiting for the board to restart",
}

_URL = re.compile(r"^http://[A-Za-z0-9.\-\[\]:]+(:\d{1,5})?(/[\x21-\x7e]*)?$")
_HOST_LABEL = re.compile(r"[^A-Za-z0-9-]+")


class NodeError(Exception):
    """Something went wrong, in words for the person at the page."""


# --- the job -------------------------------------------------------------------


@dataclass(frozen=True)
class Job:
    kind: str = ""                 # "connect" or "update"
    running: bool = False
    step: str = ""                 # where it has got to, in words
    progress: float | None = None  # 0..1 while something long is being sent
    error: str | None = None
    done: str | None = None        # how it ended, when it ended well
    #: Set when the job stopped to ask: which network, or its password.
    ask: str | None = None
    networks: tuple[Seen, ...] = ()
    chosen: str | None = None
    #: Connect was pressed while the app answers this computer only: the
    #: page puts the question, and carries what was chosen (never a password).
    consent: dict[str, str] | None = None
    #: Goes up whenever the form under the status has to be drawn again.
    rev: int = 0


_lock = threading.Lock()
_job = Job()


def job() -> Job:
    with _lock:
        return _job


def reset() -> None:
    """Forget the job. For tests, and nothing else."""
    global _job
    with _lock:
        _job = Job()
    local_name.cache = None


def _set(**changes: Any) -> None:
    global _job
    with _lock:
        _job = replace(_job, **changes)


def _say(step: str) -> None:
    _set(step=STEPS[step], progress=None)


def _progress(fraction: float, _what: str = "") -> None:
    _set(progress=max(0.0, min(1.0, float(fraction))))


def _spawn(work: Callable[[], None]) -> None:
    """Run `work` off the request. A test swaps this to run it in line."""
    threading.Thread(target=work, name="node-job", daemon=True).start()


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _begin(kind: str, work: Callable[[], str | None]) -> None:
    """Start a job, unless one is running. `work` returns how it ended, or
    None when it stopped to ask for something; a NodeError is how it failed."""
    global _job
    with _lock:
        if _job.running:
            raise NodeError("Zakvaska is already busy with the board. Give it a moment.")
        _job = Job(
            kind=kind, running=True, step=STEPS["look"], rev=_job.rev + 1,
            networks=_job.networks, chosen=_job.chosen,
        )

    def guarded() -> None:
        try:
            ended = work()
        except NodeError as exc:
            _set(running=False, error=str(exc), progress=None)
        except Exception as exc:  # noqa: BLE001 - a port, a tool, anything: say so plainly
            # Only what kind of failure: its text could quote a line sent
            # to the board, and one of those holds a password.
            log.error("node job failed: %s", type(exc).__name__)
            _set(running=False, error="Something went wrong talking to the board. Try again.",
                 progress=None)
        else:
            if ended is not None:
                _set(running=False, done=ended, progress=None, networks=(), chosen=None)
            else:
                _set(running=False, progress=None)
        finally:
            _redraw()

    _spawn(guarded)


def _redraw() -> None:
    """Have the page draw the form again."""
    global _job
    with _lock:
        _job = replace(_job, rev=_job.rev + 1)


def complain(message: str) -> None:
    """Something a button could not start: say so where the job would."""
    global _job
    with _lock:
        if not _job.running:
            _job = replace(_job, error=message, done=None, consent=None, rev=_job.rev + 1)


def want_consent(ssid: str, server_url: str, choose: bool) -> None:
    """Connect needs the network listener, and that needs a yes."""
    global _job
    with _lock:
        if not _job.running:
            _job = replace(
                _job, error=None, done=None, rev=_job.rev + 1,
                consent={"ssid": ssid, "server_url": server_url, "choose": "1" if choose else ""},
            )


def drop_consent() -> None:
    global _job
    with _lock:
        if _job.consent is not None:
            _job = replace(_job, consent=None, rev=_job.rev + 1)


def _ask(why: str, networks: list[Seen], chosen: str | None) -> None:
    """Stop and put the question to the form."""
    _set(ask=why, networks=tuple(networks), chosen=chosen)


# --- the other modules, when they are there ---------------------------------------


def _serial():
    from app.services import node_serial

    return node_serial


def _firmware():
    from app.services import node_firmware

    return node_firmware


def _flash():
    from app.services import node_flash

    return node_flash


def usb_ports() -> list[Any] | None:
    """The boards on USB, or None when this install cannot look."""
    try:
        return list(_serial().ports())
    except ImportError:
        return None
    except Exception as exc:  # noqa: BLE001 - listing ports must never take a page down
        log.warning("could not list USB boards: %s", type(exc).__name__)
        return []


def newer_firmware(chip: str | None, fw: str | None, kind: str = COUNTER_NODE) -> Any | None:
    """The bundle for a `kind` of node on `chip` if it is newer than `fw`, else None."""
    if not chip or not fw:
        return None
    try:
        firmware = _firmware()
        bundle = firmware.bundle(kind, chip)
        return bundle if bundle is not None and firmware.is_newer(bundle.version, fw) else None
    except Exception as exc:  # noqa: BLE001 - no bundle in this install is not an error
        if not isinstance(exc, ImportError):
            log.warning("could not read the firmware bundle: %s", type(exc).__name__)
        return None


class ReaderUnknown(Exception):
    """The node's chip has more than one build and it has not yet said
    which reader it has."""


def firmware_chip(kind: str, chip: str | None, transport: str | None) -> str | None:
    """Which bundle a node takes: `chip`, or the variant of it built for the
    reader it says it has (`esp32c6_i2c` for a C6 with the I2C board), so an
    update never swaps an I2C reader's firmware for the UART one. Raises
    ReaderUnknown when there is such a variant and the node has not said yet."""
    if not chip:
        return chip
    try:
        firmware = _firmware()
    except ImportError:
        return chip
    variants = [c for c in firmware.chips(kind) if c.startswith(chip + "_")]
    if not variants:
        return chip
    if not transport:
        raise ReaderUnknown(chip)
    wanted = f"{chip}_{transport}"
    return wanted if wanted in variants else chip


def bundle_for(kind: str, chip: str) -> Any | None:
    """The firmware this app carries for a node's chip, or None."""
    try:
        return _firmware().bundle(kind, chip)
    except ImportError:
        return None


# --- where this app is, as a node reaches it -------------------------------------


def local_name() -> str:
    """This machine's name on the local network ("kitchen-mac.local")."""
    if local_name.cache is None:
        name = None
        if wifi_known.system() == "mac":
            said = wifi_known.run(["scutil", "--get", "LocalHostName"], wifi_known.QUICK_TIMEOUT_S)
            name = (said or "").strip() or None
        if name is None:
            try:
                name = socket.gethostname().split(".")[0]
            except OSError:
                name = ""
        local_name.cache = _HOST_LABEL.sub("-", name).strip("-")
    return f"{local_name.cache}.local" if local_name.cache else ""


local_name.cache = None


def lan_ip() -> str | None:
    """This machine's address on the network, or None. Nothing is sent:
    naming a far address on a UDP socket only asks the system which of its
    own addresses it would use."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            address = probe.getsockname()[0]
    except OSError:
        return None
    return None if lan.is_loopback(address) else address


def server_urls() -> tuple[str | None, str | None]:
    """The address to give a node as its fallback (it finds the app by
    mDNS first), and the plain-number alternative. On the port the network
    is answered on, or would be. Never this machine's own loopback: either
    is None when it cannot be worked out."""
    port = lan.network_port() or (
        get_settings().port if lan.main_is_open() else lan.NETWORK_PORT
    )
    name, address = local_name(), lan_ip()
    by_name = f"http://{name}:{port}" if name else None
    by_number = f"http://{address}:{port}" if address else None
    return (by_name or by_number), (by_number if by_name else None)


def clean_server_url(raw: str | None) -> str | None:
    """A typed address as the node takes it (`http://`, 8 to 120 characters),
    or None for a blank. Raises NodeError for anything else, and always for
    an address that means "this machine" to whoever reads it: a node told
    to post to 127.0.0.1 would be posting to itself."""
    url = (raw or "").strip().rstrip("/")
    if not url:
        return None
    if url.startswith("https://"):
        raise NodeError("The node speaks plain http only. Start the address with http://")
    if not 8 <= len(url) <= 120 or not _URL.match(url):
        raise NodeError("That is not an address the node can use. It looks like http://name.local:8421")
    if _means_this_machine(url):
        raise NodeError(
            "That address only means something on this computer. "
            "Give the node this computer's name or its address on the network."
        )
    return url


def _means_this_machine(url: str) -> bool:
    """Whether the host in `url` is loopback, "any address", or a number
    written some other way that could come to the same thing."""
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return True
    if not host or host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return address.is_loopback or address.is_unspecified
    if host.startswith("127."):
        return True

    def numeric(label: str) -> bool:
        return label.isdigit() or bool(re.fullmatch(r"0x[0-9a-f]*", label))

    # A name, then: not an address in disguise ("0x7f.1", "2130706433").
    return all(numeric(label) or not label for label in host.split("."))


def server_url_for(typed: str | None) -> str:
    """The address that will be sent: what was typed, else the one worked
    out. Raises NodeError when there is neither."""
    url = clean_server_url(typed) or clean_server_url(server_urls()[0])
    if url is None:
        raise NodeError(
            "Zakvaska could not work out this computer's address on the network. "
            "Type it under “Where the node finds Zakvaska”."
        )
    return url


# --- talking to a board --------------------------------------------------------


def _silence() -> tuple[type[BaseException], ...]:
    """What `Link.ask` raises when no answer came: the node said nothing,
    or the port went away under the write."""
    serial = _serial()
    return (serial.NodeTimeout, serial.PortBusy)


def _hello(link: Any) -> dict | None:
    """The board's answer to `hello`, or None if it stayed silent."""
    timeout = _silence()
    for _ in range(HELLO_TRIES):
        try:
            reply = link.ask({"cmd": "hello"}, timeout=HELLO_TIMEOUT_S)
        except timeout:
            continue
        if isinstance(reply, dict):
            return reply
    return None


def _who(reply: dict) -> str:
    name = reply.get("node")
    if reply.get("ok") is not True or not isinstance(name, str) or not name:
        raise NodeError("The board answered, but not in a way Zakvaska understands.")
    return name


#: How a node is named to a person.
NAMES = {COUNTER_NODE: "counter node", BOX_NODE: "box node"}


def _find(may_flash: bool, kind: str | None = None) -> tuple[str, Any, dict]:
    """The node on USB: its port, its open link and its `hello`. With
    `kind`, only that kind of node; without, whichever node is plugged in,
    so long as it is the only one.

    Every board plugged in is asked who it is. A board that says it is
    something else is never written to. A single board that says nothing is
    taken to be a new counter node, and (when `may_flash`) gets the firmware."""
    wanted = (kind,) if kind else NODE_KINDS
    found: list[tuple[str, Any, dict]] = []
    try:
        serial = _serial()
    except ImportError:
        raise NodeError(NO_USB) from None
    ports = list(serial.ports())
    if not ports:
        raise NodeError("No board is plugged in. Connect the counter node with a USB cable.")
    _say("hello")
    silent: list[str] = []
    others: list[str] = []
    for port in ports:
        try:
            link = serial.open_link(port.device)
        except Exception:  # noqa: BLE001 - held by another program, or just unplugged
            raise NodeError(
                "The board's USB port could not be opened. Something else may be using it."
            ) from None
        try:
            reply = _hello(link)
            if reply is None and callable(getattr(link, "restart", None)):
                # Silent. Restart it and listen: a node says its name as it
                # starts, even one too old to answer, and a board that says
                # nothing then really is blank.
                link.restart()
                if getattr(link, "heard", None) in NODE_KINDS:
                    reply = _hello(link)
            name = _who(reply) if reply is not None else None
        except BaseException:
            link.close()
            for _, other, _ in found:
                other.close()
            raise
        if name in wanted:
            found.append((port.device, link, reply))
            continue
        # A board that will not answer `hello` may still have said who it is
        # as it started (older firmware does exactly that). One that named
        # itself as anything but a counter node is not blank and is never
        # written to; only a board that said nothing, or an old counter
        # node, may be given the firmware.
        heard = getattr(link, "heard", None)
        link.close()
        if name is None and heard not in (None, COUNTER_NODE):
            others.append(heard)
        elif name is None:
            silent.append(port.device)
        else:
            others.append(name)
    if len(found) > 1:
        for _, link, _ in found:
            link.close()
        raise NodeError(
            "More than one node is plugged in. Leave only the one to connect plugged in."
        )
    if found:
        return found[0]
    if len(silent) > 1:
        raise NodeError(
            "More than one board did not answer. Leave only the counter node plugged in."
        )
    if not silent:
        if others[0] in NODE_KINDS:
            raise NodeError(
                f"The board plugged in is a {NAMES[others[0]]} that does not answer. "
                "Its firmware is too old to be connected from here."
            )
        what = NAMES.get(kind, "node") if kind else "node Zakvaska knows"
        raise NodeError(f"The board plugged in says it is {others[0]}, not a {what}.")
    if not may_flash:
        raise NodeError(NO_ANSWER + " Press Connect to set it up from the start.")
    return _first_flash(serial, silent[0])


def _first_flash(serial: Any, port: str) -> tuple[str, Any, dict]:
    """Put the firmware on a board that has none, and ask it who it is."""
    if node_lines.feeding_in_progress():
        raise NodeError(FEEDING)
    _say("chip")
    try:
        firmware, flash = _firmware(), _flash()
    except ImportError:
        raise NodeError(NO_ANSWER + " This Zakvaska cannot put firmware on a board.") from None
    chip = flash.chip_of(port)
    if chip is None:
        raise NodeError(NO_ANSWER + " Unplug it, plug it back in and try again.")
    bundle = firmware.bundle(COUNTER_NODE, chip)
    if bundle is None:
        raise NodeError(f"Zakvaska has no counter node firmware for this board's chip ({chip}).")
    _say("flash")
    try:
        flash.flash_full(port, bundle, _progress)
    except flash.FlashError as exc:
        log.warning("first flash failed: %s", exc)
        raise NodeError(
            "The firmware could not be put on the board. Unplug it, plug it back in and try again."
        ) from None
    _say("restart")
    link, reply = _after_restart(serial, port)
    if _who(reply) != COUNTER_NODE:
        link.close()
        raise NodeError(NO_ANSWER)
    return port, link, reply


def _after_restart(serial: Any, port: str) -> tuple[Any, dict]:
    """Open the port again once the board is back, and get its `hello`."""
    for _ in range(RESTART_TRIES):
        _sleep(RESTART_PAUSE_S)
        try:
            link = serial.open_link(port)
        except Exception:  # noqa: BLE001 - the port is away while the board restarts
            continue
        reply = _hello(link)
        if reply is not None:
            return link, reply
        link.close()
    raise NodeError("The board has not answered since it restarted. Unplug it and plug it back in.")


# --- connecting ----------------------------------------------------------------


def connect(
    ssid: str | None = None,
    psk: str | None = None,
    server_url: str | None = None,
    choose: bool = False,
) -> None:
    """Start connecting the board on USB. With no `ssid` the network is
    chosen for it; the job stops to ask if it cannot be, or if `choose` says
    the person wants to pick. Raises NodeError at once for an address that
    will not do, or a job already running."""
    url = server_url_for(server_url)
    wanted = ssid or None
    _begin("connect", lambda: _connect(wanted, psk or None, url, choose))


def _connect(ssid: str | None, psk: str | None, server_url: str, choose: bool = False) -> str | None:
    _port, link, hello = _find(may_flash=True)
    try:
        mac = node_lines.clean_mac(hello.get("mac"))
        if mac is None:
            raise NodeError("The board answered, but not in a way Zakvaska understands.")
        kind = _who(hello)
        about = {
            "kind": kind,
            "fw": hello.get("fw") if isinstance(hello.get("fw"), str) else None,
            "chip": hello.get("chip") if isinstance(hello.get("chip"), str) else None,
        }
        command: dict[str, Any] = {"cmd": "provision"}
        joined = hello.get("state") == "online" and isinstance(hello.get("ssid"), str)
        if ssid is None and joined and not choose:
            # Already on a network: only who to post to, and as whom, changes.
            ssid = hello["ssid"]
        else:
            chosen = _network(link, ssid, psk, choose)
            if chosen is None:
                return None  # stopped to ask
            ssid = chosen[0]
            command.update(ssid=chosen[0], psk=chosen[1])
        psk = None

        token = secrets.token_urlsafe(24)
        hashed = node_lines.hash_token(token)
        registry.expect(mac, hashed, server_url=server_url, **about)
        with get_sessionmaker()() as session:
            ident = lan.server_id(session)
        # Checked again at the last moment: whatever the form said, an
        # address that means "this machine" is never sent to a board.
        command.update(server_url=clean_server_url(server_url), server_id=ident, token=token)
        _say("join")
        try:
            reply = link.ask(command, timeout=PROVISION_TIMEOUT_S)
        except _silence():
            registry.forget_pending(mac)
            raise NodeError(NO_ANSWER + " Nothing was changed on it.") from None
        finally:
            command.clear()
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            registry.forget_pending(mac)
            return _refused(reply if isinstance(reply, dict) else {}, ssid)
        # From here on its posts carry the new token.
        since = registry.now()

        ip = reply.get("ip") if isinstance(reply.get("ip"), str) else hello.get("ip")
        ip = ip if isinstance(ip, str) else None
        with get_sessionmaker()() as session:
            node_lines.pair(session, mac, hashed, ip=ip, server_url=server_url, **about)
            reachable = lan.status(session).up
    finally:
        link.close()

    where = f" at {ip}" if ip else ""
    who = "Box node online" if kind == BOX_NODE else "Online"
    if not reachable:
        return (
            f"The board is on {ssid}{where}, but it cannot reach Zakvaska yet: "
            "Zakvaska is not answering the network."
        )
    _say("wait")
    waited = 0.0
    while waited < ONLINE_WAIT_S:
        if registry.heard_since(mac, since):
            live = registry.get(mac)
            return f"{who} at {live.ip}." if live and live.ip else f"{who}."
        _sleep(0.5)
        waited += 0.5
    raise NodeError(
        f"The board joined {ssid}{where}, but has not reached Zakvaska at {server_url}. "
        "Check that address, and that this computer's firewall lets it in."
    )


def _network(
    link: Any, ssid: str | None, psk: str | None, choose: bool = False
) -> tuple[str, str] | None:
    """The network to join and its password, or None after stopping to ask."""
    before = job()
    seen = list(before.networks)
    if ssid is None or not seen:
        _say("scan")
        try:
            reply = link.ask({"cmd": "scan"}, timeout=SCAN_TIMEOUT_S)
        except _silence():
            raise NodeError(NO_ANSWER + " It was asked to look for networks.") from None
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            raise NodeError("The board could not look for Wi-Fi networks. Try again.")
        seen = wifi_known.read_scan(reply.get("networks"), wifi_known.networks())
        if not seen:
            raise NodeError("The board cannot see any Wi-Fi network from where it is.")
    if ssid is None:
        pick = wifi_known.best(seen)
        if choose:
            _ask("Choose the network for the board.", seen, pick.ssid if pick else None)
            return None
        if pick is None:
            _ask("The board cannot see a network this computer knows. "
                 "Choose one and give its password.", seen, None)
            return None
        ssid = pick.ssid
    entry = next((s for s in seen if s.ssid == ssid), None)
    if entry is None:
        _ask(f"The board cannot see {ssid}. Choose another network.", seen, None)
        return None
    if not psk:
        if not entry.secure:
            return ssid, ""
        _say("password")
        psk = wifi_known.password(ssid)
        if not psk:
            _ask(f"Type the password for {ssid}.", seen, ssid)
            return None
    if not 8 <= len(psk.encode()) <= 63:
        _ask(f"A Wi-Fi password is 8 to 63 characters. Type the one for {ssid}.", seen, ssid)
        return None
    _set(networks=tuple(seen), chosen=ssid)
    return ssid, psk


def _refused(reply: dict, ssid: str | None) -> None:
    """The board said no to `provision`. Ask again, or say why."""
    error, seen = reply.get("error"), list(job().networks)
    if error == "auth":
        _ask(f"That password was not right for {ssid}. Type it again.", seen, ssid)
        return None
    if error == "not_found":
        _ask(f"The board cannot find {ssid}. Choose another network, or move it closer.", seen, None)
        return None
    if error == "timeout":
        raise NodeError(
            f"{ssid} did not let the board on in time. Move it closer to the router and try again."
        )
    raise NodeError("The board would not take those details. Nothing was changed on it.")


# --- firmware ------------------------------------------------------------------


def the_node(session: Session, kind: str = COUNTER_NODE) -> Node | None:
    """The node of this kind this notebook is paired with, if it is."""
    return session.scalars(
        select(Node).where(Node.kind == kind).order_by(Node.paired_at.desc())
    ).first()


def request_update(session: Session, kind: str = COUNTER_NODE) -> str:
    """Update a node: over Wi-Fi if it is posting, else over USB.
    Returns "wifi" or "usb". Raises NodeError when it cannot be started."""
    if kind not in NODE_KINDS:
        raise NodeError("There is no such node.")
    if kind == COUNTER_NODE and node_lines.feeding_in_progress():
        raise NodeError(FEEDING)
    node = the_node(session, kind)
    live = registry.online(node.mac) if node is not None else None
    if node is not None and live is not None:
        try:
            chip = firmware_chip(kind, live.chip or node.chip, live.transport)
        except ReaderUnknown:
            raise NodeError("The node has not said yet which tag reader it has. "
                            "Try again in a minute.") from None
        bundle = newer_firmware(chip, live.fw or node.fw, kind)
        if bundle is None:
            raise NodeError("The node is already on the newest firmware this Zakvaska has.")
        registry.offer(node.mac, node_lines.Offer(
            version=bundle.version, url=f"/api/nodes/firmware/{chip}.bin",
            size=bundle.app_size, sha256=bundle.app_sha256,
        ))
        return "wifi"
    if not usb_ports():
        raise NodeError("The node is not on Wi-Fi and not plugged in. Plug it in to update it.")
    _begin("update", lambda: _update_usb(kind))
    return "usb"


def _update_usb(kind: str = COUNTER_NODE) -> str:
    port, link, hello = _find(may_flash=False, kind=kind)
    try:
        chip, fw, mac = hello.get("chip"), hello.get("fw"), hello.get("mac")
        mac = node_lines.clean_mac(mac) if isinstance(mac, str) else None
        heard = registry.get(mac) if mac else None
        try:
            chip = firmware_chip(kind, chip if isinstance(chip, str) else None,
                                 heard.transport if heard is not None else None)
        except ReaderUnknown:
            return ("Not updated: this board has more than one build and has not said "
                    "which tag reader it has. Update it over Wi-Fi instead.")
        bundle = newer_firmware(chip, fw if isinstance(fw, str) else None, kind)
        if bundle is None:
            return f"Already on the newest firmware ({fw})." if fw else "Nothing newer to send."
        if kind == COUNTER_NODE and node_lines.feeding_in_progress():
            raise NodeError(FEEDING)
        flash, serial = _flash(), _serial()
        _say("update")
        try:
            flash.ota_usb(link, bundle, _progress)
        except flash.FlashError as exc:
            log.warning("update over USB failed: %s", exc)
            raise NodeError(
                "The update did not go through. The board is still on the firmware it had."
            ) from None
    finally:
        link.close()
    _say("restart")
    link, hello = _after_restart(serial, port)
    link.close()
    now = hello.get("fw")
    mac = node_lines.clean_mac(hello.get("mac"))
    if mac is not None and isinstance(now, str):
        with get_sessionmaker()() as session:
            node = node_lines.by_mac(session, mac)
            if node is not None:
                node.fw = now
                session.commit()
    if now != bundle.version:
        raise NodeError(
            f"The board restarted but says it is on {now}, not {bundle.version}. "
            "It may have gone back to the firmware it had."
        )
    return f"Updated to {bundle.version}."


# --- the browser's own serial port -------------------------------------------------


def web_begin(kind: object, mac: object, fw: object, chip: object, server_url: str | None) -> dict:
    """A browser holding the board's serial port is about to provision it:
    make the token it will send. Kept as a pairing under way, not a row."""
    if kind != COUNTER_NODE:
        raise NodeError("That board is not a counter node.")
    if lan.network_port() is None:
        raise NodeError(
            "Zakvaska is answering this computer only. Switch on “Let paired nodes "
            "reach Zakvaska” under Nodes on your network first."
        )
    address = node_lines.clean_mac(mac)
    if address is None:
        raise NodeError("The board answered, but not in a way Zakvaska understands.")
    url = server_url_for(server_url)
    token = secrets.token_urlsafe(24)
    registry.expect(
        address, node_lines.hash_token(token), kind=COUNTER_NODE, server_url=url,
        fw=fw[:32] if isinstance(fw, str) else None,
        chip=chip[:16] if isinstance(chip, str) else None,
    )
    with get_sessionmaker()() as session:
        ident = lan.server_id(session)
    return {"token": token, "server_url": url, "server_id": ident}


def web_done(session: Session, mac: object, ok: bool, ip: object) -> bool:
    """How it went in the browser. Returns whether the node is now paired."""
    address = node_lines.clean_mac(mac)
    waiting = registry.pending(address) if address else None
    if address is None:
        return False
    if waiting is None:
        # Its first post may already have paired it.
        node = node_lines.by_mac(session, address)
        return bool(ok and node is not None and node.paired)
    if not ok:
        registry.forget_pending(address)
        return False
    node_lines.pair(
        session, address, waiting.token_sha256, kind=waiting.kind, fw=waiting.fw,
        chip=waiting.chip, server_url=waiting.server_url,
        ip=ip[:45] if isinstance(ip, str) else None,
    )
    _redraw()
    return True


# --- what the card shows -------------------------------------------------------


@dataclass(frozen=True)
class BoxPanel:
    """The proofing box's node, as the same card shows it: it is connected
    with the same button, plugged in on its own."""

    node: Node
    live: node_lines.LiveNode | None
    offer: node_lines.Offer | None
    fw: str | None
    newer: str | None

    @property
    def paired(self) -> bool:
        return self.node.paired


def box_panel(session: Session) -> BoxPanel | None:
    node = the_node(session, BOX_NODE)
    if node is None:
        return None
    heard = registry.get(node.mac)
    live = registry.online(node.mac) if node.paired else None
    fw = (live.fw if live else None) or node.fw
    chip = (live.chip if live else None) or node.chip
    bundle = newer_firmware(chip, fw, BOX_NODE)
    return BoxPanel(
        node=node, live=live, offer=heard.offer if heard is not None else None,
        fw=fw, newer=bundle.version if bundle is not None else None,
    )


@dataclass(frozen=True)
class Panel:
    job: Job
    lan: lan.Status
    #: How many boards are on USB. None when this install cannot look.
    usb: int | None
    node: Node | None
    #: The node as it is now, if it has posted lately.
    live: node_lines.LiveNode | None
    #: An update asked for over Wi-Fi, and how it went.
    offer: node_lines.Offer | None
    fw: str | None
    #: The bundled version, when it is newer than what the node runs.
    newer: str | None
    feeding: bool
    server_url: str | None
    server_url_by_number: str | None
    #: The paired bridges, and a sender being turned away for want of a
    #: pairing: most likely a bridge from before anything was paired.
    bridges: tuple[bridges.Row, ...] = ()
    unpaired_bridge: bridges.Refused | None = None
    box: BoxPanel | None = None
    #: Carried by the status poll, so the form is redrawn only on a change.
    form_key: str = field(default="")

    @property
    def paired(self) -> bool:
        return self.node is not None and self.node.paired


def panel(session: Session) -> Panel:
    node = the_node(session)
    ports = usb_ports()
    heard = registry.get(node.mac) if node is not None else None
    live = registry.online(node.mac) if node is not None and node.paired else None
    fw = (live.fw if live else None) or (node.fw if node else None)
    chip = (live.chip if live else None) or (node.chip if node else None)
    try:
        chip = firmware_chip(COUNTER_NODE, chip, live.transport if live else None)
    except ReaderUnknown:
        chip = None  # nothing offered until the node says
    bundle = newer_firmware(chip, fw)
    by_name, by_number = server_urls()
    current = job()
    usb = None if ports is None else len(ports)
    paired = node is not None and node.paired
    return Panel(
        job=current,
        lan=lan.status(session),
        usb=usb,
        node=node,
        live=live,
        offer=heard.offer if heard is not None else None,
        fw=fw,
        newer=bundle.version if bundle is not None else None,
        feeding=node_lines.feeding_in_progress(),
        server_url=node.server_url if node is not None and node.server_url else by_name,
        server_url_by_number=by_number,
        bridges=bridges.rows(session),
        unpaired_bridge=bridges.needs_pairing(session),
        box=box_panel(session),
        form_key=f"{current.rev}.{'x' if usb is None else min(usb, 1)}.{int(paired)}",
    )
