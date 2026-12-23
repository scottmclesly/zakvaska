"""The feeding station: a feed, walked through on the live scale.

Jar on, discard to what is kept, water, mix, flour, stir, saved: each step
watches the scale and moves on by itself when the weight is right and still.
Nothing is typed. What is saved is what was weighed.

How the weights are worked out:

- **What is in the jar** is the scale's reading less the jar's empty weight
  (`Jar.empty_weight_g`). The scale itself is not tared with the jar on it:
  the software does the subtraction, so the raw reading is always what the
  scale said and can be kept (`Feeding.scale_log`).
- **A clean jar** is the other way to feed: the starter is not taken out of
  its jar until enough is left, it is spooned *into* a fresh one until
  enough is in. The clean jar goes on empty, so its weight is simply read
  off the scale there and then, and becomes the jar's empty weight from
  that feed on.
- **Which ingredient** goes in at the water and flour steps is checked, if
  its container has a tag: tapping the tag (or choosing the food on the scale
  with its own keys) says what it is. The right one puts its name on the
  scale's screen. The wrong one stops the step until the right one is tapped
  or "Use it anyway" is pressed, which is written down. No tap at all still
  works, and the feed is marked unverified.
- **A jar's tag read with the jar on the scale starts its feed**
  (`start_by_tag`): no picking. Once the jar is still, its weight is set
  against its recorded empty weight (`judge`). Starter in it: fed in this
  jar, from the discard. Empty: fed into it as a clean jar, from the
  starter spooned in. The first card says which, aloud (`opening`), and
  holds a little longer so it is heard. A jar never weighed empty, lighter
  than it weighs empty, or not one that is fed, starts nothing.
- **Which jar** is checked the same way, the whole feed long: another jar's
  tag tapped, during the feed or in the minute before it was started, stops
  everything, loudly. A tap is a moment, so the stop stays after the tag
  has gone: until the right jar's tag is tapped, or "It is this jar" is
  pressed, which is written down (`see_jar`).
- **What was added** in a pouring step is the reading less the reading the
  step began at.
- **Hands full of flour** press the scale instead of the screen: two short
  presses on it, from rest and back to rest, are the button on the card at
  the steps that only wait for one (the two mixes and the save). See
  `_knocked`.
- **"This jar or a clean one?"**, asked when a tag starts a feed with
  starter in the jar, is answered on the scale too: pressed twice, this
  jar; the jar lifted off and an empty jar put on that weighs like one the
  notebook knows (`CLEAN_BAND_G`), the clean jar. See `_ask`.
- The scale *is* zeroed once, at the start, if it is sitting empty and not
  reading zero. That is the only command this sends it. A tare anywhere
  else (its own button, pressed by mistake) changes nothing that was
  weighed: what it read the moment before is carried on (`on_tare`).

The session lives in memory, like the live readings it runs on
(`scale_live`). One scale, so one session at a time. Cancelling, or
restarting the app, throws it away and saves nothing.

All of the judgement is in this module and none of it is in the page: the
page draws `Session.view()` and sends button presses. That is what lets the
whole flow be tested with a simulated scale.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy.orm import Session as DbSession

from app.data import station as words
from app.models.feeding import SOURCE_SCALE, Feeding
from app.models.jar import Jar
from app.services import alerts as alert_service
from app.services import ingredients as ingredient_service
from app.services import jars as jar_service
from app.services import plan as plan_service
from app.services import scale_live, settings_store
from app.services.scale_live import Hub, Reading
from app.services.schedule import last_feeding

#: On target means within this of it, either side.
TOLERANCE_G = 2.0
#: How long the weight must sit still on target before a step moves on:
#: long enough for a hand to come off the scale and the scale to settle
#: under what is left. A second was too short: a hand pressing on the jar
#: (2026-12-08) held still for it, and the step went on with nothing added.
HOLD_S = 2.0
#: Still, while it holds, is within this of where the hold began. The
#: scale's own flicker stays inside it; a hand resting on the scale does not.
STEADY_G = 1.5
#: Further over than this, or than this share of the target if that is more,
#: is never taken by itself: a hand on the scale reads as a big pour. It is
#: asked about instead ("Carry on with ...").
FAR_OVER_G = 10.0
FAR_OVER_SHARE = 0.25
#: An empty scale showing zero is believed a little sooner.
ZERO_HOLD_S = 0.6
#: This much under the jar's empty weight and the jar is not on the scale.
LIFT_MARGIN_G = 5.0
#: An "empty" scale reading more than this has something on it. Less, and it
#: has drifted and is zeroed.
DRIFT_MAX_G = 30.0
#: Do not ask the scale to zero more often than this.
TARE_EVERY_S = 3.0
#: A session nobody has looked at for this long is abandoned.
IDLE_S = 60 * 60.0

#: A "clean, empty" jar this much heavier than the jar is known to weigh is
#: probably not empty: it is asked about instead of believed.
HEAVY_MARGIN_G = 40.0
#: Lighter than this is not a jar at all.
MIN_JAR_G = 20.0

#: Tapping the scale twice is the button on the card. A tap is the weight
#: going at least this far over what was resting there (on the real scale a
#: firm tap on a jar read 70 to 110 g over, a light one under 40; at five
#: readings a second a quick tap is often caught only on its way up or
#: down, so the bar is set low enough to take the one reading it leaves)...
PRESS_MIN_G = 25.0
#: ...and coming back to within this of it...
PRESS_BACK_G = 15.0
#: ...in no longer than this. Longer is something put down, or leaned on.
PRESS_MAX_S = 2.0
#: The second press has to land within this of the first one ending. It
#: counts the moment it lands, not when the hand comes off again: waiting
#: for that, and allowing three seconds between, read as slow (Scott,
#: 2026-12-13). The real pairs on 12-13 landed 0.2 to 1.5 s apart.
PRESS_GAP_S = 2.0
#: A scale swings under its rest as a hand comes off it. A dip this long in
#: the middle of pressing is that swing; one that lasts is the jar lifted.
PRESS_DIP_S = 0.6
#: Presses are written on the feeding (`scale_log["presses"]`), so the
#: detector can be set against what the real scale showed. At most this many.
PRESS_LOG_MAX = 80
#: A mix nobody is doing is called for again this often: the card chimes
#: when it comes up, and then every so long while the jar just sits there.
CALL_EVERY_S = 20.0
#: Set against one evening's readings from the real scale, taken at less
#: than half the rate they now arrive at: to be looked at again.

#: A jar tapped this long before a feed for another jar was started is
#: still the jar in the baker's hand.
JAR_TAP_S = 60.0

#: A jar's tag read with the jar on the scale starts its feed if the jar
#: comes to rest within this of the tag being read (`start_by_tag`).
TAG_START_S = 20.0
#: Within this of the jar's recorded empty weight, the jar on the scale is
#: empty: a clean-jar feed. More is starter: fed in the jar.
EMPTY_BAND_G = 8.0
#: Lighter than its empty weight by more than this is not that jar (or not
#: all of it): nothing is started.
TOO_LIGHT_G = 40.0
#: Asked "this jar or a clean one?", a jar put on in place of the old one
#: that weighs within this of an empty jar the notebook knows (this one's
#: own, its type's, any other jar's) is a clean jar, and is taken as one:
#: no button (Scott, 2026-12-13).
CLEAN_BAND_G = 40.0
#: The three above are one figure (docs/feed-flow.md, LID_G): a jar's lid
#: weighs about 26 g, and a jar weighed with it must still be that jar
#: without it (feed 94, 2026-12-15: a clean jar 26 g over was refused).
LID_G = 40.0
#: Something this heavy at rest on the scale this long with no jar's tag
#: read is answered anyway: by its weight if one jar weighs that, else said.
NO_TAG_G = 100.0
NO_TAG_S = 4.0
#: A jar is known by weight when it reads within this of what it weighed
#: after its last feed on the scale, and no other jar is within WEIGHT_APART_G.
WEIGHT_MATCH_G = 10.0
WEIGHT_APART_G = 25.0
#: With a jar's tag read, a still scale this long near zero is a scale that
#: was switched on under the jar.
ZERO_S = 2.0
#: What `waiting()` last said is believed this long.
WAITING_FRESH_S = 3.0
#: The first card of a feed started by a tag stays at least this long, so
#: what was chosen is heard through before anything moves.
OPENING_S = 6.0

#: The two ways to feed. SAME: discard from the jar until what is kept is
#: left. CLEAN: spoon what is kept into a fresh jar.
SAME, CLEAN = "same", "clean"

#: What a jar is fed when neither it nor its history says.
DEFAULT_KEEP_G, DEFAULT_FLOUR_G, DEFAULT_WATER_G = 20.0, 40.0, 40.0

#: The "up next" card stays at least this long before its step is weighed
#: (the setting `station_banner_s`, between the two limits)...
BANNER_S = 3.0
BANNER_MIN_S, BANNER_MAX_S = 2.0, 8.0
#: ...and then until the scale is still, so it never moves on while the jar
#: is in a hand.
#: The tick over a step just weighed is up for this long.
DONE_S = 1.0
#: This far towards a target counts as nearly there: the tone ticks faster.
NEAR_FRACTION = 0.9


class Phase(StrEnum):
    """Where a step stands, as seen from across the counter.

    BANNER: its "up next" card, name and amount, big. MEASURE: the step
    itself, weighing. DONE: the tick over the step just weighed, before the
    next one's card. Every step but the summary goes banner, measure; a step
    that weighed something to a target ends in DONE, so one weighing view
    never jumps straight into the next.
    """

    BANNER = "banner"
    MEASURE = "measure"
    DONE = "done"


class Step(StrEnum):
    CLEAR = "clear"
    JAR_ON = "jar_on"
    DISCARD = "discard"
    STARTER = "starter"
    WATER = "water"
    MIX = "mix"
    FLOUR = "flour"
    STIR = "stir"
    SUMMARY = "summary"
    SAVED = "saved"


#: The steps in order, for "3 of 8". The two ways differ in the third.
_TAIL = (Step.WATER, Step.MIX, Step.FLOUR, Step.STIR, Step.SUMMARY)
ORDER = (Step.CLEAR, Step.JAR_ON, Step.DISCARD, *_TAIL)
ORDER_CLEAN = (Step.CLEAR, Step.JAR_ON, Step.STARTER, *_TAIL)
#: Steps during which the jar is expected to be sitting on the scale.
_JAR_STEPS = (Step.DISCARD, Step.STARTER, Step.WATER, Step.MIX, Step.FLOUR, Step.STIR)
#: Steps that wait only for a button, where pressing the scale twice is it.
_KNOCK_STEPS = (Step.MIX, Step.STIR, Step.SUMMARY)
#: Steps that are announced by a card first: all of them but the end.
_BANNER_STEPS = tuple(step for step in Step if step not in (Step.SUMMARY, Step.SAVED))


# --- the plan ----------------------------------------------------------------


@dataclass(frozen=True)
class Expected:
    """The ingredient a step is waiting for."""

    id: int
    name: str


@dataclass(frozen=True)
class FlourPlan:
    name: str
    grams: float
    # The ingredient this flour is, if the notebook knows: what its tag is
    # checked against.
    expected: Expected | None = None


@dataclass(frozen=True)
class Plan:
    """What a feed is meant to be: starter kept, water, and each flour."""

    keep_g: float
    water_g: float
    flours: tuple[FlourPlan, ...]

    @property
    def flour_g(self) -> float:
        return sum(f.grams for f in self.flours)


def plan_for(session: DbSession, jar: Jar) -> Plan:
    """The jar's usual feed.

    Its own settings where it has them, else what it was fed last time (the
    same answer the Fed-it form pre-fills), else a small 1:2:2.
    """
    previous = last_feeding(session, jar.id)
    keep = jar.feed_keep_g
    if keep is None:
        keep = previous.starter_g if previous else DEFAULT_KEEP_G
    water = jar.feed_water_g
    if water is None:
        water = previous.water_g if previous else DEFAULT_WATER_G
    def expected(ingredient_id: int | None, name: str | None) -> Expected | None:
        # The one the jar names, else the one that is simply called that.
        found = ingredient_service.get(session, ingredient_id) or ingredient_service.by_name(
            session, name
        )
        return Expected(found.id, found.name) if found is not None else None

    flours = tuple(
        FlourPlan(row.flour_type, row.grams, expected(row.ingredient_id, row.flour_type))
        for row in jar.feed_flours
        if row.grams > 0
    )
    if not flours:
        # Named by the jar: its flour's supply, else the flour it is said to
        # take. The last feed's name comes only after those: it may have been
        # a stopgap (bread flour in a rye jar, Scott, 2026-12-13), and a feed
        # named after it would say it again, and again.
        fed = ingredient_service.get(session, jar.flour_ingredient_id)
        name = (
            (fed.name if fed is not None else None)
            or jar.flour_type
            or (previous.flour_type if previous else None)
            or "flour"
        )
        flours = (
            FlourPlan(
                name,
                previous.flour_g if previous else DEFAULT_FLOUR_G,
                expected(jar.flour_ingredient_id, name),
            ),
        )
    return Plan(keep_g=keep, water_g=water, flours=flours)


def _whole(grams: float) -> str:
    return f"{grams:.0f}" if abs(grams - round(grams)) < 0.05 else f"{grams:.1f}"


def ratio_text(starter_g: float, flour_g: float, water_g: float) -> str:
    """Starter : flour : water, in grams, as a feed is usually written."""
    return f"{_whole(starter_g)} : {_whole(flour_g)} : {_whole(water_g)}"


def ratio_parts(starter_g: float, flour_g: float, water_g: float) -> str:
    """The same ratio with the starter as 1, or an empty string without any."""
    if starter_g <= 0:
        return ""
    return f"1 : {flour_g / starter_g:.1f} : {water_g / starter_g:.1f}"


def zone(value: float, target: float, tolerance: float = TOLERANCE_G) -> str:
    """Where a weight stands against its target: under, on or over."""
    if value < target - tolerance:
        return "under"
    if value > target + tolerance:
        return "over"
    return "on"


def kind_of(name: str | None, role: str | None = None) -> str:
    """Which of `words.COLOURS` an ingredient is painted in, by its role and,
    for a flour, its name: rye is told from wheat at a glance."""
    n, r = (name or "").lower(), (role or "").lower()
    if r == "water" or (not r and "water" in n):
        return "water"
    if r in ("levain", "starter") or (not r and "starter" in n):
        return "starter"
    if r == "flour" or (not r and any(w in n for w in ("flour", "rye", "meal", "wheat", "spelt"))):
        if "rye" in n:
            return "rye"
        if any(w in n for w in ("whole", "graham", "bran", "spelt", "meal")):
            return "wholewheat"
        return "wheat"
    return r if r in words.COLOURS else "other"


_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def clean_colour(value: str | None) -> str | None:
    """"#rrggbb" in lower case, or None for anything else (the default)."""
    value = (value or "").strip()
    return value.lower() if _HEX.match(value) else None


def ink_for(colour: str) -> str:
    """Dark or white text, whichever reads on `colour`."""
    def channel(hex2: str) -> float:
        c = int(hex2, 16) / 255
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(colour[i:i + 2]) for i in (1, 3, 5))
    light = 0.2126 * r + 0.7152 * g + 0.0722 * b
    # Contrast against white and against near-black; whichever is greater.
    return "#1d1610" if (light + 0.05) / 0.06 > 1.05 / (light + 0.05) else "#ffffff"


def look_of(name: str, kind: str, own: str | None = None) -> dict[str, str]:
    """The name, colour and text colour a step is drawn in."""
    colour = clean_colour(own) or words.COLOURS.get(kind, words.COLOURS["other"])
    return {"name": name, "kind": kind, "colour": colour, "ink": ink_for(colour)}


def say_weight(text: str) -> str:
    """ "50 g" as a voice says it: "50 grams"."""
    def unit(m: re.Match) -> str:
        one, many = words.SAY_UNITS[m.group(2)]
        return f"{m.group(1)} {one if m.group(1) == '1' else many}"

    return re.sub(r"(\d+(?:[.,]\d+)?)\s*(kg|g|oz|lb)\b", unit, text)


def scale_flours(
    flours: tuple[FlourPlan, ...], *, water_actual: float, water_planned: float
) -> tuple[FlourPlan, ...]:
    """The flours grown to match water that went over, to the whole gram.

    Keeps the flour-to-water ratio the feed was planned at. Water at or under
    plan changes nothing: this never shrinks a feed.
    """
    if water_planned <= 0 or water_actual <= water_planned:
        return flours
    factor = water_actual / water_planned
    return tuple(FlourPlan(f.name, float(round(f.grams * factor)), f.expected) for f in flours)


# --- the session -------------------------------------------------------------


class StationError(ValueError):
    """The session cannot do that now."""


class Session:
    """One feed in progress. Fed readings by the hub, read by the page."""

    def __init__(
        self,
        *,
        jar_id: int,
        jar_name: str,
        empty_g: float | None,
        plan: Plan,
        hub: Hub,
        mode: str = SAME,
        identified_by: str = "hand",
        water: Expected | None = None,
        show: dict[int | None, str] | None = None,
        waters: frozenset[int] = frozenset(),
        colours: dict[int, str] | None = None,
        banner_s: float = BANNER_S,
        empties: tuple[float, ...] = (),
    ) -> None:
        self.jar_id = jar_id
        self.jar_name = jar_name
        self.mode = mode
        self.order = ORDER_CLEAN if mode == CLEAN else ORDER
        # Into a clean jar, the jar's weight is read off the scale when it
        # goes on; until then this is None and `expected_empty_g` is only
        # what a jar like it has weighed before.
        self.expected_empty_g = empty_g
        self.empty_g = None if mode == CLEAN else empty_g
        self.plan = plan
        self.flours = plan.flours  # the targets in force; may be scaled
        self.key = secrets.token_urlsafe(16)  # makes the save idempotent
        # The ingredient the water step waits for (the flours carry theirs).
        self.expected_water = water
        # Every ingredient that is water. Any of them is right at the water
        # step: which water is the baker's choice, and the one tapped is
        # the one written on the feeding (`water_id`).
        self._waters = waters
        self.water_id: int | None = water.id if water is not None else None
        # The command that puts each ingredient's name on the scale's screen,
        # by ingredient id; None is the one that takes it off. Worked out
        # when the feed starts, because nothing here reads the database.
        self._show_commands = show or {}
        # What has been tapped for the step in hand: {"id", "name", "how"},
        # how being tag, scale (chosen with the scale's keys) or override.
        self.tap: dict[str, Any] | None = None
        # A tap that was the wrong ingredient, until it is put right.
        self.wrong: dict[str, Any] | None = None
        self.display_refused = False
        self._showing = False
        # Another jar's tag on the reader: {"id", "name", "uid"}. Nothing
        # moves while it is there. `_jar_ok` holds tags said to be this jar
        # after all.
        self.other_jar: dict[str, Any] | None = None
        self._jar_ok: set[str] = set()
        #: One entry per thing weighed in, with what it was checked against.
        self.components: list[dict[str, Any]] = []
        self._hub = hub
        self._lock = threading.RLock()

        # Each ingredient's own colour, by id, where its Supplies entry has
        # one (the rest are painted by kind).
        self._colours = colours or {}
        self.banner_s = min(max(banner_s, BANNER_MIN_S), BANNER_MAX_S)

        #: A feed its tag started with starter in the jar asks first: this
        #: jar or a clean one. {"g", "contents_g"} while it asks.
        self.asking: dict[str, float] | None = None
        #: While it asks: the old jar has come off the scale.
        self._ask_off = False
        #: What the empty jars the notebook knows weigh: how a clean jar put
        #: on while it asks is known for one.
        self._empties = tuple(e for e in empties if e is not None)
        #: Told "a clean jar" with the old one on the scale: it comes off first.
        self.swapping = False
        #: Said on the first card of a feed its tag started: which way, and why.
        self.opening: dict[str, Any] | None = None
        self._opening_banner: int | None = None
        self.step = Step.CLEAR
        # The first step's card is up as the feed starts.
        self.phase = Phase.BANNER
        self._phase_at = hub.now()
        self.banners = 1  # counts cards put up; the page says each aloud
        self.dones = 0  # counts ticks; the page sounds each
        #: The step just weighed, for its tick: its look, grams and zone.
        self.finished: dict[str, Any] | None = None
        self.flour_index = 0
        self.chime = 0  # counts targets hit; the page chimes when it rises
        self.feeding_id: int | None = None
        # Presses on the scale (`_knocked`): what was resting on it, the
        # press in hand, and how many have been counted.
        self.calls = 0  # counts calls to come and mix; the page sounds each
        self._called_at = 0.0
        self.knocks = 0  # counts buttons pressed this way; the page ticks
        self.taps = 0  # counts first presses, so the page can answer each
        self.save_asked = False  # the save was pressed on the scale
        self._rest: float | None = None
        self._press_since: float | None = None
        self._press_peak = 0.0
        self._press_floor = 0.0
        self._presses = 0
        self._press_ended = 0.0
        self._low_since: float | None = None
        self._press_t0: float | None = None

        # Readings, after `_offset`: see `_take`.
        self.g: float | None = None
        self.settled = False
        self.paused = False
        self.note: str | None = None
        self._offset = 0.0
        self._epoch: int | None = None
        self._resuming = False
        self._last_settled: float | None = None
        self._held_since: float | None = None
        self._held_g = 0.0
        self._last_tare = float("-inf")
        # What the scale itself last read, before any offset: what a tare
        # zeroes it to, so what is carried after one (`on_tare`).
        self._raw_last: float | None = None
        self._base: float | None = None
        self._started_contents: float | None = None
        self._touched = hub.now()

        # What was weighed.
        self.starter_g: float | None = None
        self.water_g: float | None = None
        self.flour_g: list[float] = []
        self.water_over = False
        self.offer_open = False
        #: Raw scale readings and what was done to them, for `scale_log`.
        self.log: dict[str, Any] = {
            "mode": mode, "identified_by": identified_by,
            "empty_g": self.empty_g, "tares": 0, "readings": {},
        }

    # --- readings in -----------------------------------------------------
    def on_reading(self, reading: Reading) -> None:
        with self._lock:
            self._take(reading)

    def see_jar(self, tag: Any) -> None:
        """A jar's tag was tapped (a `jar_ident.OnReader`; None is no tap
        and changes nothing). Another jar's stops the feed and this jar's
        own frees it; the tag going away again does neither."""
        with self._lock:
            if tag is None:
                return
            if tag.jar_id == self.jar_id or tag.uid in self._jar_ok:
                self.other_jar = None
            elif self.step is not Step.SAVED:
                self.other_jar = {"id": tag.jar_id, "name": tag.jar_name, "uid": tag.uid}
                self._held_since = None

    def on_tare(self) -> None:
        """The scale was zeroed in the middle of the feed: its tare button
        pressed by a hand full of flour (Scott, 2026-12-13, at the flour),
        or on purpose. What was on it is still there, so what it read the
        moment before is carried from now on, as a scale that woke is
        (`_resuming`), and the step goes on where it was. That is what the
        scale zeroed to, a thumb on its button included: the thumb's weight
        coming off again is not taken for flour taken out. Our own tare at
        the clear step is not this: that one is meant to move the zero."""
        with self._lock:
            now = self._hub.now()
            if self.step in (Step.CLEAR, Step.SUMMARY, Step.SAVED):
                return
            if now - self._last_tare < TARE_EVERY_S:
                return  # the report of the tare we asked for
            before = self._raw_last
            entry: dict[str, Any] = {"step": self.step.value}
            if before is not None and abs(before) > TOLERANCE_G:
                self._offset += before
                entry["g"] = round(before, 1)
            self.log.setdefault("tared", []).append(entry)
            self._raw_last = 0.0
            self._held_since = None
            # A press in hand is void: the reading under it jumped.
            self._rest, self._press_since, self._presses, self._low_since = None, None, 0, None

    def begin_on_scale(self, g: float, *, ask: bool = False) -> None:
        """The jar is already standing on the scale, at `g`: the clear and
        jar-on steps are done. Into a clean jar it is the clean jar, empty;
        in the same jar what is in it is starter to discard down from.

        With `ask`, a jar with starter in it is not taken to be fed where it
        is: the feed waits at "Jar on" for the baker to say this jar or a
        clean one (`way_same`, `way_clean`). Scott, 2026-12-08: a hungry
        jar put on the scale went straight into its feed."""
        with self._lock:
            self.log["started"] = (
                "weight_on_scale" if self.log.get("identified_by") == "weight" else "tag_on_scale"
            )
            if self.mode == CLEAN:
                self.opening = {"mode": CLEAN, "jar_g": round(g, 1)}
                self._take_clean_jar(g)
            elif ask:
                contents = max(0.0, g - (self.empty_g or 0.0))
                self.asking = {"g": round(g, 1), "contents_g": round(contents, 1)}
                self.step = Step.JAR_ON
                self._enter(Phase.MEASURE, self._hub.now())
                return
            else:
                contents = max(0.0, g - (self.empty_g or 0.0))
                self.opening = {"mode": SAME, "contents_g": round(contents, 1)}
                self.log["readings"]["jar_on"] = round(g - self._offset, 1)
                self._started_contents = contents
                self._go(Step.DISCARD)
            self._opening_banner = self.banners

    def _opening_card(self) -> bool:
        """The opening is on the card that is up now."""
        return (
            self.opening is not None
            and self._opening_banner == self.banners
            and self.phase is Phase.BANNER
        )

    def _take(self, r: Reading) -> None:
        if self.step is Step.SAVED:
            return
        now = r.at
        self._raw_last = r.g
        if self.other_jar is not None:
            # The wrong jar is on the counter: nothing is weighed, nothing
            # moves on, and the scale is no button.
            self.g, self.settled = r.g + self._offset, r.settled(now)
            self._held_since = None
            self._rest = None
            return
        if self.step is Step.SUMMARY:
            # Nothing is weighed any more; the scale is only a button. The
            # save itself needs the notebook, so it is asked for here and
            # done by whoever brought the reading (`save_if_asked`).
            if self._knocked(r.g, r.settled(now), now):
                self._knock_done("save")
                self.save_asked = True
            return
        # A new connection may mean the scale was off. A scale zeroes itself
        # as it switches on, jar and all, so the first still reading after it
        # is taken to be the weight that was there before, and the difference
        # is carried from then on. But the link also drops with the scale
        # still on (a few seconds of Bluetooth silence), and then nothing was
        # zeroed: a reading nearer what it read before than nearer zero is
        # that, and is taken as it is.
        if self._epoch is not None and r.link_epoch != self._epoch:
            if self.step in _JAR_STEPS and self._last_settled is not None:
                self._resuming = True
        self._epoch = r.link_epoch

        g = r.g + self._offset
        settled = r.settled(now)
        if self._resuming:
            if not settled:
                self.g, self.settled = g, False
                return
            shift = self._last_settled - g
            before = self._last_settled - self._offset  # what the scale itself read then
            zeroed = abs(r.g) < abs(r.g - before)
            if zeroed and abs(shift) > TOLERANCE_G:
                self._offset += shift
                g += shift
                self.log.setdefault("rezeroed", []).append(round(shift, 1))
            self._resuming = False

        self.g, self.settled = g, settled
        self.note = None
        self._tick(now, settled)
        if self.phase is not Phase.MEASURE:
            # A card is up: nothing is judged until it has gone. The first
            # flour starts from the jar's weight at rest when Done was
            # pressed (see `_done`), or lower if it comes to rest lower while
            # the card is up: the spoon was still in it. Flour is only ever
            # added, so flour poured while the card is up is still counted.
            on_scale = g >= (self.empty_g or 0.0) - LIFT_MARGIN_G
            if self.step is Step.FLOUR and self.flour_index == 0 and settled and on_scale:
                if self._base is None or g < self._base:
                    self._base = g
            if settled and on_scale and self.step in _JAR_STEPS:
                self._last_settled = g
            return
        if self.asking is not None:
            self._ask(g, settled, now)  # nothing else moves until it is answered
            return
        handler = {
            Step.CLEAR: self._clear,
            Step.JAR_ON: self._jar_on,
            Step.DISCARD: self._discard,
            Step.STARTER: self._starter,
            Step.WATER: self._fill,
            Step.MIX: self._mix,
            Step.FLOUR: self._fill,
            Step.STIR: self._mix,
        }[self.step]
        handler(g, settled, now)
        # Only the jar at rest on the scale. A jar lifted off to be stirred
        # reads nothing at rest, and that nothing must never become where
        # the flour is counted from (it did: 2026-12-07 and 12-08, the whole
        # jar counted as flour, and the next feed planned from it).
        on_scale = g >= (self.empty_g or 0.0) - LIFT_MARGIN_G
        if settled and on_scale and not self.paused and self.step in _JAR_STEPS:
            self._last_settled = g

    def _held(self, ok: bool, now: float, need: float) -> bool:
        """True once `ok` has been true, without a break, for `need` seconds."""
        if not ok:
            self._held_since = None
            return False
        if self._held_since is None:
            self._held_since = now
        return now - self._held_since >= need

    def _steady(self, ok: bool, g: float, now: float) -> bool:
        """True once `ok` has held, and the weight has stayed within
        `STEADY_G` of one figure, for `HOLD_S` without a break. A weight
        that wanders starts the hold again from where it went."""
        if not ok:
            self._held_since = None
            return False
        if self._held_since is None or abs(g - self._held_g) > STEADY_G:
            self._held_since, self._held_g = now, g
        return now - self._held_since >= HOLD_S

    def _go(self, step: Step, finished: dict[str, Any] | None = None) -> None:
        """On to `step`: its card, or first the tick for what was just
        weighed (`finished`, from `_finish`)."""
        self.step = step
        self._held_since = None
        self.paused = False
        self.note = None
        # A press belongs to the card it was made at.
        self._rest, self._press_since, self._presses = None, None, 0
        now = self._hub.now()
        if finished is not None:
            self.finished = finished
            self.dones += 1
            self._enter(Phase.DONE, now)
        else:
            self._enter(Phase.BANNER if step in _BANNER_STEPS else Phase.MEASURE, now)

    def _enter(self, phase: Phase, now: float) -> None:
        self.phase = phase
        self._phase_at = now
        self._held_since = None
        if phase is Phase.BANNER:
            self.banners += 1
        elif phase is Phase.MEASURE and self.step in (Step.MIX, Step.STIR):
            # Come and mix: called as the mix itself comes up, after its card.
            self.calls += 1
            self._called_at = now

    def _tick(self, now: float, settled: bool) -> None:
        """Move a card along once its time is up: the tick to the next card,
        and a card to its step once the scale is still."""
        if self.phase is Phase.DONE and now - self._phase_at >= DONE_S:
            self._enter(Phase.BANNER if self.step in _BANNER_STEPS else Phase.MEASURE, now)
        hold = max(self.banner_s, OPENING_S) if self._opening_card() else self.banner_s
        if (
            self.phase is Phase.BANNER
            and self.other_jar is None
            and settled
            and now - self._phase_at >= hold
        ):
            self._enter(Phase.MEASURE, now)

    def _finish(self, grams: float, where: str) -> dict[str, Any]:
        """The step in hand as it ends, for its tick. Taken before the tap
        is cleared, so the name is the one that went in."""
        return {"look": self._look(), "g": round(grams, 1), "zone": where,
                "target": self._step_target()}

    def _knocked(self, g: float, settled: bool, now: float) -> bool:
        """True when the scale has just been tapped twice with a hand.

        A tap starts from a weight at rest, goes at least `PRESS_MIN_G`
        over it and comes back within `PRESS_MAX_S`. Two quick ones run
        together on the scale, which is slow to let go: the weight only
        dips between them. So a tap is over when the weight has fallen to
        half its height, and the next may start from there, as long as it
        climbs again and is not just the first one dying away. The second
        counts the moment it has climbed far enough: the pair is answered
        as the finger lands, not after it lifts.

        Anything else is not a tap and voids the count: a spoon left in the
        jar (too long), a nudge (too light), a jar lifted (the wrong way),
        something put down (it stays). The scale has to be left alone for a
        moment first, which is what makes two taps deliberate.

        Every press, taken or not, is written on the feeding (`_press_log`):
        the real scale is the only place the detector can be set against.
        """
        if self._presses and self._press_since is None and now - self._press_ended > PRESS_GAP_S:
            self._press_log(now, "late", n=self._presses)
            self._presses = 0
        rest = self._rest
        if rest is None:
            self._press_since, self._presses, self._low_since = None, 0, None
            if settled:
                self._rest = g
            return False
        if g < rest - PRESS_BACK_G:
            # Under what was resting there. A scale swings under its rest
            # as a hand comes off it, so a dip in the middle of pressing is
            # read as back at rest for a moment; a dip with no press about,
            # or one that lasts, is the jar lifted or something taken off.
            pressing = self._press_since is not None or self._presses > 0
            if not pressing:
                self._rest = None
                return False
            if self._low_since is None:
                self._low_since = now
            if now - self._low_since > PRESS_DIP_S:
                self._press_log(now, "lifted", n=self._presses)
                self._rest, self._press_since, self._presses, self._low_since = None, None, 0, None
                return False
            g = rest
        else:
            self._low_since = None
        if self._press_since is None:
            if g <= rest + PRESS_BACK_G:
                if settled:
                    self._rest = g
                return False
            # A press begins; the reading it begins on may already be enough.
            self._press_since, self._press_peak, self._press_floor = now, g, rest
        self._press_peak = max(self._press_peak, g)
        if self._presses == 1 and self._tall(rest):
            # The second press, as it lands: that is the pair. A first press
            # still has to come back off (below), so a jar put down or a hand
            # leaned on is never taken for one.
            self._press_log(now, "press", h=self._press_peak - rest,
                            s=now - self._press_since, n=2)
            self._presses = 0
            self._press_since = None
            self._rest = None  # the hand is still on it: the next card starts afresh
            return True
        if now - self._press_since > PRESS_MAX_S:
            self._press_log(now, "long", h=self._press_peak - rest, s=now - self._press_since)
            self._rest = None  # it stayed: put down, not tapped
            return False
        height = self._press_peak - rest
        if g > rest + max(PRESS_BACK_G, height / 2):
            return False  # still down
        fresh = self._press_floor == rest
        tall = self._tall(rest)
        length = now - self._press_since
        if g > rest + PRESS_BACK_G:
            # Not back at rest: whatever comes next starts from here.
            self._press_since, self._press_peak, self._press_floor = now, g, g
        else:
            self._press_since = None
        if not tall:
            self._press_log(now, "light", h=height, s=length)
            if fresh:
                self._presses = 0  # a nudge, or a spoon
            return False
        self._presses += 1
        self._press_ended = now
        self.taps += 1  # the page answers the first press at once
        self._press_log(now, "press", h=height, s=length, n=self._presses)
        return False

    def _tall(self, rest: float) -> bool:
        """The press in hand has gone far enough to be one: `PRESS_MIN_G`
        over the rest, and half that up from where it began if it began on
        the last one dying away (which is not just that one fading)."""
        fresh = self._press_floor == rest
        climbed = self._press_peak - self._press_floor
        return self._press_peak - rest >= PRESS_MIN_G and climbed >= (
            PRESS_MIN_G if fresh else PRESS_MIN_G / 2
        )

    def _press_log(self, now: float, what: str, **figures: float) -> None:
        """One line of evidence about a press, on the feeding: seconds from
        the first line, the step, what it was read as, and its figures."""
        lines = self.log.setdefault("presses", [])
        if len(lines) >= PRESS_LOG_MAX:
            return
        if self._press_t0 is None:
            self._press_t0 = now
        line: dict[str, Any] = {"t": round(now - self._press_t0, 1), "step": self.step.value, "as": what}
        line.update({k: round(v, 1) for k, v in figures.items()})
        lines.append(line)

    def _knock_done(self, action: str) -> None:
        self.knocks += 1
        self.log.setdefault("knocks", []).append(action)

    def _lifted(self, g: float) -> bool:
        self.paused = g < (self.empty_g or 0.0) - LIFT_MARGIN_G
        if self.paused:
            self._held_since = None
            self.note = "lifted"
        return self.paused

    # --- the steps ---------------------------------------------------------
    def _clear(self, g: float, settled: bool, now: float) -> None:
        rest = self._rest
        if (rest is not None and rest > DRIFT_MAX_G) or (settled and g > DRIFT_MAX_G):
            # Something is on it. Pressed twice: it is the jar (D11).
            self.note = "clear_it"
            self._held_since = None
            if self._knocked(g, settled, now) and rest is not None and rest > DRIFT_MAX_G:
                self._knock_done("skip_clear")
                self.log["skipped_clear"] = True
                self._go(Step.JAR_ON)
            return
        self._rest = None
        if not settled:
            self._held_since = None
            return
        if abs(g) <= TOLERANCE_G:
            if self._held(True, now, ZERO_HOLD_S):
                self._go(Step.JAR_ON)
            return
        self._held_since = None
        if g > DRIFT_MAX_G:
            self.note = "clear_it"
            return
        # Empty, still, and not zero: the scale has drifted, or was left
        # tared for something that has since been lifted off.
        self.note = "zeroing"
        if now - self._last_tare >= TARE_EVERY_S:
            self._last_tare = now
            self.log["tares"] += 1
            self._hub.send("tare")

    def _jar_on(self, g: float, settled: bool, now: float) -> None:
        if self.mode == CLEAN:
            return self._clean_jar_on(g, settled, now)
        present = g >= self.empty_g - LIFT_MARGIN_G
        if settled and not present and g > 2 * TOLERANCE_G:
            self.note = "too_light"
        if self._steady(settled and present, g, now):
            self.log["readings"]["jar_on"] = round(g - self._offset, 1)
            self._started_contents = max(0.0, g - self.empty_g)
            self._go(Step.DISCARD)

    def _clean_jar_on(self, g: float, settled: bool, now: float) -> None:
        """The clean jar is empty, so what the scale reads is the jar."""
        if self.swapping:
            # Asked, with the old jar on the scale, and told a clean jar:
            # the old one has to come off before anything is believed.
            if g < MIN_JAR_G:
                self.swapping = False
            else:
                self.note = "swap"
                self._held_since = None
                return
        present = g >= MIN_JAR_G
        heavy = (
            self.expected_empty_g is not None
            and g > self.expected_empty_g + HEAVY_MARGIN_G
        )
        limit = (self.expected_empty_g or 0.0) + HEAVY_MARGIN_G
        rest = self._rest
        resting_heavy = self.expected_empty_g is not None and rest is not None and rest > limit
        if resting_heavy or (settled and present and heavy):
            # The old, full jar put on by habit would be taken for a very
            # heavy empty one, and everything after would be wrong. It is
            # asked about; the scale pressed twice says it is empty (D16).
            self.note = "heavy_jar"
            self._held_since = None
            if self._knocked(g, settled, now) and resting_heavy:
                self._knock_done("accept_jar")
                self._take_clean_jar(rest)
            return
        self._rest = None
        if self._steady(settled and present, g, now):
            self._take_clean_jar(g)

    def _take_clean_jar(self, g: float) -> None:
        self.empty_g = round(g, 1)
        self.log["empty_g"] = self.empty_g
        self.log["readings"]["clean_jar"] = round(g - self._offset, 1)
        self._base = g
        self._go(Step.STARTER)

    def _starter(self, g: float, settled: bool, now: float) -> None:
        """Starter spooned in from the old jar, up to what is kept."""
        if self._lifted(g):
            return
        where = zone(g - (self._base or 0.0), self.plan.keep_g)
        if where != "under":
            self.note = where
        # On target and still moves on. Over waits: a spoonful can come back
        # out, which is not true of water; or the scale pressed twice keeps it.
        rest = self._rest
        if self._knocked(g, settled, now) and rest is not None:
            if zone(rest - (self._base or 0.0), self.plan.keep_g) == "over":
                self._knock_done("accept")
                self._accept_starter(rest, chime=False)
                return
        if self._steady(settled and where == "on", g, now):
            self._accept_starter(g, chime=True)

    def _discard(self, g: float, settled: bool, now: float) -> None:
        if self._lifted(g):
            return
        where = zone(g - self.empty_g, self.plan.keep_g)
        if where == "under":
            self.note = "short"
        # Too much taken out. Some can come back off the spatula, and the
        # step waits for that; or the scale pressed twice carries on with
        # what was resting on it, like the button under the note. The
        # presses themselves read over, so it is the rest that is judged.
        rest = self._rest
        if self._knocked(g, settled, now) and rest is not None:
            if zone(rest - self.empty_g, self.plan.keep_g) == "under":
                self._knock_done("accept")
                self._accept_starter(rest, chime=False)
                return
        if self._steady(settled and where == "on", g, now):
            self._accept_starter(g, chime=True)

    def _accept_starter(self, g: float, *, chime: bool) -> None:
        self.starter_g = max(0.0, round(g - self.empty_g, 1))
        key = "after_starter" if self.mode == CLEAN else "after_discard"
        self.log["readings"][key] = round(g - self._offset, 1)
        self._base = g
        self.chime += 1 if chime else 0
        done = self._finish(self.starter_g, zone(self.starter_g, self.plan.keep_g))
        self._go(Step.WATER, finished=done)

    # --- which ingredient ----------------------------------------------------
    def _expected(self) -> Expected | None:
        if self.step is Step.WATER:
            return self.expected_water
        if self.step is Step.FLOUR and self.flour_index < len(self.flours):
            return self.flours[self.flour_index].expected
        return None

    def _show(self, ingredient_id: int | None) -> None:
        if ingredient_id is None and not self._showing:
            return  # nothing of ours is on the scale's screen to take off
        line = self._show_commands.get(ingredient_id)
        if line is not None:
            self._hub.send(line)
            self._showing = ingredient_id is not None

    def on_ingredient(self, ingredient_id: int, name: str, how: str = "tag") -> None:
        """An ingredient's tag was tapped, or it was chosen on the scale."""
        with self._lock:
            if self.step not in (Step.WATER, Step.FLOUR):
                return
            wanted = self._expected()
            another_water = self.step is Step.WATER and ingredient_id in self._waters
            if wanted is None or wanted.id == ingredient_id or another_water:
                if self.step is Step.WATER:
                    self.water_id = ingredient_id
                self.tap = {"id": ingredient_id, "name": name, "how": how}
                self.wrong = None
                self.display_refused = False
                self._show(ingredient_id)
            else:
                self.tap = None
                self.wrong = {"id": ingredient_id, "name": name}
                self._held_since = None

    def on_ack(self, op: str, ok: bool) -> None:
        """The scale took, or did not take, the name it was sent."""
        with self._lock:
            if op == "4444" and not ok and self.tap is not None:
                self.display_refused = True
                self.log["display_refused"] = True

    def _record(self, what: str, grams: float) -> None:
        """Write down one thing weighed in, and start the next with no tap."""
        wanted = self._expected()
        self.components.append(
            {
                "what": what,
                "g": grams,
                "expected": wanted.name if wanted else None,
                "ingredient": self.tap["name"] if self.tap else None,
                # Which supply it was, when a tap said (an override is the
                # one that really went in): `supplies.usage` charges exactly
                # that one. Feeds from before this was written have neither
                # key and are shared out as a typed feed is.
                "ingredient_id": self.tap.get("id") if self.tap else None,
                "role": "water" if self.step is Step.WATER else "flour",
                "verified": self.tap["how"] if self.tap else "none",
            }
        )
        self.tap = self.wrong = None
        self.display_refused = False
        self._show(None)

    @property
    def unverified(self) -> bool:
        """True if anything went in without its ingredient being checked."""
        return any(c["verified"] == "none" for c in self.components)

    def _target(self) -> float:
        if self.step is Step.WATER:
            return self.plan.water_g
        return self.flours[self.flour_index].grams

    def _step_target(self) -> float | None:
        """Grams the step in hand weighs to, if it weighs to any."""
        if self.step in (Step.DISCARD, Step.STARTER):
            return self.plan.keep_g
        if self.step in (Step.WATER, Step.FLOUR):
            return self._target()
        return None

    def _look(self) -> dict[str, str]:
        """What the step in hand is called, big, and the colour it is
        painted: the ingredient's, so it is known before it can be read."""
        step = self.step
        if step is Step.WATER:
            said = self.tap or (
                {"id": self.expected_water.id, "name": self.expected_water.name}
                if self.expected_water else None
            )
            name = said["name"] if said else "Water"
            return look_of(name, "water", self._colours.get(said["id"]) if said else None)
        if step is Step.FLOUR:
            flour = self.flours[min(self.flour_index, len(self.flours) - 1)]
            own = self._colours.get(flour.expected.id) if flour.expected else None
            name = flour.name[:1].upper() + flour.name[1:]
            return look_of(name, kind_of(flour.name, "flour"), own)
        if step is Step.STARTER:
            return look_of("Starter", "starter")
        if step is Step.DISCARD:
            return look_of(words.STEPS["discard"][0], "starter")
        key = "jar_on_clean" if self.mode == CLEAN and step is Step.JAR_ON else step.value
        return look_of(words.STEPS[key][0], "plain")

    def _fill(self, g: float, settled: bool, now: float) -> None:
        if self._lifted(g):
            return
        if self.wrong is not None:
            # The wrong thing was tapped. Nothing is counted, and the step
            # does not move on, until that is put right.
            self.note = "wrong"
            self._held_since = None
            return
        if self._base is None:
            # After mixing, the first still reading is where the flour starts
            # from: the spoon is out, and whatever stuck to it is gone.
            if settled:
                self._base = g
            else:
                self.note = "settling"
            return
        added = g - self._base
        target = self._target()
        where = zone(added, target)
        far = self._far_over(added, target)
        rest = self._rest
        rest_far = rest is not None and self._far_over(rest - self._base, target)
        if rest_far or (far and settled):
            # Far over and staying there. Pressed twice: it went in (D26).
            self.note = "far_over"
            self._held_since = None
            if self._knocked(g, settled, now) and rest_far:
                self._knock_done("accept_over")
                self.log.setdefault("accepted_over", []).append(self.step.value)
                self._accept_fill(rest, "over")
            return
        self._rest = None
        if far:
            self.note = "far_over"
        elif where == "over":
            self.note = "over"
        elif where == "on":
            self.note = "on"
        # Still and at least on target. Under target and still is someone
        # pausing mid-pour, which is not the end of the step. Far over is
        # more likely a hand than a pour: it waits for the button.
        if not self._steady(settled and where != "under" and not far, g, now):
            return
        self._accept_fill(g, where)

    @staticmethod
    def _far_over(added: float, target: float) -> bool:
        return added - target > max(FAR_OVER_G, target * FAR_OVER_SHARE)

    def _accept_fill(self, g: float, where: str) -> None:
        """The water, or a flour, weighed in at `g`: written down, and on."""
        added = round(g - (self._base or 0.0), 1)
        self.chime += 1 if where == "on" else 0
        done = self._finish(added, where)
        if self.step is Step.WATER:
            self._record("water", added)
            self.water_g = added
            self.log["readings"]["after_water"] = round(g - self._offset, 1)
            self.water_over = where == "over"
            self.offer_open = self.water_over
            self._go(Step.MIX, finished=done)
            return
        self._record(self.flours[self.flour_index].name, added)
        self.flour_g.append(added)
        self.log["readings"][f"after_flour_{self.flour_index + 1}"] = round(g - self._offset, 1)
        self.offer_open = False
        if self.flour_index + 1 < len(self.flours):
            self.flour_index += 1
            self._base = g
            self._go(Step.FLOUR, finished=done)
        else:
            self._go(Step.STIR, finished=done)

    def _mix(self, g: float, settled: bool, now: float) -> None:
        # Stirring moves the weight about and may lift the jar: none of it
        # means anything until Done, or the scale pressed twice for it.
        self.paused = False
        # A jar that is being stirred, or is off the scale in a hand, needs
        # no telling. One sitting still is called for again.
        if not settled or g < (self.empty_g or 0.0) - LIFT_MARGIN_G:
            self._called_at = now
        elif now - self._called_at >= CALL_EVERY_S:
            self.calls += 1
            self._called_at = now
        if self._knocked(g, settled, now):
            self._knock_done("done")
            self._done()

    def _done(self) -> None:
        """Done, at either mix: on to the flour, or to what went in."""
        if self.step is Step.STIR:
            self._go(Step.SUMMARY)
            return
        # Where the flour starts from: the jar at rest, as it last was. None
        # (never at rest) leaves it to the first still reading, as before.
        self._base = self._last_settled
        self.flour_index = 0
        self._go(Step.FLOUR)

    def _ask(self, g: float, settled: bool, now: float) -> None:
        """"This jar or a clean one?", answered on the scale, hands full.

        Pressed twice, with the jar still on it: this jar. Lifted off and an
        empty jar put on in its place: that is the clean jar, weighed there
        and then. The old jar put back is still a question. A jar that weighs
        like no empty jar the notebook knows is asked about, not believed.
        """
        asked = self.asking or {}
        if not self._ask_off:
            if self._knocked(g, settled, now):
                self._knock_done("way_same")
                self._choose_way(SAME, how="scale")
                return
            if g < MIN_JAR_G:
                self._ask_off = True
            return
        if g < MIN_JAR_G:
            self.note = "ask_off"
            self._held_since = None
            self._rest = None
            return
        if settled and abs(g - asked.get("g", 0.0)) <= EMPTY_BAND_G:
            # The old jar, back where it was: still asking, and pressing
            # twice works again at once.
            self._ask_off = False
            self._held_since = None
            self._rest = g
            return
        rest = self._rest
        unknown = rest is not None and rest >= MIN_JAR_G and not self._looks_empty(rest)
        if self._knocked(g, settled, now) and unknown:
            # It weighs like no empty jar the notebook knows, and the scale
            # pressed twice says it is one (D7).
            self._knock_done("way_clean")
            self._choose_way(CLEAN, how="scale", jar_g=rest)
            return
        if unknown:
            self.note = "ask_unknown"
        if not self._steady(settled, g, now):
            return
        if self._looks_empty(g):
            self._choose_way(CLEAN, how="scale", jar_g=g)
            return
        self.note = "ask_unknown"

    def _looks_empty(self, g: float) -> bool:
        known = (*self._empties, self.expected_empty_g)
        return any(e is not None and abs(g - e) <= CLEAN_BAND_G for e in known)

    def _choose_way(self, mode: str, *, how: str = "button", jar_g: float | None = None) -> None:
        """The answer to "this jar or a clean one?" (`begin_on_scale`):
        by `how`, and for a clean jar already on the scale, at `jar_g`."""
        asked, self.asking = self.asking or {}, None
        off, self._ask_off = self._ask_off, False
        self.log["asked"] = {"contents_g": asked.get("contents_g"), "chose": mode, "by": how}
        if mode == SAME:
            self.log["readings"]["jar_on"] = round(asked.get("g", 0.0) - self._offset, 1)
            self._started_contents = asked.get("contents_g")
            self._go(Step.DISCARD)
            return
        # Into a clean jar: the jar on the scale is the old one, full. It
        # comes off, the clean one goes on and is weighed, the starter is
        # spooned in. Its empty weight so far is only what is expected.
        self.mode = CLEAN
        self.order = ORDER_CLEAN
        self.empty_g = None
        self.log["mode"] = CLEAN
        self.log["empty_g"] = None
        if jar_g is not None:
            # Already on the scale, and already known for an empty jar.
            self.opening = {"mode": "swap", "jar_g": round(jar_g, 1)}
            self._take_clean_jar(jar_g)
            self._opening_banner = self.banners
            return
        # The old jar off already: whatever goes on now is the clean one.
        self.swapping = not off
        self._go(Step.JAR_ON)

    def _can_redo_starter(self) -> bool:
        """Back to the starter is offered at the water step until any water
        has gone in: the starter weighed is still all that is in the jar."""
        if self.step is not Step.WATER or self.phase is not Phase.MEASURE:
            return False
        if self.water_g is not None or self.wrong is not None or self.paused:
            return False
        if self._base is None or self.g is None:
            return True
        return abs(self.g - self._base) <= TOLERANCE_G

    def _redo_starter(self) -> None:
        """Weigh the starter again: taken on too soon, or not what was meant."""
        self.log.setdefault("starter_redone", []).append(self.starter_g)
        self.starter_g = None
        self.tap = self.wrong = None
        self.display_refused = False
        self._show(None)
        readings = self.log["readings"]
        if self.mode == CLEAN:
            readings.pop("after_starter", None)
            self._base = self.empty_g
            self._go(Step.STARTER)
        else:
            readings.pop("after_discard", None)
            self._base = None
            self._go(Step.DISCARD)

    # --- buttons -----------------------------------------------------------
    def actions(self) -> list[str]:
        with self._lock:
            if self.other_jar is not None:
                return ["this_jar"]
            if self.asking is not None:
                return ["way_same", "way_clean"]
            if self.phase is not Phase.MEASURE:
                # A card is up: the card itself is the button ("next").
                blocked = self.wrong is not None and self.step in (Step.WATER, Step.FLOUR)
                return ["use_anyway"] if blocked else []
            if self.step is Step.CLEAR and self.note == "clear_it":
                # A jar that announced itself by its tag is already on the
                # scale. If the scale was at zero before it went on, there is
                # nothing to clear.
                return ["skip_clear"] if self.settled else []
            if self.step is Step.DISCARD and self.note == "short" and self.settled:
                return ["accept"]
            if self.step is Step.JAR_ON and self.note == "heavy_jar" and self.settled:
                return ["accept_jar"]
            if self.step is Step.STARTER and self.note == "over" and self.settled:
                return ["accept"]
            if self.step in (Step.MIX, Step.STIR):
                return ["done"]
            if self.step in (Step.WATER, Step.FLOUR) and self.wrong is not None:
                return ["use_anyway"]
            if self.step in (Step.WATER, Step.FLOUR) and self.note == "far_over" and self.settled:
                return ["accept_over"]
            if self._can_redo_starter():
                return ["redo_starter"]
            if self.step is Step.FLOUR and self.offer_open and self.flour_index == 0:
                return ["scale_flour", "keep_flour"]
            if self.step is Step.SUMMARY:
                return ["save"]
            return []

    def press(self, action: str) -> None:
        """A button on the page. Raises StationError if it is not on offer."""
        with self._lock:
            if action == "next":
                # A tap on a card: on now, without waiting it out. Twice, or
                # once the card has gone already, is nothing.
                now = self._hub.now()
                if self.phase is Phase.DONE:
                    self._enter(Phase.BANNER if self.step in _BANNER_STEPS else Phase.MEASURE, now)
                elif self.phase is Phase.BANNER and self.other_jar is None:
                    self._enter(Phase.MEASURE, now)
                return
            if action not in self.actions() or action == "save":
                raise StationError(f"Not now: {action}")
            if action == "this_jar":
                other = self.other_jar or {}
                self.log.setdefault("overrides", []).append(
                    {"step": self.step.value, "expected": self.jar_name, "used": other.get("name")}
                )
                self._jar_ok.add(other.get("uid", ""))
                self.other_jar = None
            elif action == "skip_clear":
                self.log["skipped_clear"] = True
                self._go(Step.JAR_ON)
            elif action == "accept":
                self._accept_starter(self.g or 0.0, chime=False)
            elif action == "use_anyway":
                wanted, used = self._expected(), self.wrong or {}
                self.tap = {"id": used.get("id"), "name": used.get("name"), "how": "override"}
                self.log.setdefault("overrides", []).append(
                    {
                        "step": self.step.value,
                        "expected": wanted.name if wanted else None,
                        "used": used.get("name"),
                    }
                )
                self.wrong = None
                self._show(used.get("id"))
            elif action == "accept_jar":
                self._take_clean_jar(self.g or 0.0)
            elif action == "accept_over":
                self.log.setdefault("accepted_over", []).append(self.step.value)
                self._accept_fill(self.g or 0.0, "over")
            elif action == "redo_starter":
                self._redo_starter()
            elif action in ("way_same", "way_clean"):
                self._choose_way(SAME if action == "way_same" else CLEAN)
            elif action == "done":
                self._done()
            elif action == "scale_flour":
                self.flours = scale_flours(
                    self.plan.flours,
                    water_actual=self.water_g or 0.0,
                    water_planned=self.plan.water_g,
                )
                self.log["flour_scaled"] = True
                self.offer_open = False
            elif action == "keep_flour":
                self.offer_open = False

    # --- what was weighed ----------------------------------------------------
    @property
    def flour_total_g(self) -> float:
        return round(sum(self.flour_g), 1)

    def flour_names(self) -> str:
        return " + ".join(f.name for f in self.flours)[:80]

    def scale_log(self) -> str:
        log = dict(self.log)
        log["planned"] = {
            "keep_g": self.plan.keep_g,
            "water_g": self.plan.water_g,
            "flours": [{"name": f.name, "g": f.grams} for f in self.plan.flours],
        }
        log["components"] = list(self.components)
        log["unverified"] = self.unverified
        log["actual"] = {
            "starter_g": self.starter_g,
            "water_g": self.water_g,
            "flours": [
                {"name": f.name, "g": g} for f, g in zip(self.flours, self.flour_g, strict=False)
            ],
        }
        return json.dumps(log, separators=(",", ":"))

    # --- the page ------------------------------------------------------------
    def touch(self) -> None:
        self._touched = self._hub.now()

    def idle_for(self) -> float:
        return self._hub.now() - self._touched

    def view(self, weigh: Callable[[float], str]) -> dict[str, Any]:
        """Everything the page draws, as plain values. `weigh` formats grams
        in the reader's unit."""
        # The hub is asked before the session is locked: the hub calls the
        # session with its own lock held, so never the other way round.
        reading = self._hub.live().reading
        now = self._hub.now()
        with self._lock:
            if self.phase is not Phase.MEASURE:
                # A card's time can be up between readings: a still scale
                # need not send anything new.
                self._tick(now, reading is not None and reading.settled(now))
            return self._view(weigh)

    def pour(self) -> Any:
        """How far the weighing step in hand has come, for the LED stick
        (`services/ledbar.py`), worked out exactly as the gauge is. None at a
        step with nothing to pour, or while the step is held up (the jar is
        lifted, the wrong ingredient or jar was tapped)."""
        from app.services.ledbar import Pour

        with self._lock:
            if self.paused or self.wrong is not None or self.other_jar is not None:
                return None
            step, g = self.step, self.g
            if g is None:
                return None
            if step is Step.DISCARD and self.empty_g is not None:
                contents = g - self.empty_g
                target = self.plan.keep_g
                start = self._started_contents or contents
                where = zone(contents, target)
                # Still too much in the jar is still pouring; too much out is over.
                flipped = {"over": "under", "on": "on", "under": "over"}[where]
                return Pour(contents - target, max(start - target, 0.0), flipped)
            if step in (Step.STARTER, Step.WATER, Step.FLOUR) and self._base is not None:
                target = self.plan.keep_g if step is Step.STARTER else self._target()
                added = g - self._base
                return Pour(target - added, target, zone(added, target))
            return None

    def _view(self, weigh: Callable[[float], str]) -> dict[str, Any]:
        step = self.step
        clean = self.mode == CLEAN
        name, lead = words.STEPS["jar_on_clean" if clean and step is Step.JAR_ON else step.value]
        flour = self.flours[min(self.flour_index, len(self.flours) - 1)]
        target = None
        big = big_label = sub = togo = None
        gauge = None
        g = self.g
        if step in (Step.CLEAR, Step.JAR_ON) and g is not None:
            big, big_label = weigh(g), words.BIG_LABELS[step.value]
        elif step is Step.DISCARD and g is not None:
            contents = g - self.empty_g
            target = self.plan.keep_g
            where = zone(contents, target)
            start = self._started_contents or contents
            span = max(start - target, 1.0)
            if where == "over":
                big, big_label = weigh(contents - target), words.BIG_LABELS["discard"]
                sub = f"{weigh(max(contents, 0.0))} in the jar"
            else:
                big = weigh(max(contents, 0.0))
                big_label = words.BIG_LABELS["discard_on"]
                sub = f"keeping {weigh(target)}"
            fraction = round(min(max((start - contents) / span, 0.0), 1.0), 3)
            gauge = {
                "fraction": fraction,
                # Too much taken out is "short", which is coloured as over is.
                "zone": {"over": "under", "on": "on", "under": "over"}[where],
                "near": where == "over" and fraction >= NEAR_FRACTION,
            }
        elif step in (Step.STARTER, Step.WATER, Step.FLOUR):
            target = self.plan.keep_g if step is Step.STARTER else self._target()
            if self._base is not None and g is not None:
                added = g - self._base
                where = zone(added, target)
                big = weigh(added)
                big_label = words.BIG_LABELS["fill"].format(target=weigh(target))
                left = target - added
                sub = f"{weigh(left)} to go" if where == "under" else None
                togo = words.TO_GO.format(left=weigh(left)) if where == "under" else None
                fraction = round(min(max(added / target, 0.0), 1.25), 3) if target else 0
                gauge = {
                    "fraction": fraction,
                    "zone": where,
                    "near": where == "under" and fraction >= NEAR_FRACTION,
                }
        if step is Step.FLOUR and len(self.flours) > 1:
            name = f"{name} {self.flour_index + 1} of {len(self.flours)}"
        if self.paused:
            # The jar is in someone's hand: what the scale reads means nothing.
            big, big_label, sub, gauge, togo = "\u2014", None, None, None, None

        fields = {
            "jar": self.jar_name,
            "keep": weigh(self.plan.keep_g),
            "target": weigh(target) if target is not None else "",
            "flour": flour.name,
        }
        note = None
        if self.note == "short" and g is not None and self.empty_g is not None:
            note = words.NOTES["short"].format(by=weigh(self.plan.keep_g - (g - self.empty_g)))
        elif self.note == "heavy_jar":
            note = words.NOTES["heavy_jar"].format(
                jar=self.jar_name, usual=weigh(self.expected_empty_g or 0.0)
            )
        elif self.note in ("over", "far_over") and g is not None and self._base is not None:
            note = words.NOTES[self.note].format(by=weigh(g - self._base - (target or 0.0)))
        elif self.note and self.note != "wrong":  # "wrong" is worded below, with what was tapped
            note = words.NOTES[self.note].format(**fields)
        if step is Step.FLOUR and self.offer_open and self.flour_index == 0:
            note = words.NOTES["offer"]
        # Which ingredient, at the two steps that take one.
        check = None
        if step in (Step.WATER, Step.FLOUR):
            wanted = self._expected()
            if self.wrong is not None:
                state, said = "wrong", self.wrong["name"]
                note = words.NOTES["wrong"].format(
                    got=said, jar=self.jar_name, want=wanted.name if wanted else ""
                )
                big, big_label, sub, gauge, togo = "\u2014", None, None, None, None
            elif self.tap is not None:
                state, said = ("override" if self.tap["how"] == "override" else "ok"), self.tap["name"]
            else:
                state, said = "waiting", None
            prompt = words.CHECKS[state].format(want=wanted.name if wanted else "", got=said or "")
            if state == "waiting" and wanted is None:
                prompt = words.CHECKS["waiting_any"]
            if self.display_refused and state in ("ok", "override"):
                prompt += " " + words.CHECKS["refused"]
            check = {
                "expected": wanted.name if wanted else None,
                "state": state,
                "name": said,
                "prompt": prompt,
            }

        question = None
        if self.asking is not None:
            name, lead = words.ASK_NAME, ""
            question = words.ASK.format(jar=self.jar_name, have=weigh(self.asking["contents_g"]))
            note = (
                words.NOTES[self.note].format(jar=self.jar_name)
                if self.note in ("ask_off", "ask_unknown") else question
            )
        if self.other_jar is not None:
            note = words.NOTES["wrong_jar"].format(got=self.other_jar["name"], jar=self.jar_name)
            big, big_label, sub, gauge, check, togo = "\u2014", None, None, None, None, None

        buttons = []
        for action in self.actions():
            label = words.ACTIONS[action]
            if action == "accept":
                label = label.format(have=weigh(max((g or 0.0) - (self.empty_g or 0.0), 0.0)))
            elif action == "accept_jar":
                label = label.format(have=weigh(g or 0.0))
            elif action == "accept_over":
                label = label.format(have=weigh(max((g or 0.0) - (self._base or 0.0), 0.0)))
            elif action == "way_same":
                label = label.format(jar=self.jar_name)
            elif action == "use_anyway":
                label = label.format(got=(self.wrong or {}).get("name", ""))
            elif action == "this_jar":
                label = label.format(jar=self.jar_name)
            elif action == "scale_flour":
                scaled = scale_flours(
                    self.plan.flours,
                    water_actual=self.water_g or 0.0,
                    water_planned=self.plan.water_g,
                )
                label = label.format(target=weigh(sum(f.grams for f in scaled)))
            elif action == "keep_flour":
                label = label.format(target=weigh(self.plan.flour_g))
            buttons.append({"id": action, "label": label})

        view: dict[str, Any] = {
            "step": step.value,
            "number": self.order.index(step) + 1 if step in self.order else len(self.order),
            "of": len(self.order),
            "mode": self.mode,
            "steps": [each.value for each in self.order],
            "check": check,
            "blocked": self.wrong is not None or self.other_jar is not None,
            "jar": self.jar_name,
            "jar_id": self.jar_id,
            # This jar or a clean one? Said aloud once, as it comes up.
            "question": say_weight(question) if question else None,
            "name": name,
            "lead": lead.format(**fields),
            "big": big,
            "big_label": big_label,
            "sub": sub,
            "gauge": gauge,
            "note": note,
            "paused": self.paused,
            "settled": self.settled,
            "buttons": buttons,
            "chime": self.chime,
            # The button the scale is standing in for, said under it.
            "knock": (
                words.KNOCK.get(buttons[0]["id"])
                if buttons and (step in _KNOCK_STEPS or buttons[0]["id"] in ("accept", "way_same"))
                else None
            ),
            "knocks": self.knocks,
            "taps": self.taps,
            "calls": self.calls,
            # Grams, for anything that reads this instead of a person.
            "target_g": target,
            "empty_g": self.empty_g,
            # Seen from across the counter: the card, the band, the tick.
            "phase": self.phase.value,
            "banners": self.banners,
            "dones": self.dones,
            "look": self._look(),
            "banner": self._banner(weigh, lead.format(**fields)),
            "finished": self._finished_view(weigh) if self.phase is Phase.DONE else None,
            "togo": togo,
        }
        if step in (Step.SUMMARY, Step.SAVED):
            view["summary"] = self._summary(weigh)
        return view

    def _banner(self, weigh: Callable[[float], str], lead: str) -> dict[str, Any]:
        """The "up next" card for the step in hand, and what is said aloud
        as it comes up."""
        look = self._look()
        target = self._step_target()
        part = None
        # Said as one easy sentence, not two clipped ones: "Next, water:
        # 50 grams" rather than "Water. 50 grams."
        if target is None:
            amount, say = None, f"Next, {look['name']}. {lead}"
        elif self.step is Step.DISCARD:
            amount = words.KEEP.format(keep=weigh(target))
            say = f"Next, {look['name']}, {say_weight(amount).replace('keep ', 'keeping ', 1)}."
        else:
            amount = weigh(target)
            say = f"Next, {look['name']}: {say_weight(amount)}."
        if self.step is Step.FLOUR and len(self.flours) > 1:
            part = words.NOTES["wide_flour"].format(n=self.flour_index + 1, of=len(self.flours))
        opening = self.opening_text(weigh) if self._opening_card() else None
        if opening:
            say = f"{say_weight(opening)} {say}"
        return {"name": look["name"], "amount": amount, "lead": lead, "say": say,
                "art": self.step.value, "part": part, "opening": opening}

    def opening_text(self, weigh: Callable[[float], str]) -> str | None:
        """Which way this feed was started, and why, in words."""
        if self.opening is None:
            return None
        if self.opening["mode"] == CLEAN:
            return words.OPENING["clean"].format(jar=self.jar_name)
        if self.opening["mode"] == "swap":
            return words.OPENING["swap"].format(jar=self.jar_name, have=weigh(self.opening["jar_g"]))
        return words.OPENING["same"].format(jar=self.jar_name, have=weigh(self.opening["contents_g"]))

    def _finished_view(self, weigh: Callable[[float], str]) -> dict[str, Any] | None:
        done = self.finished
        if done is None:
            return None
        where, target = done["zone"], done["target"]
        words_for = words.DONE_WORDS[where]
        if target is not None and where != "on":
            words_for = words_for.format(by=weigh(abs(done["g"] - target)))
        return {**done["look"], "amount": weigh(done["g"]), "zone": where, "words": words_for}

    def _summary(self, weigh: Callable[[float], str]) -> dict[str, Any]:
        starter, water = self.starter_g or 0.0, self.water_g or 0.0
        rows = [
            {"what": "Starter in" if self.mode == CLEAN else "Starter kept", "planned": weigh(self.plan.keep_g), "actual": weigh(starter)},
            {"what": "Water", "planned": weigh(self.plan.water_g), "actual": weigh(water)},
        ]
        for i, planned in enumerate(self.plan.flours):
            actual = self.flour_g[i] if i < len(self.flour_g) else 0.0
            rows.append(
                {"what": planned.name, "planned": weigh(planned.grams), "actual": weigh(actual)}
            )
        # What each was checked against, beside its row.
        for row, component in zip(rows[1:], self.components, strict=False):
            row["verified"] = component["verified"]
            row["ingredient"] = component["ingredient"]
            row["check"] = words.VERIFIED[component["verified"]].format(
                name=component["ingredient"] or ""
            )
        flour = self.flour_total_g
        return {
            "rows": rows,
            "unverified": self.unverified,
            "unverified_note": words.NOTES["unverified"] if self.unverified else None,
            "planned_ratio": ratio_text(self.plan.keep_g, self.plan.flour_g, self.plan.water_g),
            "actual_ratio": ratio_text(starter, flour, water),
            "actual_parts": ratio_parts(starter, flour, water),
            "total": weigh(starter + flour + water),
            "scaled": bool(self.log.get("flour_scaled")),
            "clean_jar": weigh(self.empty_g) if self.mode == CLEAN and self.empty_g else None,
        }


