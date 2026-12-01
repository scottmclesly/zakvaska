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
