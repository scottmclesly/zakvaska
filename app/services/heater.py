"""The proofing box's heater: a thermostat that switches a Shelly plug.

A small heater sits in the box, plugged into a Shelly smart plug
(`services/shelly.py`). Once a minute the scheduler calls `tick`, which reads
the box's air temperature from `box_live`, decides ON or OFF, and tells the
plug. It is a thing that makes heat and is left alone for days, so it is
fenced in harder than anything else here:

- **Off until switched on.** A notebook that has not been given the plug's
  address and had the switch turned on never sends a single request.
- **The plug turns itself off.** Every ON is sent with the plug's own
  flip-back timer (`toggle_after`, `WATCHDOG_S`), and is sent again on every
  tick that still wants heat. If Zakvaska dies, hangs, or loses the network,
  no renewal arrives and the plug switches off by itself within two and a
  half minutes. Nothing here has to be running for that to happen.
- **Fail safe.** No fresh air reading, air at the ceiling, a target that
  makes no sense: OFF, at once, minimum-on time or not.
- **Never in the way.** Every failure is caught and kept as `last_error`.
  The scheduler tick, the alerts and the pages do not know or care whether
  the plug answered. After a failure nothing is assumed about the plug: the
  next tick asks it.
- **Gentle on the relay.** A band of one Fahrenheit degree either side of
  the target, and at least three minutes on and three minutes off.

What it remembers (is the plug on, when it changed, the last error) is held
in memory, like `box_live`: one process, and a restart forgets it. That is
safe for the same reason as everything else: a plug left on by a process
that has gone turns itself off.
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.enums import JarState
from app.models.jar import Jar
from app.services import box_live, settings_store, shelly
from app.services.box_live import Sample
from app.services.schedule import last_feeding

log = logging.getLogger("zakvaska.heater")

#: Half the width of the band the air is held in: one Fahrenheit degree.
BAND_C = 5 / 9
#: The relay and the heater both last longer for not being flicked.
MIN_ON = timedelta(minutes=3)
MIN_OFF = timedelta(minutes=3)
#: At or above this the heater is off whatever else is true.
CEILING_C = 35.0
#: A target outside this is a mistake, not a setting.
MIN_TARGET_C = 15.0
MAX_TARGET_C = 32.0
#: An air reading older than this is not a reading (the same as box_live).
STALE = box_live.STALE
#: The plug's flip-back timer, in seconds. Ticks are 60 s apart, so an ON is
#: renewed twice over before it runs out, and a dead Zakvaska means a cold
#: heater within two and a half minutes.
WATCHDOG_S = 150
#: How long after our last ON a plug could still be on because of us.
_HELD_FOR = timedelta(seconds=WATCHDOG_S + 30)
#: As much of an error as is worth keeping.
ERROR_MAX = 200

#: Reasons that turn the heater off at once, minimum-on time or not.
SAFETY_REASONS = frozenset({"no_target", "bad_target", "no_reading", "too_hot"})

#: Every reason, as the panel says it.
REASON_WORDS = {
    "disabled": "Switched off.",
    "no_address": "No plug address yet, so nothing is switched.",
    "no_target": "No jar is active, so there is nothing to keep warm.",
    "bad_target": "The target is outside what a proofing box is for, so the heater stays off.",
    "no_reading": "The box has not reported its temperature for two minutes, so the heater is off.",
    "too_hot": "The box is at its ceiling, so the heater is off.",
    "below_band": "Below the target, so the heater is on.",
    "above_band": "Above the target, so the heater is off.",
    "holding": "Within a degree of the target, so it is left as it is.",
    "min_on": "Warm enough, but it stays on until it has run three minutes.",
    "min_off": "Cool enough to heat, but it rests three minutes between runs.",
    "no_plug": "The plug did not answer, so nothing was switched. It turns itself off.",
}


# --- The thermostat -------------------------------------------------------


@dataclass(frozen=True)
class Decision:
    on: bool
    #: A short machine word: see REASON_WORDS.
    reason: str

    @property
    def safety(self) -> bool:
        return self.reason in SAFETY_REASONS


@dataclass(frozen=True)
class Thermostat:
    """ON or OFF, from what is known. No I/O and no clock of its own."""

    band_c: float = BAND_C
    min_on: timedelta = MIN_ON
    min_off: timedelta = MIN_OFF
    ceiling_c: float = CEILING_C
    min_target_c: float = MIN_TARGET_C
    max_target_c: float = MAX_TARGET_C
    stale: timedelta = STALE

    def decide(
        self,
        *,
        target_c: float | None,
        air: Sample | None,
        on: bool,
        changed_at: datetime | None,
        now: datetime,
    ) -> Decision:
        """What the heater should be now.

        `on` is whether it is on at the moment and `changed_at` when it last
        changed (None when nobody knows, which holds nothing back). The
        safety cases come first and ignore the minimum times.
        """
        if target_c is None:
            return Decision(False, "no_target")
        if not (
            math.isfinite(target_c)
            and self.min_target_c <= target_c <= self.max_target_c
        ):
            return Decision(False, "bad_target")
        if (
            air is None
            or not math.isfinite(air.value)
            or now - air.at > self.stale
        ):
            return Decision(False, "no_reading")
        if air.value >= self.ceiling_c:
            return Decision(False, "too_hot")

        if air.value < target_c - self.band_c:
            want, reason = True, "below_band"
        elif air.value > target_c + self.band_c:
            want, reason = False, "above_band"
        else:
            return Decision(on, "holding")

        if want != on and changed_at is not None:
            ran = now - changed_at
            if on and ran < self.min_on:
                return Decision(True, "min_on")
            if not on and ran < self.min_off:
                return Decision(False, "min_off")
        return Decision(want, reason)


THERMOSTAT = Thermostat()


# --- Settings -------------------------------------------------------------


@dataclass(frozen=True)
class HeaterConfig:
    enabled: bool
    #: The plug's address, or "" when there is none that can be used.
    ip: str
    #: A target typed on the page, in Celsius. None follows the schedule.
    override_c: float | None

    @property
    def ready(self) -> bool:
        return self.enabled and bool(self.ip)


def config(session: Session) -> HeaterConfig:
    """The three settings, each falling back to the safe value: off, no
    address, follow the schedule. A hand-edited row must not start a heater."""

    def read(key: str) -> str:
        return (settings_store.get_setting(session, key) or "").strip()

    try:
        ip = shelly.clean_address(read("heater_shelly_ip"))
    except shelly.ShellyError:
        ip = ""
    try:
        override = float(read("heater_target_c"))
        if not math.isfinite(override):
            override = None
    except ValueError:
        override = None
    return HeaterConfig(
        enabled=read("heater_enabled") == "1", ip=ip, override_c=override
    )


# --- The target -----------------------------------------------------------


@dataclass(frozen=True)
class Target:
    c: float | None
    #: "override", "schedule" or "none".
    source: str
    #: The jar the schedule's figure came from.
    jar_name: str | None = None


def _target(session: Session, now: datetime) -> Target:
    override = config(session).override_c
    if override is not None:
        return Target(override, "override")

    fallback = settings_store.default_ferment_temp_c(session)
    jars = session.scalars(
        select(Jar)
        .where(Jar.archived.is_(False), Jar.state == JarState.ACTIVE)
        .order_by(Jar.name, Jar.id)
    ).all()
    best: Target | None = None
    for jar in jars:
        fed = last_feeding(session, jar.id)
        assumed = (
            fed.ambient_temp_c
            if fed is not None and fed.ambient_temp_c is not None
            else fallback
        )
        if best is None or assumed > best.c:
            best = Target(float(assumed), "schedule", jar.name)
    return best or Target(None, "none")


def target_c(session: Session, now: datetime) -> float | None:
    """The air temperature the box should be held at, in Celsius.

    **The target is the temperature the jars' plans already assume.** A
    jar's predicted peak, and so its planned feeds and the ratio the app
    suggests, are worked out for one temperature: the room temperature logged
    with its newest feeding, or `default_ferment_temp_c` when that feeding
    did not say (`plan.cycle_for_feeding`, which is `JarPlan.last_cycle.temp_c`
    and what `planned_marks` and `feed_preview` fall back on). The heater's
    job is to make that assumption true, so the plan on the ribbon is the
    plan the jar actually follows.

    Only jars that are active and not archived count: a jar in the fridge is
    not in the box. When they differ, the **warmest** wins. A heater can only
    add heat, so the jar that needs warmth is the one it can serve; the other
    will run a little ahead of its plan, which is the direction a baker
    notices and the app's learning corrects. With no active jar there is
    nothing to keep warm and the answer is None, which the thermostat reads
    as OFF.

    An explicit target (`heater_target_c`) wins over all of that. Whatever
    comes back is still checked against the sane range by the thermostat: a
    feeding logged in a 12 °C kitchen gives a target the heater will refuse,
    not one it will chase.
    """
    return _target(session, now).c


# --- What is remembered ---------------------------------------------------


@dataclass
class HeaterState:
    #: Whether the plug is on, as last heard from the plug. None: never asked.
    plug_on: bool | None = None
    #: False after a failure: `plug_on` is then only what it was before.
    known: bool = False
    #: When the plug last changed, as far as this process saw.
    changed_at: datetime | None = None
    power_w: float | None = None
    decision: Decision | None = None
    decided_at: datetime | None = None
    #: "on" or "off": the last command the plug accepted, and when.
    last_command: str | None = None
    last_command_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    #: The address of a plug we turned on and have not turned off, and when
    #: it was last told ON. This is "on under our control".
    held_ip: str | None = None
    held_at: datetime | None = None
    #: What was wrong with the last thing typed into the form.
    form_error: str | None = None


_state = HeaterState()
_lock = threading.RLock()


def state() -> HeaterState:
    """A copy of what is remembered."""
    with _lock:
        return replace(_state)


def reset() -> None:
    """Forget everything. For tests, and nothing else."""
    global _state
    with _lock:
        _state = HeaterState()


def set_form_error(message: str | None) -> None:
    with _lock:
        _state.form_error = message[:ERROR_MAX] if message else None


def _failed(exc: Exception, now: datetime) -> None:
    text = str(exc) if isinstance(exc, shelly.ShellyError) else type(exc).__name__
    text = text[:ERROR_MAX]
    # Said once, not once a minute for as long as a plug is unplugged.
    if text != _state.last_error:
        log.warning("heater: %s", text)
    _state.last_error = text
    _state.last_error_at = now
    _state.known = False


def _command(ip: str, on: bool, now: datetime) -> bool:
    """Send one ON or OFF. True if the plug took it."""
    if on:
        # Before it is sent, not after: an ON whose answer was lost may
        # still have landed, and that plug is ours to turn off.
        _state.held_ip, _state.held_at = ip, now
    try:
        shelly.switch(ip, on, WATCHDOG_S if on else None)
    except shelly.ShellyError as exc:
        _failed(exc, now)
        return False
    if _state.plug_on is not on:
        _state.changed_at = now
        log.info("heater switched %s", "on" if on else "off")
    _state.plug_on = on
    _state.known = True
    _state.last_command = "on" if on else "off"
    _state.last_command_at = now
    if not on:
        _state.held_ip = _state.held_at = None
    return True


def _stand_down(now: datetime) -> None:
    """Turn off a plug we turned on, if there is one.

    Tried again on each tick while it fails, but only for as long as the
    plug could still be on because of us: past the watchdog it has turned
    itself off, and there is nothing left to say to it.
    """
    if _state.held_ip is None:
        return
    if _state.held_at is None or now - _state.held_at > _HELD_FOR:
        _state.held_ip = _state.held_at = None
        _state.known = False
        return
    _command(_state.held_ip, False, now)


# --- The tick -------------------------------------------------------------


def tick(session: Session, now: datetime) -> HeaterState:
    """One pass: read, decide, tell the plug. Never raises."""
    with _lock:
        try:
            _tick(session, now)
        except Exception as exc:  # noqa: BLE001 - the scheduler must not die of a heater
            try:
                _failed(exc, now)
            except Exception:  # noqa: BLE001
                pass
        return replace(_state)


def _tick(session: Session, now: datetime) -> None:
    cfg = config(session)
    if not cfg.ready:
        _stand_down(now)
        if _state.held_ip is None:
            _state.last_error = _state.last_error_at = None
        _state.decision = Decision(False, "disabled" if not cfg.enabled else "no_address")
        _state.decided_at = now
        return

    # A plug we turned on at another address is not ours to leave on.
    if _state.held_ip is not None and _state.held_ip != cfg.ip:
        _stand_down(now)

    # Ask first, every time: the plug may have timed out, been switched by
    # hand, or been unreachable last time. What it says is what is true.
    try:
        heard = shelly.status(cfg.ip)
    except shelly.ShellyError as exc:
        _failed(exc, now)
        _state.decision = Decision(False, "no_plug")
        _state.decided_at = now
        return
    if _state.plug_on is not None and heard.on != _state.plug_on:
        _state.changed_at = now
    _state.plug_on = heard.on
    _state.power_w = heard.power_w
    _state.known = True

    decision = THERMOSTAT.decide(
        target_c=target_c(session, now),
        air=box_live.live.air(now),
        on=heard.on,
        changed_at=_state.changed_at,
        now=now,
    )
    _state.decision = decision
    _state.decided_at = now

    if decision.on:
        # Sent on every tick that wants heat, on or not: this is what keeps
        # the plug's own timer from running out.
        sent = _command(cfg.ip, True, now)
    elif heard.on:
        sent = _command(cfg.ip, False, now)
    else:
        _state.held_ip = _state.held_at = None
        sent = True
    if sent:
        _state.last_error = _state.last_error_at = None


# --- The panel ------------------------------------------------------------


def panel(session: Session, now: datetime) -> dict:
    """Everything `partials/heater_panel.html` shows. Temperatures are in
    Celsius; the template puts them in the display unit."""
    cfg = config(session)
    target = _target(session, now)
    air = box_live.live.air(now)
    held = state()

    if not cfg.enabled:
        reason = "disabled"
    elif not cfg.ip:
        reason = "no_address"
    elif held.decision is not None:
        reason = held.decision.reason
    else:
        reason = None

    if target.source == "override":
        target_from = "set here"
    elif target.source == "schedule":
        target_from = f"what {target.jar_name}'s plan assumes"
    else:
        target_from = "no active jar"

    return {
        "now": now,
        "enabled": cfg.enabled,
        "ip": cfg.ip,
        "running": cfg.ready,
        "target_c": target.c,
        "target_source": target.source,
        "target_from": target_from,
        "target_ok": target.c is not None
        and MIN_TARGET_C <= target.c <= MAX_TARGET_C,
        "override_c": cfg.override_c,
        "air_c": air.value if air else None,
        "air_at": air.at if air else None,
        # Only while it is running is what the plug last said worth showing.
        "plug_on": held.plug_on if cfg.ready and held.known else None,
        "power_w": held.power_w if cfg.ready and held.known else None,
        "changed_at": held.changed_at,
        "reason": reason,
        "reason_text": REASON_WORDS.get(reason or "", "Waiting for the next check, within a minute."),
        "decided_at": held.decided_at,
        "last_command": held.last_command,
        "last_command_at": held.last_command_at,
        "last_error": held.last_error,
        "last_error_at": held.last_error_at,
        "form_error": held.form_error,
        "watchdog_s": WATCHDOG_S,
        "min_c": MIN_TARGET_C,
        "max_c": MAX_TARGET_C,
        "ceiling_c": CEILING_C,
    }