# --- the one session ---------------------------------------------------------

_active: Session | None = None
_guard = threading.Lock()


def current() -> Session | None:
    """The feed in progress, if there is one that somebody is still watching."""
    global _active
    with _guard:
        if _active is not None and _active.idle_for() > IDLE_S:
            _drop()
        return _active


def _drop() -> None:
    global _active
    if _active is not None:
        _active._hub.unsubscribe(_active.on_reading)
        _active._hub.off_ack(_active.on_ack)
        _active._hub.off_tare(_active.on_tare)
        _active._show(None)  # leave nothing of ours on the scale's screen
    _active = None


#: The setting: how long the "up next" card stays, in whole seconds.
BANNER_KEY = "station_banner_s"


def banner_seconds(db: DbSession) -> float:
    """The card's time from the settings, kept within its limits."""
    try:
        value = float(settings_store.get_setting(db, BANNER_KEY) or BANNER_S)
    except ValueError:
        value = BANNER_S
    return min(max(value, BANNER_MIN_S), BANNER_MAX_S)


def start(
    db: DbSession,
    jar: Jar,
    hub: Hub | None = None,
    mode: str = SAME,
    identified_by: str = "hand",
    on_scale: float | None = None,
    ask: bool = False,
) -> Session:
    """Begin a feed for `jar`, replacing any that was under way. `on_scale`
    is the jar already standing on the scale at that weight (a feed started
    by its tag): the first two steps are done."""
    global _active
    hub = hub or scale_live.hub
    if mode not in (SAME, CLEAN):
        raise StationError(f"No such way to feed: {mode}")
    empty = jar.empty_weight_g
    if empty is None and mode == SAME:
        # A clean jar is weighed as it goes on; the jar it is already in
        # has to have been weighed empty some time before.
        raise StationError(f"{jar.name} has not been weighed empty yet.")
    from app.services import supplies

    wet = supplies.water_for(db, jar.id)
    # Every ingredient's "show this on the scale" line, made now: the session
    # itself never reads the database.
    show: dict[int | None, str] = {None: ingredient_service.show_command(db, None)}
    for ingredient in ingredient_service.all_ingredients(db, include_archived=True):
        show[ingredient.id] = ingredient_service.show_command(db, ingredient)
    colours = {
        ingredient.id: ingredient.colour
        for ingredient in ingredient_service.all_ingredients(db, include_archived=True)
        if clean_colour(ingredient.colour)
    }
    session = Session(
        jar_id=jar.id, jar_name=jar.name, empty_g=empty, plan=plan_for(db, jar),
        hub=hub, mode=mode, identified_by=identified_by,
        water=Expected(wet.id, wet.name) if wet is not None else None,
        show=show,
        waters=frozenset(w.id for w in supplies.waters(db)),
        colours=colours,
        banner_s=banner_seconds(db),
        empties=_known_empties(db),
    )
    if on_scale is not None:
        session.begin_on_scale(on_scale, ask=ask)
    with _guard:
        _drop()
        _active = session
        hub.subscribe(session.on_reading)
        hub.on_ack(session.on_ack)
        hub.on_tare(session.on_tare)
    live = hub.live()
    if live.reading is not None:
        session.on_reading(live.reading)
    return session


