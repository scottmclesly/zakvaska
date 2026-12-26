"""The proofing box's heater, against a simulator.

There is no plug and no heater here. `FakeShelly` stands in for the plug
(it replaces `shelly.http_get`, the one function that would touch the
network, keeps every request, and honours `toggle_after` against a clock the
test moves), and `Box` is a box that warms with the heater on and leaks
toward the room. Nothing in this file may reach a real device.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from app.models.enums import JarOrigin, JarState
from app.services import box_live, heater, plan, scheduler, settings_store, shelly
from app.services import jars as jar_service
from app.services.box_live import Sample
from app.services.heater import BAND_C, Decision, Thermostat
from app.templates_env import templates

IP = "192.168.50.40"
START = datetime(2026, 12, 1, 6, 0, tzinfo=UTC)
#: The app's default: 80 °F, "the proofing box setting".
DEFAULT_C = 26.7


# --- The simulator ---------------------------------------------------------


class Clock:
    def __init__(self, at: datetime = START) -> None:
        self.now = at


class FakeShelly:
    """A Shelly plug, as far as two RPC methods go."""

    def __init__(self, clock: Clock, address: str = IP) -> None:
        self.clock = clock
        self.address = address
        self.on = False
        self.off_at: datetime | None = None
        #: "ok", "unreachable", "garbage", "html" or "crash".
        self.mode = "ok"
        self.requests: list[dict] = []
        #: Every time the relay really changed: (when, on).
        self.changes: list[tuple[datetime, bool]] = []

    # The relay itself.

    def _set(self, on: bool, at: datetime) -> None:
        if on != self.on:
            self.changes.append((at, on))
        self.on = on

    def settle(self, at: datetime | None = None) -> None:
        """Let the flip-back timer run out, if its time has come."""
        at = at or self.clock.now
        if self.on and self.off_at is not None and at >= self.off_at:
            self._set(False, self.off_at)
            self.off_at = None

    def is_on(self, at: datetime | None = None) -> bool:
        self.settle(at)
        return self.on

    # The network.

    def __call__(self, url: str, timeout: float) -> bytes:
        parts = urlsplit(url)
        method = parts.path.removeprefix("/rpc/")
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.requests.append(
            {
                "at": self.clock.now, "url": url, "host": parts.netloc,
                "method": method, "params": params, "timeout": timeout,
            }
        )
        assert parts.scheme == "http" and parts.netloc == self.address
        assert parts.path.startswith("/rpc/")
        if self.mode == "unreachable":
            raise shelly.ShellyError("could not reach the plug (timed out)")
        if self.mode == "crash":
            raise RuntimeError("something nobody planned for")
        if self.mode == "html":
            return b"<html>captive portal</html>"
        if self.mode == "garbage":
            return b'{"hello": "world"}'

        self.settle()
        if method == "Switch.GetStatus":
            return json.dumps(
                {
                    "id": 0, "source": "http", "output": self.on,
                    "apower": 148.2 if self.on else 0.0, "voltage": 120.1,
                    "temperature": {"tC": 31.4, "tF": 88.5},
                }
            ).encode()
        if method == "Switch.Set":
            was_on = self.on
            on = params["on"] == "true"
            self._set(on, self.clock.now)
            self.off_at = None
            if "toggle_after" in params:
                self.off_at = self.clock.now + timedelta(
                    seconds=float(params["toggle_after"])
                )
            return json.dumps({"was_on": was_on}).encode()
        return json.dumps({"code": 404, "message": "No handler"}).encode()

    def sets(self) -> list[dict]:
        return [r for r in self.requests if r["method"] == "Switch.Set"]


class Box:
    """Warms at 0.4 °C a minute with the heater on, and loses heat toward
    the room in proportion to how much warmer it is."""

    HEAT_C_PER_MIN = 0.4
    LOSS_PER_MIN = 0.02

    def __init__(self, temp_c: float = 20.0, room_c: float = 20.0) -> None:
        self.temp_c = temp_c
        self.room_c = room_c

    def advance(self, seconds: float, heating: bool) -> None:
        minutes = seconds / 60
        gain = self.HEAT_C_PER_MIN if heating else 0.0
        loss = self.LOSS_PER_MIN * (self.temp_c - self.room_c)
        self.temp_c += (gain - loss) * minutes


class Rig:
    """The plug, the box and the clock, moved together."""

    def __init__(self, session, plug: FakeShelly, clock: Clock, box: Box) -> None:
        self.session = session
        self.plug = plug
        self.clock = clock
        self.box = box
        self.trace: list[tuple[datetime, float]] = []
        self._half_minutes = 0

    def run(self, minutes: float, *, ticking: bool = True, reporting: bool = True) -> None:
        """Half a minute at a time: the box reports every 30 s, and the
        scheduler ticks every 60."""
        for _ in range(round(minutes * 2)):
            heating = self.plug.is_on()
            self.clock.now += timedelta(seconds=30)
            self.box.advance(30, heating)
            self.plug.settle()
            self.trace.append((self.clock.now, self.box.temp_c))
            if reporting:
                box_live.live.record(
                    self.clock.now, air_c=self.box.temp_c, rh_pct=70.0, probes={}
                )
            self._half_minutes += 1
            if ticking and self._half_minutes % 2 == 0:
                heater.tick(self.session, self.clock.now)


@pytest.fixture(autouse=True)
def _fresh():
    heater.reset()
    box_live.live.reset()
    yield
    heater.reset()
    box_live.live.reset()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def plug(monkeypatch, clock) -> FakeShelly:
    fake = FakeShelly(clock)
    monkeypatch.setattr(shelly, "http_get", fake)
    return fake


@pytest.fixture
def rig(session, plug, clock) -> Rig:
    return Rig(session, plug, clock, Box())


def configure(session, **overrides) -> None:
    values = {"heater_enabled": "1", "heater_shelly_ip": IP, **overrides}
    for key, value in values.items():
        settings_store.set_setting(session, key, value)
    session.commit()


def active_jar(session, name: str = "Rye", *, state=JarState.ACTIVE):
    jar = jar_service.create_jar(
        session, name=name, origin=JarOrigin.HOMEMADE, state=state,
        feed_interval_room_h=12,
    )
    session.commit()
    return jar


def fed(session, jar, at: datetime, ambient_c: float | None):
    jar_service.log_feeding(
        session, jar, fed_at=at, starter_g=20, flour_g=40, water_g=40,
        ambient_temp_c=ambient_c,
    )
    session.commit()


def report(clock: Clock, celsius: float) -> None:
    box_live.live.record(clock.now, air_c=celsius, rh_pct=None, probes={})


# --- Off until switched on -------------------------------------------------


def test_a_fresh_notebook_never_sends_a_request(session, rig):
    active_jar(session)
    rig.box.temp_c = 5.0
    rig.run(90)

    assert rig.plug.requests == []
    assert heater.state().decision == Decision(False, "disabled")
    assert heater.config(session) == heater.HeaterConfig(False, "", None)


def test_the_scheduler_tick_sends_nothing_by_default(session, plug, clock):
    active_jar(session)
    report(clock, 10.0)
    scheduler.reconcile_now()
    assert plug.requests == []


def test_switched_on_with_no_address_sends_nothing(session, rig):
    active_jar(session)
    configure(session, heater_shelly_ip="")
    rig.run(10)
    assert rig.plug.requests == []
    assert heater.state().decision.reason == "no_address"


def test_an_address_but_no_switch_sends_nothing(session, rig):
    active_jar(session)
    configure(session, heater_enabled="0")
    rig.run(10)
    assert rig.plug.requests == []


def test_a_hand_edited_address_is_no_address(session, rig):
    active_jar(session)
    configure(session, heater_shelly_ip="1.2.3.4/rpc/Shelly.FactoryReset")
    rig.run(5)
    assert rig.plug.requests == []
    assert heater.config(session).ip == ""


# --- The long run ----------------------------------------------------------


def _switch_gaps(changes) -> list[float]:
    times = [at for at, _ in changes]
    return [(b - a).total_seconds() for a, b in zip(times, times[1:])]


def test_a_cold_box_is_brought_to_the_target_and_held(session, rig, capsys):
    active_jar(session)  # never fed: its plan assumes the default, 26.7 °C
    configure(session)
    assert heater.target_c(session, rig.clock.now) == pytest.approx(DEFAULT_C)

    rig.run(40)
    assert rig.box.temp_c > DEFAULT_C - 1.0, "not warm after 40 minutes"
    settled_from = len(rig.trace)

    rig.run(6 * 60)
    held = [temp for _, temp in rig.trace[settled_from:]]
    assert max(held) < DEFAULT_C + 1.0
    assert min(held) > DEFAULT_C - 1.0
    assert heater.state().last_error is None

    # It really cycled, and never faster than three minutes: by the plug's
    # own account of when its relay moved...
    gaps = _switch_gaps(rig.plug.changes)
    assert len(rig.plug.changes) > 20
    assert min(gaps) >= 180
    # ...and by what it was asked: an OFF never within three minutes of the
    # ON that started the run, nor an ON within three minutes of an OFF.
    sets = rig.plug.sets()
    asked = [(r["at"], r["params"]["on"] == "true") for r in sets]
    flips = [asked[0]] + [b for a, b in zip(asked, asked[1:]) if a[1] != b[1]]
    assert min(_switch_gaps(flips)) >= 180
    # The watchdog never had to act: every OFF was one that was asked for.
    assert [c for c in rig.plug.changes if not c[1]] == [f for f in flips if not f[1]]

    # Only the two methods, ever, and only at the one address.
    assert {r["method"] for r in rig.plug.requests} == {"Switch.GetStatus", "Switch.Set"}
    assert {r["host"] for r in rig.plug.requests} == {IP}
    assert all(r["timeout"] == shelly.TIMEOUT_S for r in rig.plug.requests)
    for request in rig.plug.requests:
        if request["method"] == "Switch.GetStatus":
            assert request["params"] == {"id": "0"}
        elif request["params"]["on"] == "true":
            assert request["params"] == {"id": "0", "on": "true", "toggle_after": "150"}
        else:
            assert request["params"] == {"id": "0", "on": "false"}

    with capsys.disabled():
        print(
            f"\n[heater sim] held {min(held):.2f}..{max(held):.2f} °C around "
            f"{DEFAULT_C} over 6 h; {len(rig.plug.changes)} switchings, "
            f"shortest gap {min(gaps):.0f} s; {len(rig.plug.requests)} requests"
        )


def test_a_box_already_warm_is_left_alone(session, rig):
    active_jar(session)
    configure(session)
    rig.box.temp_c = rig.box.room_c = 29.0
    rig.run(30)
    assert rig.plug.sets() == []
    assert not rig.plug.is_on()
    assert heater.state().decision.reason == "above_band"


# --- The watchdog ----------------------------------------------------------


def test_the_plug_turns_itself_off_when_the_ticks_stop(session, rig):
    active_jar(session)
    configure(session)
    rig.run(5)
    assert rig.plug.is_on()
    last_on = rig.plug.sets()[-1]
    assert last_on["params"]["toggle_after"] == str(heater.WATCHDOG_S) == "150"

    # Zakvaska dies here. The box keeps reporting; nobody is listening.
    before = len(rig.plug.requests)
    rig.run(2, ticking=False)
    assert rig.plug.is_on(), "still inside the 150 s"
    rig.run(1, ticking=False)
    assert not rig.plug.is_on()
    assert len(rig.plug.requests) == before

    went_off = rig.plug.changes[-1]
    assert went_off[1] is False
    assert (went_off[0] - last_on["at"]).total_seconds() == 150


def test_every_on_carries_the_timer_and_no_off_does(session, rig):
    active_jar(session)
    configure(session)
    rig.run(120)
    ons = [r for r in rig.plug.sets() if r["params"]["on"] == "true"]
    offs = [r for r in rig.plug.sets() if r["params"]["on"] == "false"]
    assert ons and offs
    assert all(r["params"].get("toggle_after") == "150" for r in ons)
    assert all("toggle_after" not in r["params"] for r in offs)
    # While it heats, the ON is renewed every tick: never more than a
    # minute between one and the next within a run.
    assert heater.WATCHDOG_S > 2 * scheduler.TICK_SECONDS


def test_on_is_renewed_every_tick_while_heating(session, rig):
    active_jar(session)
    configure(session)
    rig.run(6)
    ons = [r["at"] for r in rig.plug.sets()]
    assert len(ons) == 6
    assert {(b - a).total_seconds() for a, b in zip(ons, ons[1:])} == {60}


# --- Fail safe -------------------------------------------------------------


def test_no_reading_for_two_minutes_turns_it_off(session, rig):
    active_jar(session)
    configure(session)
    rig.run(2)
    assert rig.plug.is_on()

    # The box node goes quiet, one minute into the minimum-on time.
    rig.run(2, reporting=False)
    assert rig.plug.is_on(), "the last reading is still fresh enough"
    rig.run(1, reporting=False)
    assert not rig.plug.is_on()
    assert rig.plug.sets()[-1]["params"] == {"id": "0", "on": "false"}
    assert heater.state().decision == Decision(False, "no_reading")

    # And it stays off, saying nothing more to the relay.
    count = len(rig.plug.sets())
    rig.run(10, reporting=False)
    assert len(rig.plug.sets()) == count


def test_with_no_reading_at_all_it_never_turns_on(session, rig):
    active_jar(session)
    configure(session)
    rig.run(10, reporting=False)
    assert rig.plug.sets() == []
    assert heater.state().decision.reason == "no_reading"


def test_air_at_the_ceiling_turns_it_off_inside_the_minimum_on(session, rig, clock):
    active_jar(session)
    configure(session)
    rig.run(1)
    assert rig.plug.is_on()
    turned_on = rig.plug.changes[-1][0]

    clock.now += timedelta(seconds=60)
    report(clock, 35.0)
    result = heater.tick(session, clock.now)

    assert result.decision == Decision(False, "too_hot")
    assert not rig.plug.is_on()
    assert (rig.plug.changes[-1][0] - turned_on).total_seconds() == 60


def test_a_target_out_of_range_keeps_it_off(session, rig):
    active_jar(session)
    configure(session, heater_target_c="45")
    rig.run(10)
    assert rig.plug.sets() == []
    assert heater.state().decision.reason == "bad_target"


def test_no_active_jar_and_no_override_keeps_it_off(session, rig):
    configure(session)
    rig.run(10)
    assert rig.plug.sets() == []
    assert heater.state().decision.reason == "no_target"


# --- The plug misbehaves ---------------------------------------------------


@pytest.mark.parametrize("mode", ["unreachable", "garbage", "html", "crash"])
def test_a_plug_that_fails_never_breaks_the_tick(session, rig, mode):
    active_jar(session)
    configure(session)
    rig.run(3)
    assert rig.plug.is_on()

    rig.plug.mode = mode
    rig.run(6)  # no exception escapes
    held = heater.state()
    assert held.last_error
    assert held.known is False
    assert held.decision.reason == "no_plug"
    # Nobody renewed it, so it turned itself off.
    assert not rig.plug.is_on()

    rig.plug.mode = "ok"
    rig.run(1)
    held = heater.state()
    assert held.known and held.plug_on is False
    rig.run(4)  # the three-minute rest, then heat again
    assert heater.state().last_error is None
    assert rig.plug.is_on()


def test_after_an_error_it_asks_before_it_assumes(session, rig):
    active_jar(session)
    configure(session)
    rig.run(3)
    rig.plug.mode = "unreachable"
    rig.run(1)
    rig.plug.mode = "ok"
    before = len(rig.plug.requests)
    rig.run(1)
    assert rig.plug.requests[before]["method"] == "Switch.GetStatus"


def test_a_failed_on_is_recorded_and_tried_again(session, rig, monkeypatch):
    active_jar(session)
    configure(session)
    real = shelly.switch
    monkeypatch.setattr(
        shelly, "switch",
        lambda *a, **k: (_ for _ in ()).throw(shelly.ShellyError("the plug answered 500")),
    )
    rig.run(2)
    assert heater.state().last_error == "the plug answered 500"
    assert not rig.plug.is_on()
    monkeypatch.setattr(shelly, "switch", real)
    rig.run(1)
    assert rig.plug.is_on()
    assert heater.state().last_error is None


def test_the_scheduler_survives_a_heater_that_raises(session, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("no")

    monkeypatch.setattr(heater, "tick", boom)
    scheduler.reconcile_now()  # must not raise


def test_tick_survives_anything(session, plug, monkeypatch, clock):
    configure(session)
    monkeypatch.setattr(heater, "target_c", lambda *a: 1 / 0)
    result = heater.tick(session, clock.now)
    assert result.last_error == "ZeroDivisionError"


# --- Switching it off ------------------------------------------------------


def test_switching_it_off_sends_one_off(session, rig):
    active_jar(session)
    configure(session)
    rig.run(4)
    assert rig.plug.is_on()

    configure(session, heater_enabled="0")
    before = len(rig.plug.requests)
    rig.run(10)
    after = rig.plug.requests[before:]
    assert [(r["method"], r["params"]) for r in after] == [
        ("Switch.Set", {"id": "0", "on": "false"})
    ]
    assert not rig.plug.is_on()
    # Inside the minimum-on time or not: off means off.
    assert heater.state().decision.reason == "disabled"


def test_taking_the_address_away_turns_off_the_plug_it_had_on(session, rig):
    active_jar(session)
    configure(session)
    rig.run(4)
    configure(session, heater_shelly_ip="")
    before = len(rig.plug.requests)
    rig.run(5)
    assert [r["params"] for r in rig.plug.requests[before:]] == [{"id": "0", "on": "false"}]
    assert not rig.plug.is_on()


def test_an_off_that_fails_is_retried_only_while_the_plug_could_be_on(session, rig):
    active_jar(session)
    configure(session)
    rig.run(4)
    configure(session, heater_enabled="0")
    rig.plug.mode = "unreachable"
    before = len(rig.plug.requests)
    rig.run(30)
    tries = rig.plug.requests[before:]
    assert 1 <= len(tries) <= 3
    assert all(r["params"] == {"id": "0", "on": "false"} for r in tries)
    assert not rig.plug.is_on()  # its own timer saw to it


# --- The client ------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "", "   ", "1.2.3.4/rpc/Shelly.FactoryReset", "a b", "http://x",
        "1.2.3.4?x=1", "1.2.3.4#frag", "user@1.2.3.4", "1.2.3.4:", "1.2.3.4:0",
        "1.2.3.4:99999", "1.2.3.4:80:80", "1.2.3", "1.2.3.4.5", "256.1.1.1",
        "-host", "host-", "a..b", ".local", "shelly_plug", "1.2\n.3.4", "::1",
        "1.2.3.4/../x", "sh%65lly", "плита", None,
    ],
)
def test_addresses_that_are_refused(plug, bad):
    with pytest.raises(shelly.ShellyError):
        shelly.clean_address(bad)
    with pytest.raises(shelly.ShellyError):
        shelly.status(bad)
    with pytest.raises(shelly.ShellyError):
        shelly.switch(bad, False)
    assert plug.requests == []


@pytest.mark.parametrize(
    "good",
    ["192.168.1.40", "10.0.0.7:8080", "shelly-box.local", "ShellyPlugUS-A1B2C3", "plug.lan:80"],
)
def test_addresses_that_are_taken(good):
    assert shelly.clean_address(f"  {good} ") == good


def test_the_exact_requests(plug, clock):
    assert shelly.status(IP) == shelly.ShellyStatus(on=False, power_w=0.0, temp_c=31.4)
    shelly.switch(IP, True, 150)
    assert shelly.status(IP).on is True
    shelly.switch(IP, False, 150)  # a timer on an OFF would turn it back ON
    shelly.switch(IP, True, None)
    assert [r["url"] for r in plug.requests] == [
        f"http://{IP}/rpc/Switch.GetStatus?id=0",
        f"http://{IP}/rpc/Switch.Set?id=0&on=true&toggle_after=150",
        f"http://{IP}/rpc/Switch.GetStatus?id=0",
        f"http://{IP}/rpc/Switch.Set?id=0&on=false",
        f"http://{IP}/rpc/Switch.Set?id=0&on=true",
    ]


def test_the_client_has_two_methods_and_no_more():
    public = {
        name for name, value in vars(shelly).items()
        if callable(value) and not name.startswith("_")
        and getattr(value, "__module__", None) == shelly.__name__
    }
    assert public == {
        "ShellyError", "ShellyStatus", "clean_address", "http_get", "status", "switch",
    }


@pytest.mark.parametrize(
    "body",
    [b"", b"not json", b"[]", b"null", b'{"output": "yes"}', b'{"output": 1}',
     b'{"code": -103, "message": "No such component"}'],
)
def test_answers_that_are_not_a_status(monkeypatch, body):
    monkeypatch.setattr(shelly, "http_get", lambda url, timeout: body)
    with pytest.raises(shelly.ShellyError):
        shelly.status(IP)
    with pytest.raises(shelly.ShellyError):
        shelly.switch(IP, True, 150)


def test_a_status_with_the_extras_missing(monkeypatch):
    monkeypatch.setattr(shelly, "http_get", lambda url, timeout: b'{"output": true}')
    assert shelly.status(IP) == shelly.ShellyStatus(on=True, power_w=None, temp_c=None)


def test_an_auto_off_must_be_positive(plug):
    with pytest.raises(shelly.ShellyError):
        shelly.switch(IP, True, 0)
    assert plug.requests == []


# --- The thermostat, on its own --------------------------------------------

T = Thermostat()
NOW = START
LONG_AGO = NOW - timedelta(hours=1)


def air(celsius: float, age_s: float = 10) -> Sample:
    return Sample(NOW - timedelta(seconds=age_s), celsius)


def decide(celsius, on, *, target=25.0, changed_at=LONG_AGO, sample=None):
    return T.decide(
        target_c=target,
        air=sample if sample is not None else (air(celsius) if celsius is not None else None),
        on=on, changed_at=changed_at, now=NOW,
    )


def test_the_band_is_one_fahrenheit_degree():
    assert BAND_C == pytest.approx(0.5556, abs=1e-4)
    assert T.min_on == T.min_off == timedelta(minutes=3)


def test_below_the_band_turns_on():
    assert decide(25.0 - BAND_C - 0.01, False) == Decision(True, "below_band")
    assert decide(20.0, True) == Decision(True, "below_band")


def test_above_the_band_turns_off():
    assert decide(25.0 + BAND_C + 0.01, True) == Decision(False, "above_band")
    assert decide(30.0, False) == Decision(False, "above_band")


@pytest.mark.parametrize("celsius", [25.0 - BAND_C, 24.8, 25.0, 25.3, 25.0 + BAND_C])
def test_inside_the_band_it_stays_as_it_is(celsius):
    assert decide(celsius, True) == Decision(True, "holding")
    assert decide(celsius, False) == Decision(False, "holding")


def test_minimum_on_holds_an_off():
    just_on = NOW - timedelta(seconds=179)
    assert decide(27.0, True, changed_at=just_on) == Decision(True, "min_on")
    done = NOW - timedelta(seconds=180)
    assert decide(27.0, True, changed_at=done) == Decision(False, "above_band")


def test_minimum_off_holds_an_on():
    just_off = NOW - timedelta(seconds=179)
    assert decide(20.0, False, changed_at=just_off) == Decision(False, "min_off")
    done = NOW - timedelta(seconds=180)
    assert decide(20.0, False, changed_at=done) == Decision(True, "below_band")


def test_an_unknown_last_change_holds_nothing_back():
    assert decide(20.0, False, changed_at=None) == Decision(True, "below_band")
    assert decide(27.0, True, changed_at=None) == Decision(False, "above_band")


@pytest.mark.parametrize("on", [True, False])
def test_the_safety_cases_ignore_the_minimum_on(on):
    just_now = NOW - timedelta(seconds=5)
    cases = {
        "no_reading": decide(None, on, changed_at=just_now),
        "too_hot": decide(35.0, on, changed_at=just_now, target=32.0),
        "bad_target": decide(20.0, on, changed_at=just_now, target=40.0),
        "no_target": decide(20.0, on, changed_at=just_now, target=None),
    }
    for reason, decision in cases.items():
        assert decision == Decision(False, reason)
        assert decision.safety


def test_a_stale_or_broken_reading_is_no_reading():
    assert decide(None, True, sample=air(20.0, age_s=121)).reason == "no_reading"
    assert decide(None, True, sample=air(20.0, age_s=120)).reason == "below_band"
    assert decide(None, True, sample=air(float("nan"))).reason == "no_reading"


def test_the_ceiling_is_at_or_above():
    assert decide(34.99, True, target=32.0).reason == "above_band"
    assert decide(35.0, True, target=32.0).reason == "too_hot"
    assert decide(60.0, False, target=32.0).reason == "too_hot"


@pytest.mark.parametrize("target", [14.9, 32.1, -5.0, 100.0, float("nan"), float("inf")])
def test_targets_outside_the_range_are_refused(target):
    assert decide(10.0, True, target=target) == Decision(False, "bad_target")


@pytest.mark.parametrize("target", [15.0, 26.7, 32.0])
def test_targets_at_the_edges_are_taken(target):
    assert decide(10.0, False, target=target) == Decision(True, "below_band")


def test_every_reason_has_words():
    reasons = {
        "disabled", "no_address", "no_target", "bad_target", "no_reading",
        "too_hot", "below_band", "above_band", "holding", "min_on", "min_off",
        "no_plug",
    }
    assert reasons == set(heater.REASON_WORDS)
    assert heater.SAFETY_REASONS < reasons


# --- The target ------------------------------------------------------------


def test_no_jars_no_target(session):
    assert heater.target_c(session, START) is None


def test_a_jar_never_fed_assumes_the_default(session):
    active_jar(session)
    assert heater.target_c(session, START) == pytest.approx(26.7)
    settings_store.set_setting(session, "default_ferment_temp_c", "24")
    session.commit()
    assert heater.target_c(session, START) == pytest.approx(24.0)


def test_the_target_is_what_the_jars_plan_assumes(session):
    jar = active_jar(session)
    fed(session, jar, START - timedelta(hours=30), 22.0)
    fed(session, jar, START - timedelta(hours=3), 28.0)
    made = plan.jar_plan(session, jar, now=START, until=START + timedelta(hours=24))
    assert made.last_cycle.temp_c == 28.0
    assert heater.target_c(session, START) == made.last_cycle.temp_c

    # A feed logged without a temperature: the plan falls back, and so do we.
    fed(session, jar, START - timedelta(hours=1), None)
    made = plan.jar_plan(session, jar, now=START, until=START + timedelta(hours=24))
    assert heater.target_c(session, START) == made.last_cycle.temp_c == pytest.approx(26.7)


def test_the_warmest_active_jar_wins(session):
    cool = active_jar(session, "Control")
    warm = active_jar(session, "Homemade")
    fed(session, cool, START - timedelta(hours=2), 24.0)
    fed(session, warm, START - timedelta(hours=2), 28.0)
    assert heater.target_c(session, START) == 28.0
    assert heater.panel(session, START)["target_from"] == "what Homemade's plan assumes"


def test_jars_that_are_not_in_the_box_do_not_count(session):
    fridge = active_jar(session, "Fridge", state=JarState.FRIDGE)
    fed(session, fridge, START - timedelta(hours=2), 30.0)
    gone = active_jar(session, "Gone")
    fed(session, gone, START - timedelta(hours=2), 31.0)
    jar_service.set_archived(session, gone, True)
    session.commit()
    assert heater.target_c(session, START) is None

    here = active_jar(session, "Here")
    fed(session, here, START - timedelta(hours=2), 25.0)
    assert heater.target_c(session, START) == 25.0


def test_an_override_wins(session):
    jar = active_jar(session)
    fed(session, jar, START - timedelta(hours=2), 28.0)
    configure(session, heater_target_c="24.5")
    assert heater.target_c(session, START) == 24.5
    assert heater.panel(session, START)["target_source"] == "override"

    configure(session, heater_target_c="warm")  # hand-edited nonsense
    assert heater.target_c(session, START) == 28.0


def test_the_override_is_what_the_box_is_held_at(session, rig):
    configure(session, heater_target_c="24")  # and no jar at all
    rig.run(240)
    held = [temp for _, temp in rig.trace[60:]]
    assert 23.0 < min(held) and max(held) < 25.0


# --- The form --------------------------------------------------------------


def post(client, **data):
    return client.post("/box/heater", data=data, follow_redirects=False)


def test_the_form_saves_and_goes_back_to_its_page(client, session, plug):
    response = post(client, enabled="1", ip=" 192.168.50.40 ", target="80")
    assert response.status_code == 303
    assert response.headers["location"] == "/box/heater"

    cfg = heater.config(session)
    assert cfg.enabled and cfg.ip == IP
    assert cfg.override_c == pytest.approx(26.67, abs=0.01)  # 80 °F, kept in °C
    assert heater.state().form_error is None
    assert plug.requests == []  # saving is not switching: the tick does that


def test_the_target_is_typed_in_the_unit_on_display(client, session, plug):
    settings_store.set_setting(session, "temp_unit", "C")
    session.commit()
    post(client, ip=IP, target="27.5")
    assert heater.config(session).override_c == 27.5
    post(client, ip=IP, target="")
    session.expire_all()
    assert heater.config(session).override_c is None


@pytest.mark.parametrize(
    ("data", "said"),
    [
        ({"enabled": "1", "ip": "1.2.3.4/rpc/Shelly.FactoryReset", "target": ""}, "address"),
        ({"enabled": "1", "ip": "http://x", "target": ""}, "address"),
        ({"enabled": "1", "ip": IP, "target": "hot"}, "number"),
        ({"enabled": "1", "ip": IP, "target": "120"}, "between 59°F and 90°F"),
        ({"enabled": "1", "ip": IP, "target": "nan"}, "between"),
    ],
)
def test_a_bad_value_keeps_the_old_one(client, session, plug, data, said):
    configure(session, heater_enabled="0", heater_shelly_ip="10.0.0.9", heater_target_c="25.00")
    response = post(client, **data)
    assert response.status_code == 303 and response.headers["location"] == "/box/heater"

    session.expire_all()
    cfg = heater.config(session)
    assert not cfg.enabled, "a form with a mistake in it switches nothing on"
    # Only the box with the mistake in it is kept back: a good address
    # beside a bad target is saved, and so is a blank target (follow the
    # schedule) beside a bad address.
    if said == "address":
        assert (cfg.ip, cfg.override_c) == ("10.0.0.9", None)
    else:
        assert (cfg.ip, cfg.override_c) == (IP, 25.0)
    assert said in heater.state().form_error
    assert plug.requests == []

    # The next good save clears the complaint.
    post(client, ip="10.0.0.9", target="77")
    assert heater.state().form_error is None


def test_switching_on_needs_an_address(client, session, plug):
    response = post(client, enabled="1", ip="", target="")
    assert response.status_code == 303
    assert not heater.config(session).enabled
    assert "address" in heater.state().form_error


def test_a_mistake_does_not_switch_off_a_heater_that_was_on(client, session, plug):
    configure(session)
    post(client, enabled="1", ip=IP, target="lots")
    session.expire_all()
    assert heater.config(session).enabled


def test_saving_with_the_switch_off_sends_one_off(client, session, rig, monkeypatch):
    # The route reads the real clock; the plug here lives on the rig's.
    monkeypatch.setattr("app.routes.deps.utcnow", lambda: rig.clock.now)
    active_jar(session)
    configure(session)
    rig.run(4)
    assert rig.plug.is_on()
    before = len(rig.plug.requests)

    post(client, ip=IP, target="")

    assert [r["params"] for r in rig.plug.requests[before:]] == [{"id": "0", "on": "false"}]
    assert not rig.plug.is_on()
    session.expire_all()
    rig.run(5)
    assert len(rig.plug.requests) == before + 1


def test_saving_with_the_switch_off_and_nothing_on_sends_nothing(client, session, plug):
    post(client, ip=IP, target="")
    assert plug.requests == []


# --- The panel -------------------------------------------------------------


def test_the_form_is_in_settings_and_the_box_only_shows_the_heater(client):
    page = client.get("/box/heater").text
    assert "<h1>Settings</h1>" in page and 'name="target"' in page
    box = client.get("/box").text
    assert 'href="/box/heater"' in box and "Heater off" in box
    assert 'name="target"' not in box and 'name="ip"' not in box


def render_panel(session, now, unit="F") -> str:
    template = templates.env.get_template("partials/heater_panel.html")
    return template.render(heater=heater.panel(session, now), temp_unit=unit)


def test_the_panel_says_when_it_is_off(session):
    html = render_panel(session, START)
    assert "The heater is switched off" in html
    assert 'action="/box/heater"' in html and 'method="post"' in html
    assert 'name="enabled" value="1" >' in html  # not ticked
    assert "auto-off is the safety net" in html
    assert "150" in html
    assert "<script" not in html


def test_the_panel_while_it_runs(session, rig):
    active_jar(session)
    configure(session)
    rig.run(10)
    html = render_panel(session, rig.clock.now)
    assert "The heater is on" in html
    assert "drawing 148 W" in html
    assert "Below the target, so the heater is on." in html
    assert "80°F" in html  # the target, 26.7 °C, in the display unit
    assert "what Rye&#39;s plan assumes" in html
    assert f'value="{IP}"' in html
    assert 'name="enabled" value="1" checked' in html
    assert "switched off" not in html

    celsius = render_panel(session, rig.clock.now, unit="C")
    assert "27°C" in celsius and "°F" not in celsius


def test_the_panel_shows_what_went_wrong(session, rig):
    active_jar(session)
    configure(session)
    rig.run(3)
    rig.plug.mode = "unreachable"
    rig.run(2)
    html = render_panel(session, rig.clock.now)
    assert "could not reach the plug" in html
    assert "The plug has not answered yet" in html

    heater.set_form_error("The target must be a number")
    assert "Not saved:" in render_panel(session, rig.clock.now)


def test_the_panel_shows_the_override_in_the_box(session):
    configure(session, heater_target_c="26.67")
    html = render_panel(session, START)
    assert 'name="target"' in html and 'value="80"' in html
    assert "set here" in html
    assert "no reading" in html
