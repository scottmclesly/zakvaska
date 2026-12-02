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
- The scale *is* zeroed once, at the start, if it is sitting empty and not
  reading zero. That is the only command this sends it.

The session lives in memory, like the live readings it runs on
(`scale_live`). One scale, so one session at a time. Cancelling, or
restarting the app, throws it away and saves nothing.

All of the judgement is in this module and none of it is in the page: the
page draws `Session.view()` and sends button presses. That is what lets the
whole flow be tested with a simulated scale.
"""

from __future__ import annotations

import json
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
from app.services import scale_live
from app.services.scale_live import Hub, Reading
from app.services.schedule import last_feeding

#: On target means within this of it, either side.
TOLERANCE_G = 2.0
#: How long the weight must sit still on target before a step moves on.
HOLD_S = 1.0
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
HEAVY_MARGIN_G = 25.0
#: Lighter than this is not a jar at all.
MIN_JAR_G = 20.0

#: Tapping the scale twice is the button on the card. A tap is the weight
#: going at least this far over what was resting there (on the real scale a
#: firm tap on a jar read 70 to 110 g over, a light one under 40)...
PRESS_MIN_G = 40.0
#: ...and coming back to within this of it...
PRESS_BACK_G = 15.0
#: ...in no longer than this. Longer is something put down, or leaned on.
PRESS_MAX_S = 1.5
#: The second press has to end within this of the first.
PRESS_GAP_S = 2.5
#: A mix nobody is doing is called for again this often: the card chimes
#: when it comes up, and then every so long while the jar just sits there.
CALL_EVERY_S = 20.0
#: Set against one evening's readings from the real scale, taken at less
#: than half the rate they now arrive at: to be looked at again.

#: A jar tapped this long before a feed for another jar was started is
#: still the jar in the baker's hand.
JAR_TAP_S = 60.0

#: The two ways to feed. SAME: discard from the jar until what is kept is
#: left. CLEAN: spoon what is kept into a fresh jar.
SAME, CLEAN = "same", "clean"

#: What a jar is fed when neither it nor its history says.
DEFAULT_KEEP_G, DEFAULT_FLOUR_G, DEFAULT_WATER_G = 20.0, 40.0, 40.0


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
        name = (previous.flour_type if previous else None) or jar.flour_type or "flour"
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

        self.step = Step.CLEAR
        self.flour_index = 0
        self.chime = 0  # counts targets hit; the page chimes when it rises
        self.feeding_id: int | None = None
        # Presses on the scale (`_knocked`): what was resting on it, the
        # press in hand, and how many have been counted.
        self.calls = 0  # counts calls to come and mix; the page sounds each
        self._called_at = 0.0
        self.knocks = 0  # counts buttons pressed this way; the page ticks
        self.save_asked = False  # the save was pressed on the scale
        self._rest: float | None = None
        self._press_since: float | None = None
        self._press_peak = 0.0
        self._press_floor = 0.0
        self._presses = 0
        self._press_ended = 0.0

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
        self._last_tare = float("-inf")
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

    def _take(self, r: Reading) -> None:
        if self.step is Step.SAVED:
            return
        now = r.at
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
        # A new connection means the scale was off. A scale zeroes itself as
        # it switches on, jar and all, so the first still reading after it is
        # taken to be the weight that was there before, and the difference
        # is carried from then on.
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
            if abs(shift) > TOLERANCE_G:
                self._offset += shift
                g += shift
                self.log.setdefault("rezeroed", []).append(round(shift, 1))
            self._resuming = False

        self.g, self.settled = g, settled
        self.note = None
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
        if settled and not self.paused and self.step in _JAR_STEPS:
            self._last_settled = g

    def _held(self, ok: bool, now: float, need: float) -> bool:
        """True once `ok` has been true, without a break, for `need` seconds."""
        if not ok:
            self._held_since = None
            return False
        if self._held_since is None:
            self._held_since = now
        return now - self._held_since >= need

    def _go(self, step: Step) -> None:
        self.step = step
        self._held_since = None
        self.paused = False
        self.note = None
        if step in (Step.MIX, Step.STIR):
            self.calls += 1
            self._called_at = self._hub.now()
        # A press belongs to the card it was made at.
        self._rest, self._press_since, self._presses = None, None, 0

    def _knocked(self, g: float, settled: bool, now: float) -> bool:
        """True when the scale has just been tapped twice with a hand.

        A tap starts from a weight at rest, goes at least `PRESS_MIN_G`
        over it and comes back within `PRESS_MAX_S`. Two quick ones run
        together on the scale, which is slow to let go: the weight only
        dips between them. So a tap is over when the weight has fallen to
        half its height, and the next may start from there, as long as it
        climbs again and is not just the first one dying away.

        Anything else is not a tap and voids the count: a spoon left in the
        jar (too long), a nudge (too light), a jar lifted (the wrong way),
        something put down (it stays). The scale has to be left alone for a
        moment first, which is what makes two taps deliberate.
        """
        if self._presses and self._press_since is None and now - self._press_ended > PRESS_GAP_S:
            self._presses = 0
        rest = self._rest
        if rest is None:
            self._press_since, self._presses = None, 0
            if settled:
                self._rest = g
            return False
        if g < rest - PRESS_BACK_G:
            self._rest = None  # lifted, or something taken off
            return False
        if self._press_since is None:
            if g > rest + PRESS_BACK_G:
                self._press_since, self._press_peak, self._press_floor = now, g, rest
            elif settled:
                self._rest = g
            return False
        self._press_peak = max(self._press_peak, g)
        if now - self._press_since > PRESS_MAX_S:
            self._rest = None  # it stayed: put down, not tapped
            return False
        height = self._press_peak - rest
        if g > rest + max(PRESS_BACK_G, height / 2):
            return False  # still down
        fresh = self._press_floor == rest
        climbed = self._press_peak - self._press_floor
        tall = height >= PRESS_MIN_G and climbed >= (PRESS_MIN_G if fresh else PRESS_MIN_G / 2)
        if g > rest + PRESS_BACK_G:
            # Not back at rest: whatever comes next starts from here.
            self._press_since, self._press_peak, self._press_floor = now, g, g
        else:
            self._press_since = None
        if not tall:
            if fresh:
                self._presses = 0  # a nudge, or a spoon
            return False
        self._presses += 1
        self._press_ended = now
        if self._presses < 2:
            return False
        self._presses = 0
        return True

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
        if self._held(settled and present, now, HOLD_S):
            self.log["readings"]["jar_on"] = round(g - self._offset, 1)
            self._started_contents = max(0.0, g - self.empty_g)
            self._go(Step.DISCARD)

    def _clean_jar_on(self, g: float, settled: bool, now: float) -> None:
        """The clean jar is empty, so what the scale reads is the jar."""
        present = g >= MIN_JAR_G
        heavy = (
            self.expected_empty_g is not None
            and g > self.expected_empty_g + HEAVY_MARGIN_G
        )
        if settled and present and heavy:
            # The old, full jar put on by habit would be taken for a very
            # heavy empty one, and everything after would be wrong.
            self.note = "heavy_jar"
            self._held_since = None
            return
        if self._held(settled and present, now, HOLD_S):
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
        # out, which is not true of water.
        if self._held(settled and where == "on", now, HOLD_S):
            self._accept_starter(g, chime=True)

    def _discard(self, g: float, settled: bool, now: float) -> None:
        if self._lifted(g):
            return
        where = zone(g - self.empty_g, self.plan.keep_g)
        if where == "under":
            self.note = "short"
        if self._held(settled and where == "on", now, HOLD_S):
            self._accept_starter(g, chime=True)

    def _accept_starter(self, g: float, *, chime: bool) -> None:
        self.starter_g = max(0.0, round(g - self.empty_g, 1))
        key = "after_starter" if self.mode == CLEAN else "after_discard"
        self.log["readings"][key] = round(g - self._offset, 1)
        self._base = g
        self.chime += 1 if chime else 0
        self._go(Step.WATER)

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
        if where == "over":
            self.note = "over"
        elif where == "on":
            self.note = "on"
        # Still and at least on target. Under target and still is someone
        # pausing mid-pour, which is not the end of the step.
        if not self._held(settled and where != "under", now, HOLD_S):
            return
        added = round(added, 1)
        self.chime += 1 if where == "on" else 0
        if self.step is Step.WATER:
            self._record("water", added)
            self.water_g = added
            self.log["readings"]["after_water"] = round(g - self._offset, 1)
            self.water_over = where == "over"
            self.offer_open = self.water_over
            self._go(Step.MIX)
            return
        self._record(self.flours[self.flour_index].name, added)
        self.flour_g.append(added)
        self.log["readings"][f"after_flour_{self.flour_index + 1}"] = round(g - self._offset, 1)
        self.offer_open = False
        if self.flour_index + 1 < len(self.flours):
            self.flour_index += 1
            self._base = g
            self._go(Step.FLOUR)
        else:
            self._go(Step.STIR)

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
        self._base = None
        self.flour_index = 0
        self._go(Step.FLOUR)

    # --- buttons -----------------------------------------------------------
    def actions(self) -> list[str]:
        with self._lock:
            if self.other_jar is not None:
                return ["this_jar"]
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
            if self.step is Step.FLOUR and self.offer_open and self.flour_index == 0:
                return ["scale_flour", "keep_flour"]
            if self.step is Step.SUMMARY:
                return ["save"]
            return []

    def press(self, action: str) -> None:
        """A button on the page. Raises StationError if it is not on offer."""
        with self._lock:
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
        with self._lock:
            return self._view(weigh)

    def _view(self, weigh: Callable[[float], str]) -> dict[str, Any]:
        step = self.step
        clean = self.mode == CLEAN
        name, lead = words.STEPS["jar_on_clean" if clean and step is Step.JAR_ON else step.value]
        flour = self.flours[min(self.flour_index, len(self.flours) - 1)]
        target = None
        big = big_label = sub = None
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
            gauge = {
                "fraction": round(min(max((start - contents) / span, 0.0), 1.0), 3),
                # Too much taken out is "short", which is coloured as over is.
                "zone": {"over": "under", "on": "on", "under": "over"}[where],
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
                gauge = {
                    "fraction": round(min(max(added / target, 0.0), 1.25), 3) if target else 0,
                    "zone": where,
                }
        if step is Step.FLOUR and len(self.flours) > 1:
            name = f"{name} {self.flour_index + 1} of {len(self.flours)}"
        if self.paused:
            # The jar is in someone's hand: what the scale reads means nothing.
            big, big_label, sub, gauge = "\u2014", None, None, None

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
        elif self.note == "over" and g is not None and self._base is not None:
            note = words.NOTES["over"].format(by=weigh(g - self._base - (target or 0.0)))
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
                big, big_label, sub, gauge = "\u2014", None, None, None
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

        if self.other_jar is not None:
            note = words.NOTES["wrong_jar"].format(got=self.other_jar["name"], jar=self.jar_name)
            big, big_label, sub, gauge, check = "\u2014", None, None, None, None

        buttons = []
        for action in self.actions():
            label = words.ACTIONS[action]
            if action == "accept":
                label = label.format(have=weigh(max((g or 0.0) - (self.empty_g or 0.0), 0.0)))
            elif action == "accept_jar":
                label = label.format(have=weigh(g or 0.0))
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
            "knock": words.KNOCK.get(self.actions()[0]) if step in _KNOCK_STEPS else None,
            "knocks": self.knocks,
            "calls": self.calls,
            # Grams, for anything that reads this instead of a person.
            "target_g": target,
            "empty_g": self.empty_g,
        }
        if step in (Step.SUMMARY, Step.SAVED):
            view["summary"] = self._summary(weigh)
        return view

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
        _active._show(None)  # leave nothing of ours on the scale's screen
    _active = None


def start(
    db: DbSession,
    jar: Jar,
    hub: Hub | None = None,
    mode: str = SAME,
    identified_by: str = "hand",
) -> Session:
    """Begin a feed for `jar`, replacing any that was under way."""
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
    session = Session(
        jar_id=jar.id, jar_name=jar.name, empty_g=empty, plan=plan_for(db, jar),
        hub=hub, mode=mode, identified_by=identified_by,
        water=Expected(wet.id, wet.name) if wet is not None else None,
        show=show,
        waters=frozenset(w.id for w in supplies.waters(db)),
    )
    with _guard:
        _drop()
        _active = session
        hub.subscribe(session.on_reading)
        hub.on_ack(session.on_ack)
    live = hub.live()
    if live.reading is not None:
        session.on_reading(live.reading)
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