def _known_empties(db: DbSession) -> tuple[float, ...]:
    """What every empty jar the notebook knows of weighs: each jar's own
    figure and each jar type's."""
    from app.models.jar_type import JarType

    jars = db.query(Jar.empty_g).filter(Jar.empty_g.is_not(None)).all()
    kinds = db.query(JarType.empty_g).filter(JarType.empty_g.is_not(None)).all()
    return tuple(sorted({round(float(e), 1) for (e,) in [*jars, *kinds]}))


def judge(empty_g: float, g: float) -> str | None:
    """The way to feed a jar standing on the scale at `g`, by its empty
    weight: CLEAN when it is empty, SAME when starter is in it, None when it
    reads lighter than the jar itself does."""
    contents = g - empty_g
    if contents < -TOO_LIGHT_G:
        return None
    return CLEAN if contents <= EMPTY_BAND_G else SAME


#: The reader's tap count last used to start a feed: one tap, one feed.
_tag_seq_used: int | None = None
#: How many feeds a jar on the scale has started: the open pages go to the
#: feed when it moves (GET /api/station/tap).
tag_starts = 0
#: Why the jar that is known has not started its feed: (reason, jar's name,
#: when). Never silence: docs/feed-flow.md, table C.
_waiting: tuple[str, str | None, float] | None = None
#: Since when something has been at rest on the scale, and whether this
#: putting-down has been answered already (a feed started or cancelled, or
#: "no tag" said): one answer a placement.
_on_since: float | None = None
_placed_used = False
_no_tag = False
_zero_since: float | None = None
_idle_tare_at = 0.0


