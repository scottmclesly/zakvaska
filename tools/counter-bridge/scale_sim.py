"""A kitchen scale that is not there.

`SimScale` behaves as the Cosori does from the counter node's side: it shows
whole grams, calls a reading stable about a second after it stops moving
(but not reliably at an empty zero), zeroes on a tare command, switches off
after five idle minutes and zeroes itself, load and all, when it comes back
on. Things are put on it and poured into it over time, not instantly.

Nothing here needs a clock, a network or a board: time moves when `advance`
is called. The tests drive it against the app's live hub
(`tests/test_station.py`), and `fake_bridge.py` runs it in real time against
a running Zakvaska so the feeding station can be tried with no scale.
"""
from __future__ import annotations

import math


class SimScale:
    def __init__(self, *, settle_s: float = 0.9, auto_off_s: float = 300.0,
                 zero_quirk: bool = True, wobble_g: float = 0.0) -> None:
        self.t = 0.0
        self.load = 0.0            # grams really on the platform
        self.zero = 0.0            # what the scale calls zero
        self.on = True
        self.settle_s = settle_s
        self.auto_off_s = auto_off_s
        self.zero_quirk = zero_quirk
        self.wobble_g = wobble_g   # a hand on the jar: +/- this while moving
        self._shown = 0.0
        self._changed_at = 0.0
        self._ramp: tuple[float, float, float, float] | None = None  # t0, t1, from, to

    # --- what happens to it ----------------------------------------------
    def put(self, grams: float, over: float = 0.4) -> None:
        """Set the load to `grams`, arriving over `over` seconds."""
        self._ramp = (self.t, self.t + max(over, 1e-6), self.load, float(grams))

    def add(self, grams: float, over: float = 0.4) -> None:
        """Pour or place `grams` more (or take some away) over `over` seconds."""
        target = (self._ramp[3] if self._ramp else self.load) + grams
        self.put(target, over)

    def lift(self) -> None:
        self.put(0.0, 0.2)

    def tare(self) -> None:
        if self.on:
            self.zero = self.load

    def sleep(self) -> None:
        self.on = False

    def wake(self) -> None:
        """Switch on. A real scale takes whatever is on it as zero."""
        if not self.on:
            self.on = True
            self.zero = self.load
            self._shown = 0.0
            self._changed_at = self.t

    @property
    def moving(self) -> bool:
        return self._ramp is not None

    # --- time --------------------------------------------------------------
    def advance(self, dt: float) -> None:
        self.t += dt
        if self._ramp is not None:
            t0, t1, a, b = self._ramp
            if self.t >= t1:
                self.load, self._ramp = b, None
            else:
                self.load = a + (b - a) * (self.t - t0) / (t1 - t0)
        if not self.on:
            return
        shown = float(round(self.load - self.zero + self._wobble()))
        if shown != self._shown:
            self._shown, self._changed_at = shown, self.t
        elif self.auto_off_s and self.t - self._changed_at >= self.auto_off_s:
            self.on = False

    def _wobble(self) -> float:
        if not self.wobble_g or self._ramp is None:
            return 0.0
        return self.wobble_g * math.sin(self.t * 23.0)

    def read(self) -> tuple[float, bool] | None:
        """(grams, stable) as the node would send it, or None when it is off."""
        if not self.on:
            return None
        stable = self.t - self._changed_at >= self.settle_s
        if self.zero_quirk and self._shown == 0 and abs(self.load - self.zero) < 0.5:
            stable = False  # the real one often leaves the flag down at an empty zero
        return self._shown, stable
