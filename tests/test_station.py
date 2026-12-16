"""The feeding station, driven by a simulated scale.

`Rig` wires the simulator in tools/counter-bridge/scale_sim.py to the live
hub on a clock that only moves when the test moves it, so a whole feed,
pours and pauses and all, runs in milliseconds and the same way every time.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "counter-bridge"))
from scale_sim import SimScale  # noqa: E402

from app.services import scale_live, station  # noqa: E402
from app.services.scale_live import Hub  # noqa: E402
from app.services.station import FlourPlan, Phase, Plan, Step  # noqa: E402

EMPTY = 412.0  # the jar, with its silicone base


def grams(value: float) -> str:
    return f"{value:.0f} g"


class Rig:
    """A scale, a hub and a clock."""

    def __init__(self, **scale) -> None:
        self.t = 100.0
        self.scale = SimScale(**scale)
        self.hub = Hub(clock=lambda: self.t)
        self.tares = 0

    def run(self, seconds: float, *, dt: float = 0.2) -> None:
        for _ in range(round(seconds / dt)):
            self.t += dt
            self.scale.advance(dt)
            reading = self.scale.read()
            if reading is None:
                continue
            self.hub.publish(*reading)
            for command in self.hub.take_commands():
                assert command == "tare"
                self.scale.tare()
                self.tares += 1

    def until(self, session, step: Step, *, limit: float = 30.0, phase: Phase = Phase.MEASURE) -> None:
        """Run until `step` is up and its card has gone (or until it is at
        `phase`): the step is being weighed, as a baker would see it."""
        waited = 0.0
        while session.step is not step or session.phase is not phase:
            session.view(grams)  # a page is watching: cards time out by it too
            self.run(0.2)
            waited += 0.2
            assert waited < limit, f"still at {session.step} after {limit} s: {session.view(grams)}"

    def session(self, plan: Plan | None = None, empty: float = EMPTY) -> station.Session:
        plan = plan or Plan(30.0, 100.0, (FlourPlan("whole rye", 100.0),))
        session = station.Session(
            jar_id=1, jar_name="Old Rye", empty_g=empty, plan=plan, hub=self.hub
        )
        self.hub.subscribe(session.on_reading)
        return session


def feed_up_to_water(rig: Rig, session: station.Session, *, contents: float = 180.0) -> None:
    rig.until(session, Step.JAR_ON)
    rig.scale.put(EMPTY + contents)
    rig.until(session, Step.DISCARD)
    rig.scale.lift()
    rig.run(2.0)
    rig.scale.put(EMPTY + 30.0)
    rig.until(session, Step.WATER)


# --- the arithmetic -----------------------------------------------------------


class TestTolerance:
    @pytest.mark.parametrize(
        "value, where",
        [(97.9, "under"), (98.0, "on"), (100.0, "on"), (102.0, "on"), (102.1, "over")],
    )
    def test_two_grams_either_side_is_on_target(self, value, where):
        assert station.zone(value, 100.0) == where


class TestRatio:
    def test_written_starter_flour_water(self):
        assert station.ratio_text(30, 100, 100) == "30 : 100 : 100"
        assert station.ratio_text(30.4, 101, 99.5) == "30.4 : 101 : 99.5"

    def test_in_parts_of_starter(self):
        assert station.ratio_parts(30, 100, 100) == "1 : 3.3 : 3.3"
        assert station.ratio_parts(0, 100, 100) == ""

    def test_flour_grows_with_water_that_went_over(self):
        flours = (FlourPlan("rye", 80.0), FlourPlan("wheat", 20.0))
        scaled = station.scale_flours(flours, water_actual=112.0, water_planned=100.0)
        assert [f.grams for f in scaled] == [90.0, 22.0]
        assert [f.name for f in scaled] == ["rye", "wheat"]

    def test_water_on_or_under_plan_never_shrinks_the_flour(self):
        flours = (FlourPlan("rye", 100.0),)
        assert station.scale_flours(flours, water_actual=100.0, water_planned=100.0) == flours
        assert station.scale_flours(flours, water_actual=95.0, water_planned=100.0) == flours


class TestTheLiveHub:
    def test_a_fresh_reading_is_live_and_a_stale_one_is_not(self):
        rig = Rig()
        rig.hub.publish(12.0, False)
        assert rig.hub.live().link == scale_live.LIVE and rig.hub.live().g == 12.0
        rig.t += 2.1
        live = rig.hub.live()
        assert live.link == scale_live.ASLEEP and live.reading is None

    def test_nothing_ever_heard_is_offline(self):
        assert Rig().hub.live().link == scale_live.OFFLINE

    def test_a_node_that_went_quiet_is_offline(self):
        rig = Rig()
        rig.hub.node_state("scanning")
        assert rig.hub.live().link == scale_live.ASLEEP
        rig.t += 31
        assert rig.hub.live().link == scale_live.OFFLINE

    def test_connecting_while_the_scale_wakes(self):
        rig = Rig()
        rig.hub.node_state("scanning")
        rig.hub.node_state("connecting")
        assert rig.hub.live().link == scale_live.CONNECTING
        rig.hub.publish(0.0, False)
        assert rig.hub.live().link == scale_live.LIVE

    def test_a_flood_is_thinned(self):
        rig = Rig()
        assert rig.hub.publish(1.0, False) is not None
        rig.t += 0.01
        assert rig.hub.publish(2.0, False) is None
        assert rig.hub.live().g == 1.0

    def test_a_weight_that_has_not_moved_counts_as_settled_without_the_flag(self):
        rig = Rig()
        rig.hub.publish(0.0, False)
        assert not rig.hub.live().reading.settled(rig.t)
        for _ in range(6):
            rig.t += 0.2
            rig.hub.publish(0.0, False)
        assert rig.hub.live().reading.settled(rig.t)

    def test_a_command_is_handed_over_once_and_only_while_the_scale_is_there(self):
        rig = Rig()
        rig.hub.send("tare")
        assert rig.hub.take_commands() == []  # no scale to hear it: dropped
        rig.hub.publish(4.0, True)
        rig.hub.send("tare")
        rig.hub.send("tare")
        assert rig.hub.take_commands() == ["tare"]
        assert rig.hub.take_commands() == []

    def test_each_wake_is_a_new_connection(self):
        rig = Rig()
        rig.hub.node_state("ready")
        first = rig.hub.publish(1.0, True).link_epoch
        rig.t += 1
        rig.hub.node_state("scale_off")
        rig.hub.node_state("ready")
        assert rig.hub.publish(1.0, True).link_epoch == first + 1


# --- the simulator itself ---------------------------------------------------


class TestTheSimulatedScale:
    def test_it_settles_about_a_second_after_the_weight_stops(self):
        scale = SimScale()
        scale.put(500, over=0.4)
        scale.advance(0.5)
        assert scale.read() == (500.0, False)
        scale.advance(1.0)
        assert scale.read() == (500.0, True)

    def test_it_switches_off_when_left_alone_and_zeroes_itself_coming_back(self):
        scale = SimScale(auto_off_s=300)
        scale.put(600)
        for _ in range(1600):
            scale.advance(0.2)
        assert scale.read() is None
        scale.wake()
        scale.advance(0.2)
        assert scale.read()[0] == 0.0  # 600 g still on it


# --- a whole feed ---------------------------------------------------------------


class TestAFeed:
    def test_the_whole_way_through(self):
        rig = Rig()
        session = rig.session()
        assert session.step is Step.CLEAR

        rig.until(session, Step.JAR_ON)           # an empty scale at zero
        assert rig.tares == 0

        rig.scale.put(EMPTY + 180.0)              # the jar, with 180 g in it
        rig.until(session, Step.DISCARD)
        view = session.view(grams)
        assert view["big"] == "150 g" and view["big_label"] == "to take out"
        assert view["sub"] == "180 g in the jar"

        rig.scale.lift()                          # to the bin and back
        rig.run(3.0)
        assert session.paused and session.step is Step.DISCARD
        rig.scale.put(EMPTY + 31.0)
        rig.until(session, Step.WATER)
        assert session.starter_g == 31.0
        assert session.chime == 1

        rig.scale.add(60.0, over=3.0)             # a pause mid-pour is not the end
        rig.run(6.0)
        assert session.step is Step.WATER
        assert session.view(grams)["sub"] == "40 g to go"
        rig.scale.add(40.0, over=2.0)
        rig.until(session, Step.MIX)
        assert session.water_g == 100.0 and not session.water_over

        rig.scale.wobble_g = 6.0                  # a spoon at work
        rig.scale.add(25.0, over=0.3)
        rig.run(4.0)
        rig.scale.add(-25.0, over=0.3)
        rig.run(2.0)
        assert session.step is Step.MIX and session.actions() == ["done"]
        session.press("done")
        assert session.step is Step.FLOUR

        rig.run(1.5)                              # hold still: the new baseline
        rig.scale.wobble_g = 0.0
        rig.scale.add(99.0, over=4.0)
        rig.until(session, Step.STIR)
        session.press("done")
        assert session.flour_g == [99.0]
        assert session.chime == 3

        summary = session.view(grams)["summary"]
        assert summary["planned_ratio"] == "30 : 100 : 100"
        assert summary["actual_ratio"] == "31 : 99 : 100"
        assert summary["total"] == "230 g"
        assert [row["actual"] for row in summary["rows"]] == ["31 g", "100 g", "99 g"]

    def test_the_raw_readings_are_kept(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX)
        log = json.loads(session.scale_log())
        assert log["empty_g"] == EMPTY
        assert log["readings"] == {
            "jar_on": EMPTY + 180.0,
            "after_discard": EMPTY + 30.0,
            "after_water": EMPTY + 130.0,
        }
        assert log["planned"]["keep_g"] == 30.0 and log["actual"]["water_g"] == 100.0


class TestClearingTheScale:
    def test_a_drifted_empty_scale_is_zeroed(self):
        rig = Rig()
        rig.scale.zero = -4.0                      # reads 4 g with nothing on it
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        assert rig.tares == 1 and session.log["tares"] == 1

    def test_a_scale_left_tared_under_something_now_gone_is_zeroed(self):
        rig = Rig()
        rig.scale.zero = 518.0                     # reads -518 g
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        assert rig.tares == 1

    def test_within_two_grams_is_left_alone(self):
        rig = Rig()
        rig.scale.zero = -2.0
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        assert rig.tares == 0

    def test_something_still_on_it_is_not_tared_away(self):
        rig = Rig()
        rig.scale.put(EMPTY + 180.0)               # the jar is already on
        session = rig.session()
        rig.run(8.0)
        assert session.step is Step.CLEAR and rig.tares == 0
        assert session.view(grams)["note"] == "Something is still on it. If it is the jar, press the scale twice."
        rig.scale.lift()
        rig.until(session, Step.JAR_ON)

    def test_the_scale_is_not_asked_to_zero_over_and_over(self):
        rig = Rig()
        rig.scale.zero = -4.0
        session = rig.session()
        rig.scale.tare = lambda: None              # a scale that will not listen
        rig.run(11.0)                              # the card's 3 s, then 8 s of it
        assert session.step is Step.CLEAR
        assert session.log["tares"] == 3           # every 3 s, not every reading


class TestTheJar:
    def test_contents_are_the_reading_less_the_jar(self):
        rig = Rig()
        session = rig.session(empty=300.0)
        rig.until(session, Step.JAR_ON)
        rig.scale.put(300.0 + 95.0)
        rig.until(session, Step.DISCARD)
        assert session.view(grams)["sub"] == "95 g in the jar"
        assert session.log["readings"]["jar_on"] == 395.0

    def test_something_lighter_than_the_jar_is_questioned(self):
        rig = Rig()
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        rig.scale.put(250.0)
        rig.run(4.0)
        assert session.step is Step.JAR_ON
        assert "lighter than Old Rye weighs empty" in session.view(grams)["note"]


class TestDiscarding:
    def test_too_much_taken_out_is_offered_not_assumed(self):
        rig = Rig()
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        rig.scale.put(EMPTY + 180.0)
        rig.until(session, Step.DISCARD)
        rig.scale.put(EMPTY + 22.0)
        rig.run(4.0)
        assert session.step is Step.DISCARD
        view = session.view(grams)
        assert view["note"] == "Under by 8 g. Scrape some back off the spatula, or carry on with what is there."
        assert view["buttons"] == [{"id": "accept", "label": "Carry on with 22 g"}]
        assert view["gauge"]["zone"] == "over"
        session.press("accept")
        assert session.step is Step.WATER and session.starter_g == 22.0
        assert session.chime == 0                  # nothing was hit

    def test_a_jar_already_at_the_keep_amount_moves_straight_on(self):
        rig = Rig()
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        rig.scale.put(EMPTY + 29.0)
        rig.until(session, Step.WATER)
        assert session.starter_g == 29.0

    def test_the_gauge_fills_as_starter_comes_out(self):
        rig = Rig()
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        rig.scale.put(EMPTY + 180.0)
        rig.until(session, Step.DISCARD)
        assert session.view(grams)["gauge"] == {"fraction": 0.0, "zone": "under", "near": False}
        rig.scale.put(EMPTY + 105.0)
        rig.run(1.0)
        assert session.view(grams)["gauge"]["fraction"] == 0.5


class TestPouring:
    def test_overshoot_is_warned_recorded_and_moved_past(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(112.0, over=3.0)
        rig.run(3.4)
        view = session.view(grams)
        assert view["gauge"]["zone"] == "over" and view["note"] == "Over by 12 g."
        rig.until(session, Step.MIX)
        assert session.water_g == 112.0 and session.water_over
        assert session.chime == 1                  # the discard chimed; this did not

    def test_the_flour_can_follow_the_water(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(112.0, over=2.0)
        rig.until(session, Step.MIX)
        session.press("done")
        rig.until(session, Step.FLOUR)
        view = session.view(grams)
        assert view["note"] == "The water went over. Scale the flour to keep the ratio?"
        assert [b["label"] for b in view["buttons"]] == ["Scale flour to 112 g", "Keep 100 g"]
        session.press("scale_flour")
        assert session.view(grams)["big_label"] == "of 112 g"
        rig.scale.add(112.0, over=3.0)
        rig.until(session, Step.STIR)
        session.press("done")
        summary = session.view(grams)["summary"]
        assert summary["actual_ratio"] == "30 : 112 : 112" and summary["scaled"]

    def test_or_the_flour_can_stay_as_planned(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(112.0, over=2.0)
        rig.until(session, Step.MIX)
        session.press("done")
        rig.until(session, Step.FLOUR)
        session.press("keep_flour")
        assert session.actions() == []
        rig.scale.add(100.0, over=3.0)
        rig.until(session, Step.STIR)
        session.press("done")
        assert session.flour_g == [100.0]

    def test_more_than_one_flour_goes_in_one_after_another(self):
        rig = Rig()
        plan = Plan(30.0, 100.0, (FlourPlan("whole rye", 70.0), FlourPlan("bread flour", 30.0)))
        session = rig.session(plan)
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX)
        session.press("done")
        rig.until(session, Step.FLOUR)
        view = session.view(grams)
        assert view["name"] == "Flour 1 of 2" and "whole rye" in view["lead"]
        rig.scale.add(70.0, over=2.0)
        rig.run(5.4)                               # poured, still, then held two seconds
        assert session.step is Step.FLOUR and session.flour_index == 1
        rig.until(session, Step.FLOUR)
        view = session.view(grams)
        assert view["name"] == "Flour 2 of 2" and "bread flour" in view["lead"]
        assert view["big"] == "0 g"
        rig.scale.add(31.0, over=2.0)
        rig.until(session, Step.STIR)
        session.press("done")
        assert session.flour_g == [70.0, 31.0]
        assert session.flour_names() == "whole rye + bread flour"
        assert session.view(grams)["summary"]["actual_ratio"] == "30 : 101 : 100"

    def test_the_spoon_left_in_while_mixing_is_not_flour(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX)
        rig.scale.add(25.0)                        # spoon in
        rig.run(3.0)
        rig.scale.add(-27.0)                       # spoon out, with 2 g stuck to it
        rig.run(2.0)
        session.press("done")
        rig.run(1.5)
        assert session.view(grams)["big"] == "0 g"


class TestInterruptions:
    def test_lifting_the_jar_mid_pour_pauses_and_putting_it_back_resumes(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(50.0, over=2.0)
        rig.run(4.0)
        rig.scale.lift()
        rig.run(3.0)
        view = session.view(grams)
        assert view["paused"] and view["note"] == "Jar lifted. Put it back to carry on."
        assert view["big"] == "\u2014" and view["gauge"] is None  # not "-443 g"
        assert session.step is Step.WATER
        rig.scale.put(EMPTY + 30.0 + 50.0)
        rig.run(2.0)
        view = session.view(grams)
        assert not view["paused"] and view["big"] == "50 g"
        rig.scale.add(50.0, over=2.0)
        rig.until(session, Step.MIX)
        assert session.water_g == 100.0

    def test_the_scale_sleeping_mid_flow_resumes_where_it_was(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(40.0, over=2.0)
        rig.run(4.0)

        rig.scale.sleep()                          # five idle minutes
        rig.hub.node_state("scale_off")
        rig.t += 400
        assert rig.hub.live().link != scale_live.LIVE
        assert session.step is Step.WATER

        rig.hub.node_state("connecting")
        rig.scale.wake()                           # zeroes itself, jar and all
        rig.hub.node_state("ready")
        rig.run(3.0)
        assert rig.scale.read() == (0.0, False) or rig.scale.read()[0] == 0.0
        view = session.view(grams)
        assert view["big"] == "40 g" and not view["paused"]

        rig.scale.add(60.0, over=2.0)
        rig.until(session, Step.MIX)
        assert session.water_g == 100.0
        assert json.loads(session.scale_log())["rezeroed"] == [EMPTY + 70.0]

    def test_a_dropped_link_with_the_scale_still_on_is_not_a_restart(self):
        # Seen at the counter: three seconds of Bluetooth silence mid-pour,
        # the node reconnects, and the scale never switched off or zeroed.
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(40.0, over=2.0)
        rig.run(4.0)

        rig.hub.node_state("scale_off")
        rig.scale.add(6.0, over=1.0)               # still pouring, still on
        rig.t += 4
        rig.hub.node_state("connecting")
        rig.hub.node_state("ready")
        rig.run(3.0)
        view = session.view(grams)
        assert view["big"] == "46 g" and not view["paused"]
        assert "rezeroed" not in json.loads(session.scale_log())

    def test_a_hiccup_in_the_readings_is_not_mistaken_for_a_restart(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(40.0, over=1.0)
        rig.run(3.0)
        rig.t += 5                                 # the bridge stalls; scale stays on
        rig.scale.add(30.0, over=1.0)
        rig.run(3.0)
        assert session.view(grams)["big"] == "70 g"

    def test_nothing_happens_without_readings(self):
        rig = Rig()
        session = rig.session()
        rig.scale.sleep()
        rig.run(20.0)
        assert session.step is Step.CLEAR
        assert session.view(grams)["big"] is None

    def test_a_button_that_is_not_on_offer_is_refused(self):
        rig = Rig()
        session = rig.session()
        for action in ("done", "accept", "scale_flour", "save", "nonsense"):
            with pytest.raises(station.StationError):
                session.press(action)


# --- the migration ------------------------------------------------------------


def test_the_feeding_station_migration_loses_no_feeding_either_way(tmp_path):
    """Adding a column must never rebuild `jar` or `feeding`.

    SQLite rebuilds a table to add a constraint to it, the rebuild drops the
    old table, and with foreign keys on (as the app runs) dropping `jar`
    cascades through every feeding it owns. The first draft of this
    migration did exactly that. This takes a notebook with a jar and its
    feedings up through the migration and back down, with foreign keys
    enforced, and counts them.
    """
    import os
    import sqlite3
    import subprocess

    from app.config import PROJECT_ROOT

    env = {**os.environ, "ZAKVASKA_DATA_DIR": str(tmp_path)}

    def alembic(*args: str) -> None:
        done = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=PROJECT_ROOT, env=env, capture_output=True, text=True,
        )
        assert done.returncode == 0, done.stderr

    def feedings() -> int:
        with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
            return conn.execute("SELECT count(*) FROM feeding").fetchone()[0]

    alembic("upgrade", "e52b8d1f03a7")  # the schema as 1.4.0 left it
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO jar (id, name, origin, state, feed_interval_room_h,"
            " feed_interval_fridge_h, is_control, archived, created_at)"
            " VALUES (1, 'Old Rye', 'PURCHASED', 'ACTIVE', 12, 168, 0, 0, '2026-11-01 09:00:00')"
        )
        for hour in (8, 20):
            conn.execute(
                "INSERT INTO feeding (jar_id, fed_at, starter_g, flour_g, water_g, created_at)"
                f" VALUES (1, '2026-11-30 {hour:02d}:00:00', 30, 100, 100, '2026-11-30 {hour:02d}:00:05')"
            )
    assert feedings() == 2

    alembic("upgrade", "6701e9a68e4f")
    assert feedings() == 2
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        assert conn.execute("SELECT DISTINCT source FROM feeding").fetchall() == [("manual",)]
        assert conn.execute("SELECT count(*) FROM jar_type").fetchone()[0] == 2

    alembic("downgrade", "e52b8d1f03a7")
    assert feedings() == 2


# --- the scale as a button ------------------------------------------------------


def press_scale(rig: Rig, grams: float = 300.0, *, down: float = 0.4, gap: float = 0.6) -> None:
    """One press of a hand on the scale: down, and off again."""
    rig.scale.add(grams, over=0.1)
    rig.run(down)
    rig.scale.add(-grams, over=0.1)
    rig.run(gap)


def feed_up_to_mix(rig: Rig, session: station.Session) -> None:
    feed_up_to_water(rig, session)
    rig.scale.add(100.0, over=2.0)
    rig.until(session, Step.MIX)
    rig.run(1.4)  # left alone for a moment: the weight at rest


def feed_up_to_stir(rig: Rig, session: station.Session) -> None:
    feed_up_to_mix(rig, session)
    session.press("done")
    rig.run(1.5)
    rig.scale.add(100.0, over=2.0)
    rig.until(session, Step.STIR)
    rig.run(1.4)


class TestPressingTheScaleTwice:
    def test_it_is_done_at_the_mix(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        assert session.view(grams)["knock"] == "Hands full? Press the scale twice."
        press_scale(rig)
        assert session.step is Step.MIX            # one press is not it
        press_scale(rig)
        assert session.step is Step.FLOUR
        assert session.view(grams)["knocks"] == 1
        assert session.view(grams)["knock"] is None  # nothing to press at a pour

    def test_the_flour_is_stirred_in_before_the_feed_is_done(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_stir(rig, session)
        view = session.view(grams)
        assert (view["name"], view["number"], view["of"]) == ("Stir", 7, 8)
        assert session.actions() == ["done"]
        press_scale(rig)
        press_scale(rig)
        assert session.step is Step.SUMMARY and not session.save_asked

    def test_twice_more_asks_for_the_save_and_it_is_written_down(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_stir(rig, session)
        session.press("done")
        rig.run(1.4)
        press_scale(rig)
        press_scale(rig)
        assert session.step is Step.SUMMARY and session.save_asked
        assert json.loads(session.scale_log())["knocks"] == ["save"]

    def test_four_presses_in_a_row_do_not_run_on_into_the_save(self):
        # The second pair lands before the scale has come to rest at the new
        # card, so it counts for nothing: each card wants its own pause.
        rig = Rig()
        session = rig.session()
        feed_up_to_stir(rig, session)
        for _ in range(4):
            press_scale(rig, gap=0.4)
        assert session.step is Step.SUMMARY and not session.save_asked

    def test_a_spoon_at_work_is_not_a_press(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        rig.scale.wobble_g = 6.0
        for _ in range(3):                          # in, stirred, out, three times
            rig.scale.add(25.0, over=0.3)
            rig.run(3.0)
            rig.scale.add(-25.0, over=0.3)
            rig.run(1.0)
        assert session.step is Step.MIX and session.knocks == 0

    def test_two_light_nudges_are_not_presses(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        press_scale(rig, 15.0)
        press_scale(rig, 15.0)
        assert session.step is Step.MIX

    def test_leaning_on_it_is_not_a_press(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        press_scale(rig, down=2.5)
        press_scale(rig, down=2.5)
        assert session.step is Step.MIX

    def test_two_presses_far_apart_are_not_a_pair(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        press_scale(rig, gap=4.0)
        press_scale(rig, gap=4.0)
        assert session.step is Step.MIX

    def test_lifting_the_jar_and_putting_it_back_is_not_a_press(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        for _ in range(2):
            load = rig.scale.load
            rig.scale.lift()
            rig.run(0.6)
            rig.scale.put(load, over=0.1)
            rig.run(0.6)
        assert session.step is Step.MIX

    def test_a_press_during_a_pour_presses_nothing(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.run(1.4)
        press_scale(rig)
        press_scale(rig)
        assert session.step is Step.WATER and session.knocks == 0


class TestTheCallToMix:
    def test_each_mix_calls_once_as_it_comes_up(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        assert session.view(grams)["calls"] == 1
        session.press("done")
        rig.run(1.5)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.STIR)
        assert session.calls == 2

    def test_a_jar_left_sitting_is_called_for_again(self):
        rig = Rig(auto_off_s=0)
        session = rig.session()
        feed_up_to_stir(rig, session)
        rig.run(station.CALL_EVERY_S * 2 + 2)
        assert session.step is Step.STIR and session.calls == 4

    def test_a_jar_being_stirred_or_lifted_is_not(self):
        rig = Rig(auto_off_s=0)
        session = rig.session()
        feed_up_to_stir(rig, session)
        rig.scale.wobble_g = 6.0
        for _ in range(12):                         # a spoon in and out for 48 s
            rig.scale.add(25.0, over=1.9)
            rig.run(2.0)
            rig.scale.add(-25.0, over=1.9)
            rig.run(2.0)
        assert session.calls == 2
        rig.scale.lift()                            # ...and stirred in the hand
        rig.run(station.CALL_EVERY_S + 5)
        assert session.calls == 2


def readings(rig: Rig, over: list[float], *, every: float = 0.18) -> None:
    """Readings straight into the hub, `over` what is resting on the scale:
    what the real one sends, which the simulator is too tidy to."""
    base = rig.scale.read()[0]
    for extra in over:
        rig.t += every
        rig.hub.publish(base + extra, False)


class TestQuickTaps:
    def test_two_taps_as_fast_as_a_hand_does_them(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [95, 0, 105, 0])
        assert session.step is Step.FLOUR

    def test_two_that_run_together_on_a_scale_slow_to_let_go(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [20, 100, 45, 110, 30, 0])
        assert session.step is Step.FLOUR

    def test_one_tap_dying_away_is_one_tap(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [100, 45, 20, 8, 0, 0, 0])
        assert session.step is Step.MIX

    def test_the_taps_the_real_scale_showed(self):
        # 845 g at rest; from the trace of 2026-12-01.
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [80, 0, 69, 0], every=0.4)
        assert session.step is Step.FLOUR

    def test_a_scale_that_swings_under_its_rest_as_the_hand_comes_off(self):
        # Load cells overshoot: the reading dips under the rest for a frame
        # or two after each tap. That is not the jar lifted.
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [70, -22, 0, 65, -18, 0])
        assert session.step is Step.FLOUR

    def test_a_dip_that_lasts_is_the_jar_lifted(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [70, -300, -300, -300, -300, -300, 0, 70, 0])
        assert session.step is Step.MIX

    def test_taps_the_scale_only_half_caught(self):
        # Five readings a second: a quick tap often shows as one reading on
        # its way up or down, well under what a firm one peaks at.
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [28, 0, 0, 31, 0])
        assert session.step is Step.FLOUR

    def test_every_press_is_written_on_the_feeding(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [20, 0])                      # a nudge
        readings(rig, [95, 0, 105, 0])              # the pair
        lines = session.log["presses"]
        assert [line["as"] for line in lines] == ["light", "press", "press"]
        assert all(line["step"] == "mix" for line in lines)
        assert lines[1]["h"] == 95.0 and lines[2]["n"] == 2
        assert json.loads(session.scale_log())["presses"] == lines


class TestAPressWhereTooMuchCameOut:
    def test_pressing_twice_carries_on_with_what_is_left(self):
        rig = Rig()
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        rig.scale.put(EMPTY + 180.0)
        rig.until(session, Step.DISCARD)
        rig.scale.lift()
        rig.run(2.0)
        rig.scale.put(EMPTY + 21.0)                  # 9 g too much taken out
        rig.run(2.0)
        view = session.view(grams)
        assert view["note"].startswith("Under by 9 g. Scrape some back")
        assert view["buttons"][0]["id"] == "accept"
        assert view["knock"] == "Or press the scale twice to carry on with this amount."
        press_scale(rig)
        press_scale(rig)
        assert session.step is Step.WATER and session.starter_g == 21.0
        assert session.log["knocks"] == ["accept"]

    def test_scraping_some_back_on_target_still_moves_on_by_itself(self):
        rig = Rig()
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        rig.scale.put(EMPTY + 180.0)
        rig.until(session, Step.DISCARD)
        rig.scale.lift()
        rig.run(2.0)
        rig.scale.put(EMPTY + 21.0)
        rig.run(2.0)
        rig.scale.add(9.0, over=0.4)                 # back off the spatula
        rig.until(session, Step.WATER)
        assert session.starter_g == 30.0



class TestReadingsThatArriveTogether:
    def test_each_is_kept_at_the_moment_it_was_taken(self):
        hub = Hub(clock=lambda: 50.0)
        assert hub.publish(800.0, False, ago=0.36) is not None
        assert hub.publish(895.0, False, ago=0.18) is not None    # the tap, mid-post
        assert hub.publish(801.0, False, ago=0.0) is not None
        assert [r[1] for r in hub.trace(5)] == [800.0, 895.0, 801.0]
        assert [r[0] for r in hub.trace(5)] == [0.36, 0.18, 0.0]

    def test_a_flood_is_still_dropped(self):
        hub = Hub(clock=lambda: 50.0)
        hub.publish(800.0, False)
        assert hub.publish(801.0, False) is None


# --- seen from across the counter: the card, the step, the tick ---------------


def at_banner(rig: Rig, session: station.Session, step: Step) -> None:
    rig.until(session, step, phase=Phase.BANNER)


class TestTheUpNextCard:
    def test_a_feed_opens_on_the_first_steps_card(self):
        rig = Rig()
        session = rig.session()
        view = session.view(grams)
        assert view["step"] == "clear" and view["phase"] == "banner"
        assert view["banners"] == 1 and view["banner"]["name"] == "Clear the scale"

    def test_the_card_stays_its_time_even_on_a_still_scale(self):
        rig = Rig()
        rig.scale.put(EMPTY + 180.0)
        session = rig.session()
        rig.scale.lift()
        rig.run(2.8)                       # empty and still long before 3 s
        assert session.phase is Phase.BANNER
        rig.run(0.6)
        assert session.phase is Phase.MEASURE

    def test_then_waits_for_the_scale_to_be_still(self):
        rig = Rig()
        session = rig.session()
        rig.until(session, Step.JAR_ON)
        rig.scale.put(EMPTY + 180.0, over=0.4)
        rig.until(session, Step.DISCARD, phase=Phase.BANNER)
        assert session.view(grams)["banner"] == {
            "name": "Discard", "amount": "keep 30 g", "lead": "Take starter out until 30 g is left.",
            "say": "Next, Discard, keeping 30 grams.", "art": "discard", "part": None, "opening": None,
        }
        rig.run(2.0)
        rig.scale.put(EMPTY + 120.0, over=4.0)   # the jar in a hand, spooning, past 3 s
        rig.run(3.0)
        assert session.phase is Phase.BANNER     # time is up, but it is moving
        rig.run(2.5)
        assert session.phase is Phase.MEASURE    # still now

    def test_nothing_is_judged_while_the_card_is_up(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX, phase=Phase.DONE)
        rig.scale.add(10.0)                      # whatever happens under the tick
        at_banner(rig, session, Step.MIX)
        assert session.actions() == []           # the card is the button, not Done
        rig.until(session, Step.MIX)
        assert session.actions() == ["done"]

    def test_a_tap_on_the_card_goes_straight_on(self):
        rig = Rig()
        session = rig.session()
        session.press("next")
        assert session.phase is Phase.MEASURE and session.banners == 1
        session.press("next")                    # a second tap does nothing
        assert session.phase is Phase.MEASURE

    def test_a_card_moves_on_without_a_new_reading(self):
        """A still scale may say nothing new: the page watching is enough."""
        rig = Rig()
        session = rig.session()
        rig.scale.lift()
        rig.run(1.0)
        rig.t += 5.0                             # no readings, but time passes
        rig.hub.publish(0.0, True)
        rig.t += 0.1
        session.view(grams)
        assert session.phase is Phase.MEASURE

    def test_the_cards_time_is_a_setting_within_limits(self):
        hub = Hub(clock=lambda: 0.0)
        plan = Plan(30.0, 100.0, (FlourPlan("whole rye", 100.0),))
        make = lambda s: station.Session(jar_id=1, jar_name="J", empty_g=EMPTY, plan=plan, hub=hub, banner_s=s)
        assert make(5.0).banner_s == 5.0
        assert make(0.5).banner_s == station.BANNER_MIN_S
        assert make(60.0).banner_s == station.BANNER_MAX_S

    def test_each_step_of_a_feed_has_its_card_and_says_it(self):
        rig = Rig()
        plan = Plan(30.0, 50.0, (FlourPlan("whole rye", 40.0), FlourPlan("bread flour", 10.0)))
        session = rig.session(plan)
        said = []
        def card():
            view = session.view(grams)
            said.append((view["step"], view["banner"]["say"]))
        card()
        rig.until(session, Step.JAR_ON, phase=Phase.BANNER); card()
        rig.scale.put(EMPTY + 30.0)
        rig.until(session, Step.WATER, phase=Phase.BANNER); card()
        rig.scale.add(50.0)
        rig.until(session, Step.MIX, phase=Phase.BANNER); card()
        rig.until(session, Step.MIX)
        session.press("done")
        at_banner(rig, session, Step.FLOUR); card()
        rig.until(session, Step.FLOUR)
        rig.scale.add(40.0)
        rig.until(session, Step.FLOUR, phase=Phase.DONE)
        at_banner(rig, session, Step.FLOUR); card()
        assert session.view(grams)["banner"]["part"] == "flour 2 of 2"
        rig.until(session, Step.FLOUR)
        rig.scale.add(10.0)
        at_banner(rig, session, Step.STIR); card()
        assert said == [
            ("clear", "Next, Clear the scale. Take everything off. It zeroes itself."),
            ("jar_on", "Next, Jar on. Put Old Rye on the scale, base on, cover off."),
            ("water", "Next, Water: 50 grams."),
            ("mix", "Next, Mix. Dissolve the starter into the water."),
            ("flour", "Next, Whole rye: 40 grams."),
            ("flour", "Next, Bread flour: 10 grams."),
            ("stir", "Next, Stir. Mix the flour in until none of it is dry."),
        ]
        # The discard was already at what is kept: it went by on its own
        # card and tick, never skipped.
        assert session.banners == 8


class TestTheTick:
    def test_on_target_and_still_is_ticked_then_the_next_card(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        dones = session.dones
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX, phase=Phase.DONE)
        assert session.dones == dones + 1
        view = session.view(grams)
        assert view["finished"]["name"] == "Water" and view["finished"]["amount"] == "100 g"
        assert view["finished"]["zone"] == "on" and view["finished"]["words"] == "On target"
        assert view["finished"]["colour"] == station.words.COLOURS["water"]
        started = rig.t
        at_banner(rig, session, Step.MIX)
        assert 0.8 <= rig.t - started <= 1.4     # up about a second
        assert session.view(grams)["finished"] is None

    def test_overshoot_is_ticked_as_over(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(108.0, over=2.0)
        rig.run(2.4)
        assert session.view(grams)["gauge"]["zone"] == "over"
        rig.until(session, Step.MIX, phase=Phase.DONE)
        finished = session.view(grams)["finished"]
        assert finished["zone"] == "over" and finished["words"] == "Over by 8 g"

    def test_a_tap_on_the_tick_goes_to_the_next_card(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX, phase=Phase.DONE)
        banners = session.banners
        session.press("next")
        assert session.phase is Phase.BANNER and session.banners == banners + 1

    def test_mixing_is_not_ticked_it_goes_to_the_flours_card(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX)
        dones = session.dones
        session.press("done")
        assert session.step is Step.FLOUR and session.phase is Phase.BANNER
        assert session.dones == dones

    def test_the_last_stir_goes_straight_to_the_summary(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX)
        session.press("done")
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.STIR)
        session.press("done")
        assert session.step is Step.SUMMARY and session.phase is Phase.MEASURE


class TestTheMeasuringView:
    def test_the_band_is_the_ingredient_and_what_is_left_is_big(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(91.0, over=1.0)
        rig.run(2.0)
        view = session.view(grams)
        assert view["look"]["name"] == "Water"
        assert view["togo"] == "+9 g to go"
        assert view["gauge"]["near"] is True     # 91 of 100: the tone hurries

    def test_far_from_the_target_is_not_near(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(50.0, over=1.0)
        rig.run(2.0)
        assert session.view(grams)["gauge"]["near"] is False


class TestColours:
    def test_each_kind_has_its_own(self):
        kinds = [station.kind_of("Water", "water"), station.kind_of("whole rye"),
                 station.kind_of("Bread flour", "flour"), station.kind_of("Whole wheat flour", "flour"),
                 station.kind_of("Starter", "levain"), station.kind_of("Salt", "salt")]
        assert kinds == ["water", "rye", "wheat", "wholewheat", "starter", "salt"]
        colours = [station.words.COLOURS[k] for k in kinds]
        assert len(set(colours)) == len(colours)

    def test_a_supplies_colour_wins(self):
        assert station.look_of("Rye", "rye", "#AA0000")["colour"] == "#aa0000"
        assert station.look_of("Rye", "rye", "red")["colour"] == station.words.COLOURS["rye"]

    def test_the_text_on_it_reads(self):
        assert station.ink_for("#e0a91f") == "#1d1610"     # dark on gold
        assert station.ink_for(station.words.COLOURS["rye"]) == "#ffffff"
        assert station.ink_for(station.words.COLOURS["water"]) == "#ffffff"

    def test_the_flours_own_colour_is_used_by_its_ingredient(self):
        rig = Rig()
        plan = Plan(30.0, 100.0, (FlourPlan("whole rye", 100.0, station.Expected(7, "Whole rye")),))
        session = station.Session(jar_id=1, jar_name="Old Rye", empty_g=EMPTY, plan=plan,
                                  hub=rig.hub, colours={7: "#123456"})
        session.step = Step.FLOUR
        assert session.view(grams)["look"]["colour"] == "#123456"


class TestSayingIt:
    def test_weights_are_said_in_words(self):
        assert station.say_weight("50 g") == "50 grams"
        assert station.say_weight("1 g") == "1 gram"
        assert station.say_weight("1 lb 2 oz") == "1 pound 2 ounces"
        assert station.say_weight("1.8 oz") == "1.8 ounces"


class TestFlourStraightAfterTheMix:
    def test_flour_poured_while_its_card_is_up_is_counted(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX)
        rig.run(1.4)                             # at rest after mixing
        session.press("done")
        rig.scale.add(100.0, over=2.0)           # no pause: the card is still up
        rig.until(session, Step.STIR)
        assert session.flour_g == [100.0]

    def test_the_spoon_taken_out_under_the_card_is_not_flour(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX)
        rig.scale.add(25.0)                      # the spoon left in
        rig.run(2.0)
        session.press("done")
        rig.scale.add(-27.0)                     # out, with 2 g of starter on it
        rig.run(2.0)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.STIR)
        assert session.flour_g == [100.0]

    def test_a_jar_lifted_under_the_card_does_not_move_the_start(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.MIX)
        rig.run(1.4)
        session.press("done")
        rig.scale.lift()
        rig.run(2.0)
        rig.scale.put(EMPTY + 130.0, over=0.4)
        rig.run(2.0)
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.STIR)
        assert session.flour_g == [100.0]


class TestWhichWayByWeight:
    @pytest.mark.parametrize(
        "g, way",
        [
            (EMPTY, station.CLEAN),            # exactly empty
            (EMPTY + 8.0, station.CLEAN),      # a smear left in: still empty
            (EMPTY - 6.0, station.CLEAN),      # the scale or the jar a little off
            (EMPTY + 8.5, station.SAME),       # starter in it
            (EMPTY + 250.0, station.SAME),
            (EMPTY - 26.0, station.CLEAN),     # weighed with its lid, on without it
            (EMPTY - 40.0, station.CLEAN),
            (EMPTY - 40.5, None),              # lighter than the jar itself: not it
        ],
    )
    def test_against_the_jars_empty_weight(self, g, way):
        assert station.judge(EMPTY, g) == way


# --- 2026-12-08: steps that moved on with nothing added ---------------------


class TestTheFlourCountsFromTheJarOnTheScale:
    """Three real feeds saved the whole jar as flour: the jar was lifted off
    to be stirred, sat at rest off the scale, and that zero became where
    the flour was counted from."""

    def test_a_jar_lifted_off_at_the_mix_is_not_the_flour_base(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        jar = rig.scale.load
        rig.scale.lift()           # off the scale to stir, and at rest there
        rig.run(3.0)
        session.press("done")      # pressed with the jar still in a hand
        rig.run(1.0)
        rig.scale.put(jar)
        rig.until(session, Step.FLOUR)
        rig.run(6.0)               # nothing added: nothing happens
        assert session.step is Step.FLOUR and session.flour_g == []
        rig.scale.add(100.0, over=2.0)
        rig.until(session, Step.STIR)
        assert session.flour_g == [pytest.approx(100.0, abs=0.5)]


class TestAHandOnTheScale:
    def test_far_over_waits_for_the_button(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(160.0, over=0.3)    # a hand pressing on the jar, held
        rig.run(8.0)
        assert session.step is Step.WATER
        view = session.view(grams)
        assert view["note"].startswith("Over by 60 g.")
        assert [b["id"] for b in view["buttons"]] == ["accept_over"]
        rig.scale.add(-160.0, over=0.3)   # the hand comes off
        rig.run(3.0)
        assert session.step is Step.WATER and session.water_g is None

    def test_a_real_overpour_goes_on_with_the_button(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(150.0, over=2.0)
        rig.run(4.0)
        session.press("accept_over")
        assert session.water_g == pytest.approx(150.0, abs=0.5)
        assert session.log["accepted_over"] == ["water"]

    def test_a_weight_that_wanders_does_not_hold(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(100.0, over=0.3)
        for _ in range(6):                 # never still for two seconds
            rig.run(1.2)
            rig.scale.add(3.0 if _ % 2 == 0 else -3.0, over=0.1)
        assert session.step is Step.WATER


class TestTheStarterAgain:
    def test_back_to_the_discard_before_any_water(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        assert "redo_starter" in session.actions()
        session.press("redo_starter")
        assert session.step is Step.DISCARD and session.starter_g is None
        rig.scale.put(EMPTY + 28.5, over=1.0)  # a little more taken out
        rig.until(session, Step.WATER)
        assert session.starter_g == pytest.approx(28.5, abs=0.5)
        assert session.log["starter_redone"] == [pytest.approx(30.0, abs=0.5)]

    def test_not_once_water_is_in(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_water(rig, session)
        rig.scale.add(20.0, over=1.0)
        rig.run(2.0)
        assert "redo_starter" not in session.actions()


# --- 2026-12-13: a quicker pair, and a tare that breaks nothing ----------------


class TestTheSecondTapCountsAsItLands:
    """Scott, 2026-12-13: double tapping was slow to react."""

    def test_the_pair_is_answered_before_the_hand_comes_off(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [95, 0, 105])                 # the second, still down
        assert session.step is Step.FLOUR and session.knocks == 1

    def test_the_first_tap_is_answered_on_its_own(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [95, 0])
        view = session.view(grams)
        assert view["taps"] == 1 and view["knocks"] == 0 and session.step is Step.MIX

    def test_a_first_tap_still_has_to_come_back_off(self):
        # A jar put down, or a hand leaned on it, is never the first tap.
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [95, 100, 98, 100, 97, 99, 100, 98, 100, 99, 100, 98, 100])
        assert session.step is Step.MIX

    def test_one_tap_and_its_bounce_is_one_tap(self):
        # From 12-13: a firm press, then a little bounce of under 20 g.
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [287, 0, 19, 0, 0, 0])
        assert session.step is Step.MIX

    def test_two_seconds_apart_is_too_far(self):
        rig = Rig()
        session = rig.session()
        feed_up_to_mix(rig, session)
        readings(rig, [95, 0])
        rig.t += station.PRESS_GAP_S + 0.2
        readings(rig, [0, 105, 0])
        assert session.step is Step.MIX

    def test_the_pairs_of_12_13_still_count(self):
        # The second landed 0.2 to 1.5 s after the first came off.
        for between in (1, 4, 8):
            rig = Rig()
            session = rig.session()
            feed_up_to_mix(rig, session)
            readings(rig, [205, 0] + [0] * between + [94, 0])
            assert session.step is Step.FLOUR, between


def feed_up_to_flour(rig: Rig, session: station.Session) -> None:
    feed_up_to_mix(rig, session)
    session.press("done")
    rig.until(session, Step.FLOUR)


class TestATareInTheMiddle:
    """Scott, 2026-12-13: the tare button, pressed by mistake at the flour,
    and the feed stopped. The jar never left the scale."""

    def rig(self) -> tuple[Rig, station.Session]:
        rig = Rig()
        session = rig.session()
        rig.hub.on_tare(session.on_tare)
        return rig, session

    def test_the_flour_goes_on_from_where_it_was(self):
        rig, session = self.rig()
        feed_up_to_flour(rig, session)
        rig.scale.add(40.0, over=1.0)
        rig.run(2.0)
        rig.scale.tare()
        rig.hub.tared()
        rig.run(1.0)
        view = session.view(grams)
        assert session.step is Step.FLOUR and not session.paused
        assert view["big"] == "40 g"
        rig.scale.add(60.0, over=1.0)
        rig.until(session, Step.STIR)
        assert session.flour_g == [100.0]
        assert session.log["tared"] == [{"step": "flour", "g": EMPTY + 30.0 + 100.0 + 40.0}]

    def test_a_tare_with_a_thumb_on_the_scale_takes_the_weight_at_rest(self):
        rig, session = self.rig()
        feed_up_to_flour(rig, session)
        rig.scale.add(40.0, over=1.0)
        rig.run(2.0)
        rig.scale.add(150.0, over=0.1)               # pressing the button
        rig.run(0.4)
        rig.scale.tare()
        rig.hub.tared()
        rig.scale.add(-150.0, over=0.1)
        rig.run(2.0)
        assert session.view(grams)["big"] == "40 g"

    def test_and_the_jar_can_still_be_lifted(self):
        rig, session = self.rig()
        feed_up_to_flour(rig, session)
        rig.scale.tare()
        rig.hub.tared()
        rig.run(1.0)
        load = rig.scale.load
        rig.scale.lift()
        rig.run(1.0)
        assert session.paused
        rig.scale.put(load)
        rig.run(2.0)
        assert not session.paused and session.step is Step.FLOUR

    def test_a_tare_with_the_jar_off_moves_nothing(self):
        rig, session = self.rig()
        feed_up_to_flour(rig, session)
        load = rig.scale.load
        rig.scale.lift()
        rig.run(2.0)
        rig.scale.tare()                             # an empty scale, at zero already
        rig.hub.tared()
        rig.scale.put(load)
        rig.run(2.0)
        assert not session.paused and session.view(grams)["big"] == "0 g"

    def test_a_press_in_hand_is_void(self):
        rig, session = self.rig()
        feed_up_to_mix(rig, session)
        readings(rig, [95, 0])
        rig.scale.tare()
        rig.hub.tared()
        readings(rig, [-(EMPTY + 130.0) + 105])      # the old zero, plus a tap
        assert session.step is Step.MIX

    def test_the_hub_tells_whoever_listens(self):
        hub = Hub(clock=lambda: 5.0)
        heard: list[int] = []
        listener = lambda: heard.append(1)  # noqa: E731
        hub.on_tare(listener)
        hub.tared()
        hub.off_tare(listener)
        hub.tared()
        assert heard == [1]