def reset_idle() -> None:
    """Forget everything `start_by_tag` remembers between readings. Tests."""
    global _tag_seq_used, _waiting, _on_since, _placed_used, _no_tag, _zero_since, _idle_tare_at
    _tag_seq_used, _waiting, _on_since = None, None, None
    _placed_used, _no_tag, _zero_since, _idle_tare_at = False, False, None, 0.0


def waiting(hub: Hub | None = None) -> dict[str, Any] | None:
    """What to tell the baker while a jar is known and nothing has started:
    `{"reason", "jar", "text"}`, or None. Reads memory only."""
    from app.services import jar_ident

    hub = hub or scale_live.hub
    if current() is not None:
        return None
    now = hub.now()
    held = _waiting
    if held is not None and now - held[2] <= WAITING_FRESH_S:
        reason, name = held[0], held[1]
    else:
        # No reading has come to ask with: the scale is off or asleep.
        armed = jar_ident.reader.armed(TAG_START_S)
        if armed is None or armed[1].jar_id is None or armed[0] == _tag_seq_used:
            return None
        if hub.live().reading is not None:
            return None
        reason, name = "asleep", armed[1].jar_name
    if reason == "no_tag":
        # C15: nothing was read because nothing can be: say that, not "no tag".
        from app.services import node_lines

        if node_lines.registry.reader_down():
            reason = "reader_down"
    return {"reason": reason, "jar": name,
            "text": words.WAITING[reason].format(jar=name or "The jar")}


