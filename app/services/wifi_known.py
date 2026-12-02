"""The Wi-Fi networks this computer already knows, and the one to give a node.

When a node is connected it scans, and the app looks for a network in that
scan that this computer has joined before, so that nobody has to type a
network name, and usually not a password either.

- **macOS**: `networksetup` lists the remembered networks; the password is
  asked of the Keychain with `security`, which puts up the system's own
  prompt. The person at the computer answers it, or does not.
- **Linux**: NetworkManager's `nmcli`, for both.
- Anything else, or either tool missing: no known networks, and the page
  asks for a network and a password instead.

A password is read at the moment it is sent to the node and at no other
time. It is returned to the caller and kept nowhere: not stored, not logged,
not put in an exception. A prompt refused, a prompt nobody answered and a
network with no saved password all read the same here: there is none.

Every external program goes through `run`, which is the one thing a test
replaces. Nothing in the suite may start `networksetup`, `security` or
`nmcli`.
"""

from __future__ import annotations

import subprocess
import sys
from dataclasses import dataclass

#: Long enough to read a Keychain prompt and type the Mac's password.
PROMPT_TIMEOUT_S = 90.0
QUICK_TIMEOUT_S = 5.0
#: Channels above this are 5 GHz (`docs/node-protocol.md`, "scan").
LAST_24GHZ_CHANNEL = 14


def run(args: list[str], timeout: float) -> str | None:
    """Run one program and return what it printed, or None if it could not
    be run, did not finish in time, or said no. Never raises, and never
    says what it was asked: the arguments can hold a network's name."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed programs, no shell
            args, capture_output=True, text=True, timeout=timeout, check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return done.stdout if done.returncode == 0 else None


def system() -> str:
    """"mac", "linux" or "" for a system this knows nothing about."""
    if sys.platform == "darwin":
        return "mac"
    return "linux" if sys.platform.startswith("linux") else ""


# --- macOS ---------------------------------------------------------------------


def mac_wifi_device(listing: str) -> str | None:
    """The Wi-Fi interface ("en0") in `networksetup -listallhardwareports`."""
    wifi = False
    for raw in listing.splitlines():
        line = raw.strip()
        if line.startswith("Hardware Port:"):
            wifi = line.split(":", 1)[1].strip() in ("Wi-Fi", "AirPort")
        elif wifi and line.startswith("Device:"):
            return line.split(":", 1)[1].strip() or None
    return None


def mac_preferred(listing: str) -> list[str]:
    """The names in `networksetup -listpreferredwirelessnetworks`: a heading,
    then one name to a line, each behind a tab."""
    names = []
    for raw in listing.splitlines()[1:]:
        name = raw.strip("\r\n")
        name = name[1:] if name.startswith("\t") else name.strip()
        if name:
            names.append(name)
    return names


def _mac_networks() -> list[str]:
    ports = run(["networksetup", "-listallhardwareports"], QUICK_TIMEOUT_S)
    device = mac_wifi_device(ports or "")
    if device is None:
        return []
    listing = run(["networksetup", "-listpreferredwirelessnetworks", device], QUICK_TIMEOUT_S)
    return mac_preferred(listing or "")


def _mac_password(ssid: str) -> str | None:
    found = run(
        ["security", "find-generic-password", "-D", "AirPort network password", "-a", ssid, "-w"],
        PROMPT_TIMEOUT_S,
    )
    return _one_line(found)


# --- Linux ---------------------------------------------------------------------


def nmcli_wifi(listing: str) -> list[str]:
    """The Wi-Fi connections in `nmcli -t -f NAME,TYPE connection show`.
    One `name:type` to a line; a colon inside a name is written `\\:`."""
    names = []
    for line in listing.splitlines():
        name, sep, kind = line.rpartition(":")
        if sep and kind.strip() in ("802-11-wireless", "wifi") and name:
            names.append(name.replace("\\:", ":").replace("\\\\", "\\"))
    return names


def _linux_networks() -> list[str]:
    listing = run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"], QUICK_TIMEOUT_S)
    return nmcli_wifi(listing or "")


def _linux_password(ssid: str) -> str | None:
    found = run(
        ["nmcli", "-s", "-g", "802-11-wireless-security.psk", "connection", "show", "id", ssid],
        QUICK_TIMEOUT_S,
    )
    return _one_line(found)


# --- either --------------------------------------------------------------------


def _one_line(text: str | None) -> str | None:
    if not text:
        return None
    line = text.splitlines()[0].rstrip("\r\n") if text.splitlines() else ""
    return line or None


def networks() -> list[str]:
    """The names of the networks this computer remembers, in its own order
    of preference. Empty when that cannot be known."""
    kind = system()
    found = _mac_networks() if kind == "mac" else _linux_networks() if kind == "linux" else []
    seen: set[str] = set()
    return [name for name in found if not (name in seen or seen.add(name))]


def password(ssid: str) -> str | None:
    """The saved password for `ssid`, or None. On a Mac this is what raises
    the Keychain prompt, and it can take as long as the person does."""
    kind = system()
    if not ssid or kind not in ("mac", "linux"):
        return None
    return _mac_password(ssid) if kind == "mac" else _linux_password(ssid)


@dataclass(frozen=True)
class Seen:
    """One network in a node's scan."""

    ssid: str
    rssi: int
    channel: int | None
    secure: bool
    known: bool = False

    @property
    def is_24ghz(self) -> bool:
        return self.channel is None or self.channel <= LAST_24GHZ_CHANNEL


def read_scan(raw: object, known: list[str] | None = None) -> list[Seen]:
    """A node's `scan` reply as a list, strongest first, each marked with
    whether this computer knows it. Anything malformed is left out."""
    remembered = set(known or [])
    seen: dict[str, Seen] = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        ssid, rssi, channel = item.get("ssid"), item.get("rssi"), item.get("ch")
        if not isinstance(ssid, str) or not ssid or len(ssid.encode()) > 32:
            continue
        strength = rssi if isinstance(rssi, int) and not isinstance(rssi, bool) else -100
        entry = Seen(
            ssid=ssid,
            rssi=strength,
            channel=channel if isinstance(channel, int) and not isinstance(channel, bool) else None,
            secure=item.get("secure") is not False,
            known=ssid in remembered,
        )
        if ssid not in seen or entry.rssi > seen[ssid].rssi:
            seen[ssid] = entry
    return sorted(seen.values(), key=lambda s: -s.rssi)


def best(scan: list[Seen]) -> Seen | None:
    """The network to offer first: one this computer knows, a 2.4 GHz one
    before a 5 GHz one (every board can join the first), then the
    strongest. None when the node can see nothing this computer knows."""
    known = [s for s in scan if s.known]
    if not known:
        return None
    return min(known, key=lambda s: (not s.is_24ghz, -s.rssi))
