"""The scale, live: what it reads this instant, and whether it is there at all.

The settled readings in `scale_event` are a record. This is the other half:
the stream a person pouring water watches. The counter node sends the weight
about five times a second, the bridge posts each one to
`POST /api/sensors/scale/live`, and it lands here, in memory. Nothing in this
module touches the database, and nothing here survives a restart: a reading
two seconds old is already worthless.

The hub also carries the two things that go the other way and sideways:

- commands for the scale (`tare`), handed back to the bridge in the answer
  to its next post, because the bridge is the one holding the serial port;
- the node's own account of the link (`scanning`, `connecting`, `ready`,
  `scale_off`), which is how a page tells "the scale is asleep, tap it" from
  "it is waking up".

One process, one scale, one hub: `hub` below. Posts arrive on worker threads
and the page's stream reads from the event loop, so everything is behind a
lock.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

#: A reading older than this is not shown as the weight. Two seconds is
#: twenty missed frames; the scale has gone, or the bridge has.
STALE_S = 2.0
#: Readings closer together than this are dropped. The node sends five a
#: second; this only stops a misbehaving sender flooding the page.
MIN_INTERVAL_S = 0.05
#: The weight has to hold this long to count as settled when the scale's own
#: flag does not say so. Its flag is unreliable at an empty zero.
SETTLE_S = 1.0
#: Readings kept, in memory, to be looked back over (`Hub.trace`): half an
#: hour at the node's rate. A diagnostic; gone with the process.
TRACE_LEN = 10000
#: How long "connecting" is believed after the node said so.
CONNECTING_S = 12.0
#: No word from the bridge at all for this long: it is not running.
BRIDGE_GONE_S = 30.0

LIVE = "live"              # readings are arriving
CONNECTING = "connecting"  # the node has found the scale and is shaking hands
ASLEEP = "asleep"          # the node is there; the scale is not advertising
OFFLINE = "offline"        # nothing has been heard from the counter node


@dataclass(frozen=True)
class Reading:
    g: float
    stable: bool       # the scale's own flag
    at: float          # hub clock, seconds
    held_since: float  # when the weight last changed
    link_epoch: int    # which connection to the scale this came over

    def settled(self, now: float | None = None) -> bool:
        """The scale says stable, or the number simply has not moved."""
        when = self.at if now is None else now
        return self.stable or when - self.held_since >= SETTLE_S


@dataclass(frozen=True)
class Live:
    """The hub at one moment, as a page needs it."""

    link: str
    reading: Reading | None  # None unless `link` is LIVE

    @property
    def g(self) -> float | None:
        return self.reading.g if self.reading else None


class Hub:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._listeners: list[Callable[[Reading], None]] = []
        self.reset()

    def reset(self) -> None:
        """Forget everything. For tests, and nothing else."""
        with self._lock:
            self._reading: Reading | None = None
            self._trace: deque[tuple[float, float, bool]] = deque(maxlen=TRACE_LEN)
            self._node_state: str | None = None
            self._node_state_at = 0.0
            self._bridge_seen: float | None = None
            self._link_epoch = 0
            self._commands: list[str] = []
            self._listeners = []
            self._ack_listeners: list[Callable[[str, bool], None]] = []
            self._tare_listeners: list[Callable[[], None]] = []

    # --- in ------------------------------------------------------------
    def publish(self, g: float, stable: bool, ago: float = 0.0) -> Reading | None:
        """One live reading from the scale. Returns it, or None if dropped.

        `ago` is how long before now it was taken. A node on Wi-Fi posts
        several readings at once, a fraction of a second apart by its own
        clock; taken as all arriving this instant, every one but the first
        was dropped as a flood, and a tap on the scale between two posts
        was never seen.
        """
        with self._lock:
            now = self._clock()
            self._bridge_seen = now
            last = self._reading
            now -= min(max(ago, 0.0), STALE_S)
            if last is not None and now < last.at:
                now = last.at  # never backwards; too close is dropped below
            if last is not None and now - last.at < MIN_INTERVAL_S:
                return None
            if last is None or now - last.at > STALE_S:
                # The first reading after a silence. If the node never said
                # so itself, this is still a new stretch of readings.
                if self._node_state != "ready":
                    self._link_epoch += 1
                    self._node_state, self._node_state_at = "ready", now
            fresh = last is not None and now - last.at <= STALE_S
            held = last.held_since if fresh and last.g == g else now
            reading = Reading(g, bool(stable), now, held, self._link_epoch)
            self._reading = reading
            self._trace.append((now, g, bool(stable)))
            listeners = list(self._listeners)
        for listener in listeners:
            listener(reading)
        return reading

    def node_state(self, state: str) -> None:
        """What the counter node says about its link to the scale."""
        with self._lock:
            now = self._clock()
            self._bridge_seen = now
            if state == "ready" and self._node_state != "ready":
                self._link_epoch += 1  # a new connection: the scale woke
            self._node_state, self._node_state_at = state, now

    def ack(self, op: str, ok: bool) -> None:
        """The node says whether the scale took a command it was passed
        (`op` is the opcode in hex, "4444")."""
        with self._lock:
            self._bridge_seen = self._clock()
            listeners = list(self._ack_listeners)
        for listener in listeners:
            listener(op, ok)

    def tared(self) -> None:
        """The scale says it was zeroed: by its own button or by our
        command. The node reports both alike (`{"type": "tare"}`)."""
        with self._lock:
            self._bridge_seen = self._clock()
            listeners = list(self._tare_listeners)
        for listener in listeners:
            listener()

    def on_tare(self, listener: Callable[[], None]) -> None:
        with self._lock:
            if listener not in self._tare_listeners:
                self._tare_listeners.append(listener)

    def off_tare(self, listener: Callable[[], None]) -> None:
        with self._lock:
            if listener in self._tare_listeners:
                self._tare_listeners.remove(listener)

    def seen(self) -> None:
        """Whoever carries the scale's readings is there, with nothing to
        say: a node's heartbeat over Wi-Fi."""
        with self._lock:
            self._bridge_seen = self._clock()

    def on_ack(self, listener: Callable[[str, bool], None]) -> None:
        with self._lock:
            if listener not in self._ack_listeners:
                self._ack_listeners.append(listener)

    def off_ack(self, listener: Callable[[str, bool], None]) -> None:
        with self._lock:
            if listener in self._ack_listeners:
                self._ack_listeners.remove(listener)

    def subscribe(self, listener: Callable[[Reading], None]) -> None:
        with self._lock:
            self._listeners.append(listener)

    def unsubscribe(self, listener: Callable[[Reading], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    # --- out -----------------------------------------------------------
    def now(self) -> float:
        return self._clock()

    def trace(self, seconds: float) -> list[list[float | bool]]:
        """The readings of the last `seconds`, oldest first, each as
        [seconds ago, grams, the scale's stable flag]."""
        with self._lock:
            now = self._clock()
            return [[round(now - at, 2), g, stable] for at, g, stable in self._trace if now - at <= seconds]

    def live(self) -> Live:
        with self._lock:
            now = self._clock()
            reading = self._reading
            if reading is not None and now - reading.at <= STALE_S:
                return Live(LIVE, reading)
            if self._bridge_seen is None or now - self._bridge_seen > BRIDGE_GONE_S:
                return Live(OFFLINE, None)
            if now - self._node_state_at <= CONNECTING_S and (
                self._node_state == "connecting"
                # "ready" with no reading since is the last moment of waking.
                # With one, the readings have stopped: the scale went off.
                or (
                    self._node_state == "ready"
                    and (reading is None or reading.at < self._node_state_at)
                )
            ):
                return Live(CONNECTING, None)
            return Live(ASLEEP, None)

    # --- commands for the scale -----------------------------------------
    def send(self, command: str) -> None:
        """Queue a command; the bridge collects it with its next post."""
        with self._lock:
            if command not in self._commands:
                self._commands.append(command)

    def take_commands(self) -> list[str]:
        with self._lock:
            # Only while readings are flowing: a tare queued for a sleeping
            # scale would land, stale, whenever it next woke.
            reading = self._reading
            if reading is None or self._clock() - reading.at > STALE_S:
                self._commands = []
                return []
            commands, self._commands = self._commands, []
            return commands


hub = Hub()