def _wait(reason: str, name: str | None, now: float) -> None:
    global _waiting
    _waiting = (reason, name, now)


def _jar_by_weight(db: DbSession, g: float) -> Jar | None:
    """The one jar that weighed `g` after its last feed on the scale, if
    there is exactly one and no other is near."""
    near: list[tuple[float, Jar]] = []
    for jar in jar_service.list_jars(db):
        if jar.archived or not jar.state.wants_feeding or jar.empty_weight_g is None:
            continue
        last = (
            db.query(Feeding).filter(Feeding.jar_id == jar.id)
            .order_by(Feeding.fed_at.desc()).first()
        )
        if last is None or last.source != SOURCE_SCALE:
            continue
        stood = jar.empty_weight_g + (last.starter_g or 0) + (last.flour_g or 0) + (last.water_g or 0)
        if abs(g - stood) <= WEIGHT_APART_G:
            near.append((abs(g - stood), jar))
    if len(near) == 1 and near[0][0] <= WEIGHT_MATCH_G:
        return near[0][1]
    return None


def start_by_tag(db: DbSession, hub: Hub | None = None) -> Session | None:
    """Start the feed of the jar standing on the scale, if nothing is being
    fed: the jar whose tag is read (`armed`), else the one jar that weighs
    this. Called with each live reading and each tag. Whenever a jar is
    known and its feed does not start, `waiting()` says why: docs/feed-flow.md,
    table C, one row a branch."""
    global _tag_seq_used, tag_starts, _waiting, _on_since, _placed_used, _no_tag
    global _zero_since, _idle_tare_at
    from app.services import jar_ident

    hub = hub or scale_live.hub
    now = hub.now()
    if current() is not None:
        _waiting, _placed_used, _no_tag = None, True, False
        return None
    reading = hub.live().reading
    settled = reading is not None and reading.settled(now)
    if reading is not None and reading.g < MIN_JAR_G:
        _on_since, _placed_used, _no_tag = None, False, False
    elif settled and _on_since is None:
        _on_since = now

    armed = jar_ident.reader.armed(TAG_START_S)
    if armed is None or armed[1].jar_id is None or armed[0] == _tag_seq_used:
        _zero_since = None
        return _start_by_weight(db, hub, reading, settled, now)
    seq, tag = armed
    name = tag.jar_name
    if reading is None:
        return _wait("asleep", name, now)  # C7
    if reading.g < MIN_JAR_G:
        if settled and reading.g <= -MIN_JAR_G:
            # C10: the scale was switched on under the jar and the jar has
            # been lifted. Zeroed now, it reads true when the jar goes back.
            _zero_since = None
            if now - _idle_tare_at >= TARE_EVERY_S:
                _idle_tare_at = now
                hub.send("tare")
            return _wait("put_on", name, now)
        if not settled:
            _zero_since = None
            return _wait("put_on", name, now)
        if _zero_since is None:
            _zero_since = now
        return _wait("zero" if now - _zero_since >= ZERO_S else "put_on", name, now)  # C6
    _zero_since = None
    if not settled:
        return _wait("steady", name, now)  # C2
    jar = jar_service.get_jar(db, tag.jar_id)
    if jar is None or jar.archived or not jar.state.wants_feeding:
        return _wait("not_fed", name, now)  # C8
    if jar.empty_weight_g is None:
        return _wait("no_empty", name, now)  # C8
    mode = judge(jar.empty_weight_g, reading.g)
    if mode is None:
        return _wait("too_light", name, now)  # C5
    # Starter in it: this jar or a clean one is the baker's to say. Empty
    # can only be a clean jar, and needs no asking.
    _tag_seq_used, _waiting, _placed_used = seq, None, True
    session = start(
        db, jar, hub=hub, mode=mode, identified_by="tag", on_scale=reading.g, ask=mode == SAME
    )
    tag_starts += 1
    return session


