"""The counter's LED stick: the pour mapped onto ten lights, and the line sent."""

from __future__ import annotations

import pytest

from app.services import ledbar, scale_live, station
from app.services.ledbar import Pour
from tests.test_station import EMPTY, Rig, feed_up_to_water


class TestTheMapping:
    @pytest.mark.parametrize(
        "togo, span, tenths",
        [
            (100.0, 100.0, 0),     # nothing poured
            (55.0, 100.0, 25),     # halfway through the coarse part: 2.5 LEDs
            (10.0, 100.0, 50),     # 10 g short: the first five lit exactly
            (8.0, 100.0, 60),      # each 2 g of the last 10 is one LED
            (5.0, 100.0, 75),      # in between, the leading LED is half lit
            (1.0, 100.0, 95),
            (0.0, 100.0, 100),     # on the target: all ten
            (-3.0, 100.0, 100),    # over is never more than ten
        ],
    )
    def test_five_leds_for_the_bulk_and_five_for_the_last_ten_grams(self, togo, span, tenths):
        assert ledbar.tenths(togo, span) == tenths

    def test_it_only_ever_fills(self):
        values = [ledbar.tenths(togo / 2, 250.0) for togo in range(500, -1, -1)]
        assert values == sorted(values) and values[0] == 0 and values[-1] == 100

    def test_a_pour_smaller_than_ten_grams_starts_at_half(self):
        assert ledbar.tenths(8.0, 8.0) == 60  # the coarse half has nothing in it
        assert ledbar.tenths(10.0, 10.0) == 50

    def test_colours_follow_the_stations_own_zones(self):
        assert ledbar.bar_line(Pour(40.0, 100.0, "under")) == "led bar 33 a"
        assert ledbar.bar_line(Pour(1.5, 100.0, "on")) == "led bar 100 g"
        assert ledbar.bar_line(Pour(-5.0, 100.0, "over")) == "led bar 100 r"


class TestTheLine:
    def test_off_switch_wins(self):
        assert ledbar.line_for(Pour(5, 100, "under"), feeding=True, jar_due=True, on=False) == "led off"

    def test_pulse_only_between_feeds_and_only_when_a_jar_is_due(self):
        assert ledbar.line_for(None, feeding=False, jar_due=True) == "led pulse"
        assert ledbar.line_for(None, feeding=False, jar_due=False) == "led off"
        assert ledbar.line_for(None, feeding=True, jar_due=True) == "led off"


class TestFromAFeed:
    def test_the_bar_tracks_the_water_step_as_the_gauge_does(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        assert session.step is station.Step.WATER
        pour = session.pour()
        assert pour is not None and pour.zone == "under" and pour.span_g == pytest.approx(100.0)
        assert ledbar.bar_line(pour) == "led bar 0 a"
        # Pour all but 5 g of the 100 g of water.
        rig.scale.put(EMPTY + 30.0 + 95.0)
        rig.run(1.0)
        pour = session.pour()
        assert pour.togo_g == pytest.approx(5.0)
        assert ledbar.bar_line(pour) == "led bar 75 a"
        rig.scale.put(EMPTY + 30.0 + 100.0)
        rig.run(0.6)
        assert ledbar.bar_line(session.pour()) == "led bar 100 g"

    def test_nothing_to_pour_is_no_bar(self):
        rig = Rig()
        session = rig.session()
        assert session.pour() is None  # clearing the scale


class TestSending:
    @pytest.fixture(autouse=True)
    def _fresh(self, session):
        ledbar.feed.reset()
        scale_live.hub.reset()
        yield
        ledbar.feed.reset()
        scale_live.hub.reset()

    def test_nothing_goes_to_a_node_without_a_stick(self, session):
        assert ledbar.feed.take(session) == []

    def test_a_line_goes_when_it_changes_or_is_due_again(self, session):
        clock = [0.0]
        feed = ledbar.Feed(clock=lambda: clock[0])
        feed.stick(True)
        assert feed.take(session) == ["led off"]  # no jars: nothing due
        assert feed.take(session) == []
        clock[0] += ledbar.REFRESH_S + 0.1
        assert feed.take(session) == ["led off"]

    def test_a_held_up_feed_keeps_the_last_bar(self, session, monkeypatch):
        class Fake:
            feeding_id = None
            now: ledbar.Pour | None = ledbar.Pour(40.0, 100.0, "under")

            def pour(self):
                return self.now

        fake = Fake()
        monkeypatch.setattr(station, "current", lambda: fake)
        feed = ledbar.Feed()
        assert feed.current(session) == "led bar 33 a"
        fake.now = None  # the jar lifted off to pour from
        assert feed.current(session) == "led bar 33 a"
        fake.now = ledbar.Pour(0.0, 100.0, "on")
        assert feed.current(session) == "led bar 100 g"
        fake.now = None  # between steps
        assert feed.current(session) == "led bar 100 g"
        fake.feeding_id = 7  # saved: the feed is over
        assert feed.current(session) == "led off"
        fake.feeding_id, fake.now = None, None
        assert feed.current(session) == "led off"  # nothing held from the last feed

    def test_the_setting_turns_it_off(self, session):
        from app.services import settings_store

        settings_store.set_setting(session, ledbar.SETTING, "0")
        session.commit()
        assert ledbar.enabled(session) is False
        settings_store.set_setting(session, ledbar.SETTING, "1")
        assert ledbar.enabled(session) is True

    def test_the_settings_form_saves_it(self, client, session):
        response = client.post("/settings/station", data={"banner_s": "4"}, follow_redirects=False)
        assert response.status_code == 303
        assert ledbar.enabled(session) is False  # unchecked
        client.post("/settings/station", data={"banner_s": "4", "led_bar": "1"})
        session.expire_all()
        assert ledbar.enabled(session) is True
        assert "LED stick" in client.get("/settings").text

    def test_a_node_saying_it_has_a_stick_gets_lines(self, client, session):
        from app.services import node_lines

        node_lines.take_live(session, {"line": {"type": "leds", "state": "ready"}})
        answer = client.post("/api/sensors/scale/live", json={"state": "scanning"}).json()
        assert answer["commands"] == ["led off"]
