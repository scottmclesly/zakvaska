"""The LED stick on the counter: how far a pour has come, in ten lights.

The node draws; this decides. During a guided feed's weighing step the stick
follows the station's own gauge, so the two never disagree:

- **LEDs 1 to 5** cover the pour up to 10 g short of the target, evenly;
- **LEDs 6 to 10** cover the last 10 g, 2 g each, where the care is;
- the light where the value ends is faded by how far into it the value is
  (the node does the fading, from tenths of an LED).

On target, by the station's own tolerance (`station.zone`), the whole stick
is green; over it, the whole stick is red. While a feed is held up (the jar
lifted off the scale to pour from, a wrong tap) the stick keeps the last bar
it showed instead of going dark, and so it does between steps until the next
pour begins. The node slides from one value to the next (firmware
`ledbar::Animator`), so readings arriving a few times a second look like
one movement. A discard counts down to what is
kept in the same way, and taking out too much is red, as the page colours it.

Away from a feed: a slow pulse while any jar is due for a feed, else dark.
The pulse breathes in each due jar's lid colour (`Jar.cap_color`), one
breath each in turn, most overdue first (`due_colours`); a jar with no lid
colour is amber. A lid colour is made as bright as it can be first
(`led_colour`): the presets are muted for a screen, and a near-black lid is
shown white, since an LED cannot show black. The bar can be switched off in Settings (`led_bar`); then it is dark
always.

What reaches the node is one host line (`led off`, `led pulse [rrggbb ...]`,
`led bar <0..100> <a|g|r>`), the same through the Wi-Fi answer and the
bridge's. It is sent when it changes and again every few seconds, because the
node lets a line that is not renewed go dark (firmware `LED_STALE_MS`), and
only once a node has said it has a stick (`{"type":"leds","state":"ready"}`).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session as DbSession

from app.models.base import utcnow
from app.models.enums import JarState
from app.services import settings_store

#: The setting: "0" switches the bar off.
SETTING = "led_bar"
LEDS = 10
#: The last stretch, shown finely: five LEDs of 2 g each.
FINE_G = 10.0
#: A line is sent again this often even if it has not changed.
REFRESH_S = 5.0
#: How often "is a jar due?" is asked of the notebook.
DUE_EVERY_S = 30.0

OFF, PULSE = "led off", "led pulse"
AMBER, GREEN, RED = "a", "g", "r"
#: The pulse for a jar with no lid colour.
AMBER_HEX = "ff6e00"
#: How many colours one pulse line carries (firmware `PULSE_COLOURS`).
PULSE_COLOURS = 4


def enabled(session: DbSession) -> bool:
    return (settings_store.get_setting(session, SETTING) or "1") != "0"


def tenths(togo_g: float, span_g: float) -> int:
    """How much of the stick is lit, in tenths of an LED (0..100), with
    `togo_g` still to go out of a pour of `span_g`.

    Non-linear on purpose: half the stick for all but the last 10 g, and
    half for those 10 g."""
    togo = max(togo_g, 0.0)
    if togo < FINE_G:
        lit = 5.0 + (FINE_G - togo) / (FINE_G / 5.0)
    else:
        coarse = span_g - FINE_G
        # A pour of 10 g or less has no coarse part: its first five are lit.
        lit = 5.0 if coarse <= 0 else 5.0 * (span_g - togo) / coarse
    return int(round(min(max(lit, 0.0), float(LEDS)) * 10))


@dataclass(frozen=True)
class Pour:
    """A weighing step, as the stick needs it."""

    togo_g: float
    span_g: float
    zone: str  # "under", "on" or "over", as station.zone says it


def bar_line(pour: Pour) -> str:
    if pour.zone == "over":
        return f"led bar 100 {RED}"
    if pour.zone == "on":
        return f"led bar 100 {GREEN}"
    return f"led bar {tenths(pour.togo_g, pour.span_g)} {AMBER}"


def led_colour(cap: str | None) -> str:
    """A lid colour ("#rrggbb") as the pulse shows it: lowercase hex,
    brightened until its strongest channel is full. None, or one that cannot
    be read, is amber; a near-black lid is white."""
    try:
        value = (cap or "").strip().lstrip("#")
        r, g, b = (int(value[i:i + 2], 16) for i in (0, 2, 4)) if len(value) == 6 else (None,) * 3
    except ValueError:
        r = g = b = None
    if r is None:
        return AMBER_HEX
    top = max(r, g, b)
    if top < 48:
        return "ffffff"
    return "".join(f"{round(c * 255 / top):02x}" for c in (r, g, b))


def pulse_line(colours: list[str]) -> str:
    return " ".join([PULSE, *colours[:PULSE_COLOURS]])


def line_for(pour: Pour | None, *, feeding: bool, due: list[str], on: bool = True) -> str:
    """The one line for the stick now. `due`: the due jars' pulse colours."""
    if not on:
        return OFF
    if pour is not None:
        return bar_line(pour)
    if feeding:
        return OFF  # a step with nothing to pour: the page has the words
    return pulse_line(due) if due else OFF


def due_colours(session: DbSession, now: datetime) -> list[str]:
    """The pulse colour of each jar on the counter whose feed is due
    (active, not resting, overdue), most overdue first, each colour once."""
    from app.services import jars as jar_service

    colours: list[str] = []
    for card in jar_service.dashboard(session, now):
        if card.status.is_overdue and card.jar.state is JarState.ACTIVE:
            colour = led_colour(card.jar.cap_color)
            if colour not in colours:
                colours.append(colour)
    return colours


class Feed:
    """What has been sent, so a line goes when it changes or is due again."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._sent: str | None = None
            self._sent_at = 0.0
            self._due: list[str] | None = None
            self._due_at = 0.0
            self._stick = False
            self._held: str | None = None

    def stick(self, ready: bool) -> None:
        """A node said whether it has a working LED stick. Nothing is sent
        for one until one has said so."""
        with self._lock:
            self._stick = ready
            if not ready:
                self._sent = None

    def _jars_due(self, session: DbSession) -> list[str]:
        now = self._clock()
        with self._lock:
            if self._due is not None and now - self._due_at < DUE_EVERY_S:
                return self._due
        due = due_colours(session, utcnow())
        with self._lock:
            self._due, self._due_at = due, now
        return due

    def current(self, session: DbSession) -> str:
        from app.services import station

        if not enabled(session):
            return OFF
        feed = station.current()
        pour = feed.pour() if feed is not None else None
        feeding = feed is not None and feed.feeding_id is None
        with self._lock:
            if not feeding:
                self._held = None
            elif pour is not None:
                self._held = bar_line(pour)
            elif self._held is not None:
                return self._held  # held up, or between steps: keep what was shown
        return line_for(pour, feeding=feeding, due=[] if feeding else self._jars_due(session))

    def take(self, session: DbSession) -> list[str]:
        """The line to send with this answer, if one is due: [] or [line]."""
        with self._lock:
            if not self._stick:
                return []
        line = self.current(session)
        now = self._clock()
        with self._lock:
            if line == self._sent and now - self._sent_at < REFRESH_S:
                return []
            self._sent, self._sent_at = line, now
        return [line]


feed = Feed()