def _start_by_weight(db: DbSession, hub: Hub, reading, settled: bool, now: float) -> Session | None:
    """C14: something heavy is at rest on the scale and no jar's tag reads.
    If exactly one jar weighs that, its feed starts, asked as ever and marked
    `identified_by: weight`; if not, the baker is told no tag was read."""
    global tag_starts, _waiting, _placed_used, _no_tag
    if reading is None or reading.g < MIN_JAR_G:
        _waiting = None
        return None
    if _no_tag:
        return _wait("no_tag", None, now)
    _waiting = None
    if (
        _placed_used or not settled or reading.g < NO_TAG_G
        or _on_since is None or now - _on_since < NO_TAG_S
    ):
        return None
    _placed_used = True
    jar = _jar_by_weight(db, reading.g)
    if jar is None:
        _no_tag = True
        return _wait("no_tag", None, now)
    session = start(
        db, jar, hub=hub, mode=SAME, identified_by="weight", on_scale=reading.g, ask=True
    )
    tag_starts += 1
    return session


def cancel() -> None:
    """Stop the feed in progress. Nothing is saved."""
    with _guard:
        _drop()


def save_if_asked(db: DbSession, *, now: datetime) -> Feeding | None:
    """Save the feed if the scale was pressed for it. Called with each live
    reading, by the one who has the notebook open; nearly always does nothing."""
    session = current()
    if session is None or not session.save_asked:
        return None
    session.save_asked = False
    try:
        return save(db, session, now=now)
    except StationError:
        return None


