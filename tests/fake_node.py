"""A counter node that is not there: the USB side of `docs/node-protocol.md`.

`FakeNode` answers the contract's commands (`hello`, `scan`, `provision`,
`forget`, the three `ota_*`) the way the firmware is specified to, with a
house full of made-up networks around it. It can be a new board that says
nothing until firmware is "put on" it, a board that has gone quiet, or some
other node entirely.

`install` puts it where the app looks: it replaces the three seams in
`app.services.nodes` (`_serial`, `_firmware`, `_flash`) with stand-ins that
hold these fakes, so no test opens a serial port, lists USB devices or runs
esptool. Once provisioned, `post` sends lines to the app as the node would
over Wi-Fi, through the test client.
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from app.services import nodes

MAC = "aa:bb:cc:dd:ee:01"
PORT = "/dev/cu.usbmodem-fake1"
#: Made-up networks, as a scan would list them. Nothing here is real.
HOME, HOME_5G, CAFE, OPEN = "Rye Loft", "Rye Loft 5G", "Corner Cafe", "Library Free"
HOME_PSK = "caraway-and-malt"

_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class NodeTimeout(Exception):
    pass


class PortBusy(Exception):
    pass


class FlashError(Exception):
    pass


@dataclass(frozen=True)
class PortInfo:
    device: str
    serial: str | None = None


@dataclass(frozen=True)
class Bundle:
    node: str
    chip: str
    version: str
    app_path: Path
    app_size: int
    app_sha256: str
    flash_args: list
    flash_size: str = "4MB"
    flash_mode: str = "dio"
    flash_freq: str = "80m"


def make_bundle(tmp_path: Path, version: str = "0.5.1", chip: str = "esp32s3",
                node: str = "counter-node") -> Bundle:
    """A bundle whose image is a few kilobytes of nothing in particular."""
    image = tmp_path / f"{node}-{chip}-firmware.bin"
    data = bytes(range(256)) * 20
    image.write_bytes(data)
    return Bundle(
        node=node, chip=chip, version=version, app_path=image, app_size=len(data),
        app_sha256=hashlib.sha256(data).hexdigest(), flash_args=[(0x10000, image)],
    )


class FakeNode:
    def __init__(
        self,
        *,
        node: str = "counter-node",
        fw: str = "0.5.0",
        chip: str = "esp32s3",
        mac: str = MAC,
        blank: bool = False,
        ip: str = "192.168.50.23",
    ) -> None:
        self.node, self.fw, self.chip, self.mac, self.ip = node, fw, chip, mac, ip
        #: A new board: nothing answers until firmware has been written.
        self.blank = blank
        #: Commands to stay silent to, by name ("hello", "provision"...).
        self.deaf: set[str] = set()
        #: What is in the air, and the password each network takes ("" is open).
        self.air: list[dict] = [
            {"ssid": HOME, "rssi": -48, "ch": 6, "secure": True},
            {"ssid": HOME_5G, "rssi": -41, "ch": 44, "secure": True},
            {"ssid": CAFE, "rssi": -70, "ch": 11, "secure": True},
            {"ssid": OPEN, "rssi": -80, "ch": 1, "secure": False},
        ]
        self.passwords = {HOME: HOME_PSK, HOME_5G: HOME_PSK, CAFE: "flat-white-99", OPEN: ""}
        #: Networks that are listed but never let anyone on in time.
        self.slow: set[str] = set()
        # What the node has stored (its NVS).
        self.networks: list[str] = []
        self.ssid: str | None = None
        self.server_url: str | None = None
        self.token: str | None = None
        self.server_id: str | None = None
        self.slot, self.pending = "ota_0", False
        #: Every command it was sent, in order.
        self.heard: list[dict] = []
        self._ota: dict | None = None

    # --- USB ----------------------------------------------------------------

    def command(self, cmd: dict) -> dict | None:
        """One command line. None is silence: the asker times out."""
        self.heard.append(dict(cmd))
        name = cmd.get("cmd")
        if self.blank or name in self.deaf:
            return None
        handler = getattr(self, f"_{name}", None) if isinstance(name, str) else None
        if handler is None:
            return {"re": name, "ok": False, "error": "unknown"}
        return {"re": name, **handler(cmd)}

    def _hello(self, cmd: dict) -> dict:
        reply = {
            "ok": True, "node": self.node, "fw": self.fw, "chip": self.chip, "mac": self.mac,
            "state": "online" if self.ssid else "unprovisioned",
            "route": "usb", "paired": self.token is not None,
            "networks": len(self.networks), "slot": self.slot, "pending": self.pending,
            "flash_mb": 4,
        }
        if self.ssid:
            reply.update(ssid=self.ssid, ip=self.ip, rssi=-50)
        if self.server_url:
            reply["server_url"] = self.server_url
        return reply

    def _scan(self, cmd: dict) -> dict:
        return {"ok": True, "networks": sorted(self.air, key=lambda n: -n["rssi"])}

    def _provision(self, cmd: dict) -> dict:
        url, token = cmd.get("server_url"), cmd.get("token")
        if (
            not isinstance(url, str) or not url.startswith("http://") or not 8 <= len(url) <= 120
            or not isinstance(token, str) or not _TOKEN.match(token)
        ):
            return {"ok": False, "error": "bad_request"}
        ident = cmd.get("server_id", "")
        host = url.split("//", 1)[1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]")
        if (
            not isinstance(ident, str) or not re.fullmatch(r"([a-z0-9]{6,32})?", ident)
            or host in ("localhost", "0.0.0.0", "::1") or host.startswith("127.")
        ):
            return {"ok": False, "error": "bad_request"}
        if "ssid" in cmd:
            ssid, psk = cmd.get("ssid"), cmd.get("psk", "")
            if (
                not isinstance(ssid, str) or not 1 <= len(ssid.encode()) <= 32
                or not isinstance(psk, str) or not (psk == "" or 8 <= len(psk) <= 63)
            ):
                return {"ok": False, "error": "bad_request"}
            if ssid not in self.passwords or not any(n["ssid"] == ssid for n in self.air):
                return {"ok": False, "error": "not_found"}
            if ssid in self.slow:
                return {"ok": False, "error": "timeout"}
            if psk != self.passwords[ssid]:
                return {"ok": False, "error": "auth"}
            self.networks = ([ssid] + [n for n in self.networks if n != ssid])[:3]
            self.ssid = ssid
        elif not self.networks:
            return {"ok": False, "error": "bad_request"}
        # Nothing was stored until here: a refusal leaves what was before.
        self.server_url, self.server_id, self.token = url, ident, token
        return {"ok": True, "ip": self.ip, "rssi": -50}

    def _forget(self, cmd: dict) -> dict:
        self.networks, self.ssid, self.server_url, self.token = [], None, None, None
        return {"ok": True}

    def _ota_begin(self, cmd: dict) -> dict:
        self._ota = {"size": cmd.get("size"), "sha256": cmd.get("sha256"), "data": b"", "i": 0}
        return {"ok": True, "chunk": 3072}

    def _ota_chunk(self, cmd: dict) -> dict:
        if self._ota is None or cmd.get("i") != self._ota["i"]:
            return {"ok": False, "error": "order", "want": self._ota["i"] if self._ota else 0}
        self._ota["data"] += base64.b64decode(cmd.get("b64", ""))
        self._ota["i"] += 1
        return {"ok": True, "i": cmd["i"]}

    def _ota_end(self, cmd: dict) -> dict:
        ota, self._ota = self._ota, None
        if ota is None or hashlib.sha256(ota["data"]).hexdigest() != ota["sha256"]:
            return {"ok": False, "error": "sha256"}
        return {"ok": True}

    # --- Wi-Fi ----------------------------------------------------------------

    def headers(self, token: str | None = None) -> dict[str, str]:
        return {
            "X-Node-Token": self.token if token is None else token,
            "X-Node-Mac": self.mac, "X-Node-Fw": self.fw, "X-Node-Chip": self.chip,
            "X-Node-Slot": self.slot, "X-Node-Pending": "1" if self.pending else "0",
            "Content-Type": "text/plain",
        }

    def post(self, client, *lines: str, token: str | None = None):
        """Post lines to the app as the node does over Wi-Fi. No lines is
        its heartbeat."""
        return client.post(
            "/api/nodes/lines", content="\n".join(lines), headers=self.headers(token)
        )


class FakeLink:
    def __init__(self, node: FakeNode, port: str) -> None:
        self.node, self.port, self.closed = node, port, False
        #: What the board said of itself as it started (node_serial.Link.heard).
        self.heard = getattr(node, "boot_name", None)

    def ask(self, cmd: dict, timeout: float = 5.0) -> dict:
        assert not self.closed, "asked on a closed link"
        reply = self.node.command(cmd)
        if reply is None:
            raise NodeTimeout(f"no answer to {cmd.get('cmd')}")
        return reply

    def close(self) -> None:
        self.closed = True

    def __enter__(self) -> FakeLink:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class Bench:
    """Everything plugged in, and everything done to it."""

    def __init__(self) -> None:
        self.boards: dict[str, FakeNode] = {}
        self.bundles: dict[tuple[str, str], Bundle] = {}
        self.links: list[FakeLink] = []
        self.flashed: list[tuple[str, str]] = []   # (port, version)
        self.updated: list[tuple[str, str]] = []   # (mac, version)
        #: Chips esptool would report, by port. Defaults to the board's own.
        self.chip_ids: dict[str, str | None] = {}
        self.flash_fails = False

    def plug(self, node: FakeNode, port: str = PORT) -> FakeNode:
        self.boards[port] = node
        return node

    def carry(self, bundle: Bundle) -> Bundle:
        self.bundles[(bundle.node, bundle.chip)] = bundle
        return bundle

    # node_serial

    def ports(self) -> list[PortInfo]:
        return [PortInfo(device) for device in self.boards]

    def open_link(self, port: str) -> FakeLink:
        link = FakeLink(self.boards[port], port)
        self.links.append(link)
        return link

    # node_firmware

    def bundle(self, node: str, chip: str) -> Bundle | None:
        return self.bundles.get((node, chip))

    @staticmethod
    def is_newer(bundle_version: str, node_fw: str) -> bool:
        def numbers(v: str) -> tuple[int, ...]:
            return tuple(int(part) for part in v.split("."))

        return numbers(bundle_version) > numbers(node_fw)

    # node_flash

    def chip_of(self, port: str) -> str | None:
        return self.chip_ids.get(port, self.boards[port].chip)

    def flash_full(self, port: str, bundle: Bundle, progress) -> None:
        if self.flash_fails:
            raise FlashError("A fatal error occurred: no serial data received")
        progress(0.5, "writing")
        board = self.boards[port]
        board.blank, board.node, board.fw = False, bundle.node, bundle.version
        self.flashed.append((port, bundle.version))
        progress(1.0, "done")

    def ota_usb(self, link: FakeLink, bundle: Bundle, progress) -> None:
        if self.flash_fails:
            raise FlashError("the node refused ota_end: sha256")
        progress(0.5, "sending")
        link.node.fw = bundle.version
        self.updated.append((link.node.mac, bundle.version))


def install(monkeypatch) -> Bench:
    """Put a bench where the app looks for USB, firmware and esptool."""
    bench = Bench()
    monkeypatch.setattr(nodes, "_serial", lambda: SimpleNamespace(
        ports=bench.ports, open_link=bench.open_link, NodeTimeout=NodeTimeout, PortBusy=PortBusy,
        PortInfo=PortInfo,
    ))
    monkeypatch.setattr(nodes, "_firmware", lambda: SimpleNamespace(
        bundle=bench.bundle, is_newer=bench.is_newer,
        chips=lambda node: [chip for (kind, chip) in bench.bundles if kind == node],
    ))
    monkeypatch.setattr(nodes, "_flash", lambda: SimpleNamespace(
        chip_of=bench.chip_of, flash_full=bench.flash_full, ota_usb=bench.ota_usb,
        FlashError=FlashError,
    ))
    return bench


# --- this computer, as the app asks about it ----------------------------------------

HARDWARE_PORTS = """
Hardware Port: Ethernet Adapter (en4)
Device: en4
Ethernet Address: 00:00:5e:00:53:01

