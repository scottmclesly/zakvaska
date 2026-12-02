"""Who has the node's serial port: the bridge, or the app.

A bridge (`tools/counter-bridge/bridge.py`) reads a node's USB port all day.
Pairing, a `hello`, an update over the cable and a flash need the same port,
and two programs reading one tty each get half the bytes. So the port is
taken in turns:

- the bridge says every two seconds, to `POST /api/nodes/bridge`, which port
  it is on and whether it has it open;
- the app, when it wants the port, writes a release down here (`hold`), and
  the answer to the bridge's next heartbeat tells it to let go for that many
  seconds;
- the bridge closes the port, goes on saying so, and opens it again when the
  answer stops asking, or when the time it was given runs out. That second
  half is what brings it back if the app dies in the middle.

All of it is in memory: a restart forgets it, and a bridge that hears nothing
simply has its port back. Heartbeats arrive on worker threads, so everything
is behind a lock.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

#: How often a bridge says where it is.
HEARTBEAT_S = 2.0
#: A bridge not heard from for this long is not running, or is one from
#: before heartbeats: there is nobody to wait for.
RECENT_S = 5.0
#: How long to wait for a bridge that is there to say it has let go.
WAIT_S = 6.0
#: The longest release that can be asked for. A whole flash takes about a
#: minute; nothing needs the port for longer than this without asking again.
MAX_HOLD_S = 600.0


def port_key(port: str | None) -> str:
    """One name for a port however it was spelled: macOS lists each twice,
    as `/dev/cu.x` and `/dev/tty.x`."""
    name = (port or "").strip()
    for prefix in ("/dev/cu.", "/dev/tty."):
        if name.startswith(prefix):
            return name[len(prefix):]
    return name


@dataclass(frozen=True)
class Heard:
    """A bridge's last word about one port."""

    port: str
    node: str | None
    open: bool
    at: float


class Ports:
    """The heartbeats heard and the releases asked for."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.clock, self.sleep = clock, sleep
        self._lock = threading.Lock()
        self._heard: dict[str, Heard] = {}
        self._until: dict[str, float] = {}

    def heard(self, port: str | None, node: str | None, is_open: bool) -> dict:
        """A heartbeat. The answer is what the bridge is to do about it:
        `{"release": seconds}` to let go of the port for that long, or
        nothing."""
        if not port:
            return {}
        key, now = port_key(port), self.clock()
        with self._lock:
            self._heard[key] = Heard(port, node, is_open, now)
            left = self._until.get(key, 0.0) - now
            if left <= 0:
                self._until.pop(key, None)
                return {}
        return {"release": round(left, 1)}

    def hold(self, port: str, seconds: float) -> None:
        """Ask the bridge off this port for `seconds` from now. Asking again
        moves the end; it never adds up."""
        seconds = max(0.0, min(float(seconds), MAX_HOLD_S))
        with self._lock:
            self._until[port_key(port)] = self.clock() + seconds

    def let_go(self, port: str) -> None:
        """The app is done with the port: the bridge's next heartbeat is
        answered with nothing and it opens the port again."""
        with self._lock:
            self._until.pop(port_key(port), None)

    def held(self, port: str) -> bool:
        with self._lock:
            return self._until.get(port_key(port), 0.0) > self.clock()

    def bridge(self, port: str) -> Heard | None:
        """The bridge on this port, if one has been heard from lately."""
        with self._lock:
            last = self._heard.get(port_key(port))
        if last is None or self.clock() - last.at > RECENT_S:
            return None
        return last

    def wait_released(self, port: str, timeout: float = WAIT_S) -> bool:
        """Wait until the port is free to open. True when no bridge is on it
        or the bridge has said it let go; False when a bridge is there and
        still had it open when the time ran out (opening will most likely be
        refused, since both sides open the port exclusively)."""
        end = self.clock() + timeout
        while True:
            last = self.bridge(port)
            if last is None or not last.open:
                return True
            if self.clock() >= end:
                return False
            self.sleep(0.1)

    def clear(self) -> None:
        with self._lock:
            self._heard.clear()
            self._until.clear()


#: One process, one set of ports.
ports = Ports()