def save(db: DbSession, session: Session, *, now: datetime) -> Feeding:
    """Write the feed down, once. A second call returns the same feeding."""
    with session._lock:
        if session.feeding_id is not None:
            return db.get(Feeding, session.feeding_id)
        if session.step is not Step.SUMMARY:
            raise StationError("There is nothing to save yet.")
        if session.other_jar is not None:
            raise StationError("Another jar is on the counter.")
        jar = jar_service.get_jar(db, session.jar_id)
        if jar is None:
            raise StationError("That jar is gone.")
        # As the Fed-it form does by default: a feed off its planned time
        # does not drag the jar's usual times after it.
        late = plan_service.feed_against_plan(db, jar, fed_at=now, now=now)
        if late is not None and late.is_off_plan:
            plan_service.keep_usual_times(db, jar, late=late)
        feeding = jar_service.log_feeding(
            db,
            jar,
            fed_at=now,
            starter_g=session.starter_g or 0.0,
            flour_g=session.flour_total_g,
            water_g=session.water_g or 0.0,
            flour_type=session.flour_names() or None,
            source=SOURCE_SCALE,
            scale_log=session.scale_log(),
            idempotency_key=session.key,
            water_ingredient_id=session.water_id,
        )
        if session.mode == CLEAN and session.empty_g is not None:
            # The starter lives in this jar now, and this is what it weighs.
            jar.empty_g = session.empty_g
            if jar.jar_type is not None and jar.jar_type.empty_g is None:
                jar.jar_type.empty_g = session.empty_g
        alert_service.reconcile(db, now)
        db.commit()
        session.feeding_id = feeding.id
        session._go(Step.SAVED)
        return feeding
