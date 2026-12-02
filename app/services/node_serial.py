"""A node on the end of a USB cable: finding it, and asking it things.

The contract is `docs/node-protocol.md`, section 1. A node prints one JSON
object per line. A line this side writes that is a JSON object with `"cmd"`
gets exactly one line back with `"re"` set to the command's name; everything
else the node prints meanwhile (weights, status, another firmware's chatter)
is an event and is stepped over.

pyserial is imported only when a port is really looked for or opened. In a
container there is no USB and there may be no pyserial either, and then
there are simply no ports.

A bridge may be reading the same port. `open_link` asks it to let go first
(`app/services/node_bridge.py`) and both sides open the port exclusively, so
the worst that happens is a refusal, never two readers sharing the bytes.

**A password only passes through here.** A `provision` carries a Wi-Fi
password and a token. Nothing in this module keeps a command after it is
written, no exception raised here has the command or any part of it in its
message or its arguments (not even its name), and the one place traffic is
logged (`_trace`, at debug level) writes the values of `"psk"` and `"token"`
as `***`, whichever way the line was going.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from app.services import node_bridge

#: Every Espressif board with native USB.
ESPRESSIF_VID = 0x303A
BAUD = 115200
#: How long the bridge is asked to stay off a port that is being talked to.
#: Each `ask` asks again, so this only has to outlast the gap between two.
HOLD_S = 30.0
#: A long line is written in pieces with a pause between, as the bridge
#: writes them: the board's USB buffer is small. (A node that has said how
#: much it can take at once is written to whole: `Link.send(fast=True)`.)
WRITE_CHUNK, WRITE_PAUSE_S = 128, 0.01
#: How long a node is given to say its boot line after the port is opened,
#: and how long after the line before it is written to. A blank board says
#: nothing and simply costs the wait.
BOOT_WAIT_S, BOOT_SETTLE_S = 3.0, 0.4
#: How long a newly opened port is listened to for a board that is starting.
LISTEN_S = 0.4
#: A line longer than this is not one of ours: drop what has piled up.
MAX_LINE = 16 * 1024


log = logging.getLogger(__name__)

#: Never written down, in a log or anywhere else.
SECRET_KEYS = ("psk", "token")
_SECRET = re.compile(
    r'("(?:' + "|".join(SECRET_KEYS) + r')"\s*:\s*)("(?:[^"\\]|\\.)*"?|[^,}\s]+)'
)
_BULK = re.compile(r'("b64"\s*:\s*")[^"]{16,}')


def redact(line: str) -> str:
    """A line of serial traffic as it may be logged: every `"psk"` and
    `"token"` value is `***`. Works on the text, not the JSON, so half a
    line and a line that is not quite JSON are covered too. A piece of
    firmware is cut short: it is not a secret, only three thousand bytes."""
    return _BULK.sub(r"\1...", _SECRET.sub(r'\1"***"', line))


def _trace(direction: str, line: str) -> None:
    if log.isEnabledFor(logging.DEBUG):
        log.debug("%s %s", direction, redact(line.strip()))


@dataclass(frozen=True)
class PortInfo:
    device: str
    serial: str | None


class NodeTimeout(Exception):
    """The node did not answer in time."""


class PortBusy(Exception):
    """The port could not be opened or written to: something else has it,
    or it has gone."""


def _comports() -> list[Any]:
    from serial.tools import list_ports

    return list(list_ports.comports())


def ports() -> list[PortInfo]:
    """The attached Espressif boards. Opens nothing."""
    try:
        found = _comports()
    except Exception:  # noqa: BLE001 - no pyserial, no USB, no permission: no ports
        return []
    ours = sorted(
        (PortInfo(p.device, getattr(p, "serial_number", None) or None)
         for p in found if getattr(p, "vid", None) == ESPRESSIF_VID),
        key=lambda p: p.device,
    )
    # macOS lists each port twice; the cu. one does not wait for a carrier.
    callout = [p for p in ours if "/cu." in p.device]
    return callout or ours


class Link:
    """One open port. `raw` is anything with `read(n)`, `write(bytes)` and
    `close()`, whose `read` comes back within a moment when there is nothing
    to read: a `serial.Serial` with a short timeout, or a fake in tests."""

    def __init__(self, raw: Any, port: str | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.raw, self.port = raw, port
        self.clock, self.sleep = clock, sleep
        self._buf = b""
        self._closed = False
        self.heard: str | None = None

    def __enter__(self) -> Link:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def ask(self, cmd: dict, timeout: float = 5.0) -> dict:
        """Write one command and return its reply."""
        name = self.send(cmd, hold=timeout + 5.0)
        reply = self.hear(name, timeout)
        if reply is None:
            # Says nothing of what was asked: see the top of this file.
            raise NodeTimeout(f"the node did not answer in {timeout:g} s")
        return reply

    def send(self, cmd: dict, fast: bool = False, hold: float = HOLD_S) -> str:
        """Write one command and do not wait for its reply: `hear` is how the
        replies are collected. Returns the command's name. `fast` writes the
        line whole, with no pauses, and is only for a node that has said how
        much it can take at once (the window of an update)."""
        name = cmd.get("cmd")
        if not isinstance(name, str) or not name:
            raise ValueError('a command needs a "cmd"')
        if self.port:
            node_bridge.ports.hold(self.port, max(HOLD_S, hold))
        text = json.dumps(cmd, separators=(",", ":"))
        _trace("->", text)
        if not self._write(text.encode() + b"\n", fast):
            # Raised out here, not where the write failed: an exception made
            # there would carry the failed one along, and that one may hold
            # the bytes it could not write.
            raise PortBusy("the port stopped taking what was written to it")
        return name

    def end_line(self) -> None:
        """Write a bare newline. After a write that failed part way the node
        is left holding half a line, and the next thing written would be
        taken for the rest of it. An empty line is nothing to a node."""
        if not self._write(b"\n"):
            raise PortBusy("the port stopped taking what was written to it")

    def hear(self, name: str, timeout: float) -> dict | None:
        """The next reply to a command called `name`, or None when none
        comes within `timeout`. Events and other replies are stepped over.
        Replies that arrived behind this one wait for the next call."""
        end = self.clock() + timeout
        while True:
            for line in self._lines():
                _trace("<-", line)
                reply = _reply(line)
                if reply is not None and reply.get("re") == name:
                    return reply
            if self.clock() >= end:
                return None
            chunk = self._read()
            if chunk:
                self._buf += chunk

    def _read(self) -> bytes:
        """What has arrived, without waiting for more. A serial port's
        `read(n)` waits its whole timeout for all `n` bytes, which would add
        a tenth of a second to every reply: ask for what is there, or for the
        one byte whose arrival ends the wait."""
        try:
            waiting = self.raw.in_waiting
        except Exception:  # noqa: BLE001 - a fake with no count, or a port that will not say
            return self.raw.read(4096)
        return self.raw.read(max(1, min(int(waiting), 4096)))

    def settle(self, seconds: float = BOOT_WAIT_S) -> bool:
        """Wait for the node to finish starting. Opening the port restarts
        the board, and anything written while it is still starting is not
        only lost: it sits in the chip's USB receiver and leaves the new
        firmware deaf until the board is next flashed or power-cycled (seen
        on the real ESP32-S3). So nothing is written until the node has said
        its boot line, or has had long enough to. Returns whether it spoke."""
        end = self.clock() + seconds
        while self.clock() < end:
            chunk = self.raw.read(4096)
            if chunk:
                self._buf += chunk
            for line in self._lines():
                _trace("<-", line)
                if line.lstrip().startswith('{"type":"hello"'):
                    try:
                        name = json.loads(line).get("node")
                    except ValueError:
                        name = None
                    # Who it says it is as it starts. Firmware from before
                    # the `hello` command says this and nothing else, and it
                    # is what keeps a box node from being taken for blank.
                    self.heard = name if isinstance(name, str) and name else None
                    self.sleep(BOOT_SETTLE_S)  # its setup carries on a moment after the line
                    return True
        return False

    def wait_if_starting(self) -> None:
        """Opening the port does not restart the board, but the board may be
        starting anyway (it was just flashed, or just plugged in). Listen a
        moment; if it is in the middle of saying so, wait for it to finish."""
        end = self.clock() + LISTEN_S
        heard = b""
        while self.clock() < end:
            heard += self.raw.read(4096) or b""
        self._buf += heard
        if b"ESP-ROM" in heard or b"rst:" in heard or b"entry 0x" in heard:
            self.settle()

    def restart(self) -> bool:
        """Restart the board on purpose and wait for it to come up, which is
        the one way to hear who a board is when it will not answer `hello`:
        every node says its name as it starts. Returns whether it spoke.
        Never done to a node that may be proving a new image."""
        try:
            self.raw.dtr = False   # RTS up, DTR down: held in reset
            self.sleep(0.1)
            self.raw.dtr = True    # and let go
        except Exception:  # noqa: BLE001 - a port that cannot do it
            return False
        return self.settle()

    def _write(self, data: bytes, fast: bool = False) -> bool:
        try:
            if fast:
                self.raw.write(data)
                return True
            for at in range(0, len(data), WRITE_CHUNK):
                self.raw.write(data[at:at + WRITE_CHUNK])
                if at + WRITE_CHUNK < len(data):
                    self.sleep(WRITE_PAUSE_S)
        except Exception:  # noqa: BLE001 - unplugged, timed out: all "the port has gone"
            return False
        return True

    def _lines(self) -> Iterator[str]:
        """Whole lines that have arrived. Half a line waits for its end."""
        while b"\n" in self._buf:
            raw, self._buf = self._buf.split(b"\n", 1)
            yield raw.decode("utf-8", "replace")
        if len(self._buf) > MAX_LINE:
            self._buf = b""

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            try:
                # RTS down before DTR, so the pair never reads "restart".
                self.raw.rts = False
                self.raw.dtr = False
            except Exception:  # noqa: BLE001 - a fake, or a port already gone
                pass
            self.raw.close()
        finally:
            if self.port:
                node_bridge.ports.let_go(self.port)


def _reply(line: str) -> dict | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) and isinstance(obj.get("re"), str) else None


@contextmanager
def released(port: str, seconds: float = HOLD_S) -> Iterator[bool]:
    """Have the bridge off `port` for up to `seconds`, for something that
    opens the port itself (a flash). Yields whether the port is known to be
    free; the release ends when the block does, however it ends."""
    node_bridge.ports.hold(port, seconds)
    try:
        yield node_bridge.ports.wait_released(port)
    finally:
        node_bridge.ports.let_go(port)


def _open_serial(port: str) -> Any:
    import serial

    ser = serial.Serial()
    ser.port, ser.baudrate, ser.timeout = port, BAUD, 0.1
    ser.write_timeout = 5.0
    ser.exclusive = True
    # Both lines raised, which is how the system hands the port over: the
    # chip restarts when RTS is up while DTR is down, so lowering them here
    # (as the bridge does) restarts the board on every open. That matters:
    # a new image that has not yet proved itself is thrown away by the
    # bootloader on the next restart. Measured on the real ESP32-S3: opened
    # like this, and closed RTS first, the board carries on undisturbed.
    ser.dtr = ser.rts = True
    ser.open()
    return ser


def open_link(port: str) -> Link:
    """Open a node's port, asking a running bridge to let go of it first.
    Raises PortBusy if it cannot be had."""
    node_bridge.ports.hold(port, HOLD_S)
    node_bridge.ports.wait_released(port)
    try:
        raw = _open_serial(port)
    except Exception as exc:  # noqa: BLE001 - busy, gone, no pyserial: all "not now"
        node_bridge.ports.let_go(port)
        raise PortBusy(f"could not open {port}: {exc}") from exc
    link = Link(raw, port)
    link.wait_if_starting()
    return link