Hardware Port: Wi-Fi
Device: en0
Ethernet Address: 00:00:5e:00:53:02

Hardware Port: Thunderbolt Bridge
Device: bridge0
Ethernet Address: 00:00:5e:00:53:03
"""


class Tools:
    """What `wifi_known.run` would have run, answered from here instead.
    Every call is kept, so a test can say which programs were asked."""

    def __init__(self) -> None:
        self.known: list[str] = [HOME, HOME_5G, "Granary Guest"]
        self.keychain: dict[str, str] = {HOME: HOME_PSK, HOME_5G: HOME_PSK}
        self.hostname = "bakery-mac"
        self.calls: list[list[str]] = []

    def run(self, args: list[str], timeout: float) -> str | None:
        self.calls.append(list(args))
        if args[:2] == ["networksetup", "-listallhardwareports"]:
            return HARDWARE_PORTS
        if args[:2] == ["networksetup", "-listpreferredwirelessnetworks"]:
            return "Preferred networks on en0:\n" + "".join(f"\t{n}\n" for n in self.known)
        if args[0] == "security":
            ssid = args[args.index("-a") + 1]
            return f"{self.keychain[ssid]}\n" if ssid in self.keychain else None
        if args[0] == "scutil":
            return self.hostname + "\n"
        raise AssertionError(f"a test tried to run {args[0]}")

    def asked(self, program: str) -> int:
        return sum(1 for call in self.calls if call[0] == program)


def setup(monkeypatch) -> tuple[Bench, Tools]:
    """A clean bench and a made-up computer, with everything live forgotten
    and the job run in line. Nothing real can be reached from here."""
    from app import lan
    from app.services import bridges, jar_ident, node_lines, scale_live, station, wifi_known

    bench, tools = install(monkeypatch), Tools()
    nodes.reset()
    node_lines.registry.reset()
    bridges.watch.reset()
    scale_live.hub.reset()
    jar_ident.reader.reset()
    station.cancel()
    monkeypatch.setattr(wifi_known, "run", tools.run)
    monkeypatch.setattr(wifi_known, "system", lambda: "mac")
    monkeypatch.setattr(nodes, "lan_ip", lambda: "192.168.50.2")
    monkeypatch.setattr(nodes, "_spawn", lambda work: work())
    bench.on_sleep = None
    monkeypatch.setattr(nodes, "_sleep", lambda s: bench.on_sleep and bench.on_sleep())
    # The network listener, as if it were up on its usual port.
    monkeypatch.setattr(lan._state, "server", SimpleNamespace(should_exit=False))
    monkeypatch.setattr(lan._state, "port", lan.NETWORK_PORT)
    monkeypatch.setattr(lan._state, "error", None)
    return bench, tools


def heartbeat(node: FakeNode):
    """A callable that has `node` post an empty body over Wi-Fi, if it has
    been given a token: what the app waits for after provisioning."""
    from app.db import get_sessionmaker
    from app.services import node_lines

    def beat() -> None:
        if node.token is None:
            return
        with get_sessionmaker()() as session:
            row = node_lines.authenticate(session, node.token, node.mac)
            if row is not None:
                node_lines.handle(session, row, "", ip=node.ip, fw=node.fw, chip=node.chip)

    return beat


def pair(session, node: FakeNode, token: str = "made-up-token-0123456789") -> None:
    """Pair `node` with the notebook directly, as provisioning would have."""
    from app.services import node_lines

    node.token = token
    node.ssid = node.ssid or HOME
    node_lines.pair(
        session, node.mac, node_lines.hash_token(token),
        kind=node.node, fw=node.fw, chip=node.chip, ip=node.ip,
    )
