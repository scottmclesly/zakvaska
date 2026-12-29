"""The proofing box, live: the last readings, held in memory.

The box node reports every half minute. That is too often to keep (see
`services/box.py`, which writes one in ten down) and exactly often enough to
run a heater from, or to watch a probe settle in an ice bath. So the newest
readings live here, uncorrected, for the few things that need them now.

Like `scale_live`: one process, nothing here survives a restart, and a
reading that is old is not a reading. Posts arrive on worker threads.
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

#: How many readings of each sensor are remembered: ten minutes at 30 s.
KEEP = 20
#: A reading older than this is not offered as the present temperature.
STALE = timedelta(seconds=120)


@dataclass(frozen=True)
class Sample:
    at: datetime
    value: float


class BoxLive:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._air: deque[Sample] = deque(maxlen=KEEP)
            self._rh: deque[Sample] = deque(maxlen=KEEP)
            self._probes: dict[str, deque[Sample]] = {}
            self._device: str | None = None

    def record(
        self,
        at: datetime,
        *,
        air_c: float | None,
        rh_pct: float | None,
        probes: dict[str, float],
        device: str | None = None,
    ) -> None:
        with self._lock:
            self._device = device or self._device
            if air_c is not None:
                self._air.append(Sample(at, air_c))
            if rh_pct is not None:
                self._rh.append(Sample(at, rh_pct))
            for rom, celsius in probes.items():
                self._probes.setdefault(rom, deque(maxlen=KEEP)).append(Sample(at, celsius))

    def air(self, now: datetime, max_age: timedelta = STALE) -> Sample | None:
        """The air temperature in the box now, in Celsius, or None if the
        node has gone quiet. This is what the heater is run from."""
        with self._lock:
            last = self._air[-1] if self._air else None
        return last if last is not None and now - last.at <= max_age else None

    def humidity(self, now: datetime, max_age: timedelta = STALE) -> Sample | None:
        with self._lock:
            last = self._rh[-1] if self._rh else None
        return last if last is not None and now - last.at <= max_age else None

    def probe(self, rom: str, now: datetime, max_age: timedelta = STALE) -> Sample | None:
        """One probe's newest reading, uncorrected."""
        with self._lock:
            samples = self._probes.get(rom)
            last = samples[-1] if samples else None
        return last if last is not None and now - last.at <= max_age else None

    def recent(self, rom: str, now: datetime, within: timedelta) -> list[Sample]:
        """A probe's readings from the last `within`, oldest first."""
        with self._lock:
            samples = list(self._probes.get(rom, ()))
        return [s for s in samples if now - s.at <= within]

    def roms(self) -> list[str]:
        with self._lock:
            return sorted(self._probes)


live = BoxLive()


# --- aiming -------------------------------------------------------------------------

#: How long one press of "Start" aims for. The node's own limit is 900 s.
AIM_FOR = timedelta(minutes=10)
#: The line is said again this often while aiming: a node that restarted, or
#: an answer that was lost, picks it up at its next post.
AIM_RESEND = timedelta(seconds=30)
#: A photograph in the view older than this is not "live".
VIEW_STALE = timedelta(seconds=30)


class Aim:
    """Whether the box's camera is being aimed: for a few minutes the node is
    asked to photograph every few seconds (`aim <seconds>`, the one line the
    box node takes), and what it sends is shown and not kept. In memory: an
    app that restarts has stopped aiming, and the node runs out by itself."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._until: datetime | None = None
            self._said: datetime | None = None
            self._stop = False
            self._since: datetime | None = None
            #: What the node last said of its camera: True, False, or None
            #: when it has said nothing since the app started.
            self.camera: bool | None = None

    def start(self, now: datetime) -> None:
        with self._lock:
            self._until, self._said, self._stop = now + AIM_FOR, None, False
            self._since = self._since or now

    def camera_said(self, ok: bool) -> None:
        with self._lock:
            self.camera = ok

    def waited(self, now: datetime) -> int:
        """Seconds since aiming was started."""
        with self._lock:
            return int((now - self._since).total_seconds()) if self._since and self._until else 0

    def stop(self) -> None:
        with self._lock:
            if self._until is not None:
                self._stop = True
            self._until = self._said = self._since = None

    def on(self, now: datetime) -> bool:
        with self._lock:
            return self._until is not None and now < self._until

    def left(self, now: datetime) -> int:
        """Seconds of aiming left."""
        with self._lock:
            return max(0, int((self._until - now).total_seconds())) if self._until else 0

    def lines(self, now: datetime) -> list[str]:
        """What to tell the box node in the answer to its post, if anything."""
        with self._lock:
            if self._stop:
                self._stop = False
                return ["aim 0"]
            if self._until is None or now >= self._until:
                self._until = self._since = None
                return []
            if self._said is not None and now - self._said < AIM_RESEND:
                return []
            self._said = now
            return [f"aim {max(1, int((self._until - now).total_seconds()))}"]


class View:
    """The newest photograph, kept or not, for the aiming page."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._data: bytes | None = None
            self._at: datetime | None = None
            self._seq = 0

    def put(self, data: bytes, at: datetime) -> None:
        with self._lock:
            self._data, self._at = data, at
            self._seq += 1

    def get(self) -> tuple[bytes | None, datetime | None, int]:
        with self._lock:
            return self._data, self._at, self._seq


aim = Aim()
view = View()
