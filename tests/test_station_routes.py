"""The feeding station through the front door: pages, the live endpoint the
bridge posts to, the stream, and a whole feed saved to the notebook.

The simulated scale posts its readings to `/api/sensors/scale/live` exactly
as the bridge does, and obeys the commands that come back. The hub's clock
is swapped for one the test moves, so nothing here waits on real time.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools" / "counter-bridge"))
from scale_sim import SimScale  # noqa: E402

from app.models import Feeding, Jar, JarFeedFlour, JarType  # noqa: E402
from app.models.enums import JarOrigin  # noqa: E402
from app.services import jar_ident, scale_live, station  # noqa: E402
from app.services import jars as jar_service  # noqa: E402
from app.services import settings_store  # noqa: E402

EMPTY = 412.0


class Counter:
    """The scale on the counter, posting through the app as the bridge would."""

    def __init__(self, client) -> None:
        self.client = client
        self.t = 1000.0
        self.scale = SimScale()
        self.tares = 0
        scale_live.hub._clock = lambda: self.t
        jar_ident.reader._clock = lambda: self.t

    def run(self, seconds: float, dt: float = 0.2) -> None:
        for _ in range(round(seconds / dt)):
            self.t += dt
            self.scale.advance(dt)
            reading = self.scale.read()
            if reading is None:
                continue
            answer = self.client.post(
                "/api/sensors/scale/live", json={"g": reading[0], "stable": reading[1]}
            )
            assert answer.status_code == 200
            for command in answer.json()["commands"]:
                assert command == "tare"
                self.scale.tare()
                self.tares += 1

    def step(self) -> str:
        return self.client.get("/api/station/state").json()["session"]["step"]

    def until(self, step: str, limit: float = 30.0) -> None:
        waited = 0.0
        while self.step() != step:
            self.run(0.2)
            waited += 0.2
            assert waited < limit, f"still at {self.step()}"

    def press(self, action: str):
        return self.client.post("/station/press", data={"action": action})


@pytest.fixture(autouse=True)
def _fresh_station():
    import time

    station.cancel()
    scale_live.hub.reset()
    jar_ident.reader.reset()
    yield
    station.cancel()
    scale_live.hub.reset()
    scale_live.hub._clock = time.monotonic
    jar_ident.reader._clock = time.monotonic
    jar_ident.use(jar_ident.ByTag())
    jar_ident.reader.reset()


@pytest.fixture
def counter(client) -> Counter:
    return Counter(client)


@pytest.fixture
def jar(session) -> Jar:
    jar = jar_service.create_jar(
        session, name="Old Rye", origin=JarOrigin.PURCHASED, flour_type="whole rye"
    )
    jar.empty_g = EMPTY
    jar.feed_keep_g, jar.feed_water_g = 30.0, 100.0
    jar.feed_flours = [JarFeedFlour(position=0, flour_type="whole rye", grams=100.0)]
    session.commit()
    return jar


def feed(counter: Counter, jar: Jar, *, water: float = 100.0, flour: float = 100.0) -> None:
    """A whole feed, up to the summary."""
    assert counter.client.post(
        "/station/start", data={"jar_id": jar.id}, follow_redirects=False
    ).headers["location"] == "/station/feed"
    counter.until("jar_on")
    counter.scale.put(EMPTY + 180.0)
    counter.until("discard")
    counter.scale.lift()
    counter.run(2.0)
    counter.scale.put(EMPTY + 30.0)
    counter.until("water")
    counter.scale.add(water, over=2.0)
    counter.until("mix")
    assert counter.press("done").status_code == 200
    counter.run(1.5)
    counter.scale.add(flour, over=2.0)
    counter.until("summary")


class TestTheLiveEndpoint:
    def test_a_reading_is_taken_and_nothing_is_stored(self, client, session):
        answer = client.post("/api/sensors/scale/live", json={"g": 412.0, "stable": True})
        assert answer.status_code == 200 and answer.json() == {"ok": True, "commands": []}
        assert scale_live.hub.live().g == 412.0
        assert client.get("/api/sensors/scale/latest").json()["latest"] is None

    def test_the_nodes_state_is_taken(self, client):
        assert client.post("/api/sensors/scale/live", json={"state": "scanning"}).status_code == 200
        assert scale_live.hub.live().link == scale_live.ASLEEP
        client.post("/api/sensors/scale/live", json={"state": "connecting"})
        assert scale_live.hub.live().link == scale_live.CONNECTING

    def test_a_state_this_version_has_not_heard_of_is_not_an_error(self, client):
        assert client.post("/api/sensors/scale/live", json={"state": "charging"}).status_code == 200

    @pytest.mark.parametrize(
        "body", [{}, {"g": "12"}, {"g": True}, {"g": 1e9}, {"g": float("nan")}, [1], {"state": 3}]
    )
    def test_anything_else_is_refused(self, client, body):
        answer = client.post(
            "/api/sensors/scale/live",
            content=json.dumps(body),
            headers={"Content-Type": "application/json"},
        )
        assert answer.status_code == 422

    def test_a_tare_waits_for_the_bridges_next_reading(self, client):
        client.post("/api/sensors/scale/live", json={"g": 4.0, "stable": True})
        scale_live.hub.send("tare")
        answer = client.post("/api/sensors/scale/live", json={"g": 4.0, "stable": True})
        assert answer.json()["commands"] == ["tare"]


class TestTheStream:
    def test_it_sends_the_picture_as_server_sent_events(self, client, counter):
        counter.run(0.4)
        with client.stream("GET", "/station/stream?limit=1") as response:
            assert response.headers["content-type"].startswith("text/event-stream")
            body = "".join(response.iter_text())
        assert body.startswith("retry: 500\n\n")
        payload = json.loads(body.split("data: ", 1)[1])
        assert payload["scale"]["link"] == "live" and payload["scale"]["text"] == "0 g"
        assert payload["session"] is None

    def test_a_reading_older_than_two_seconds_is_not_shown(self, client, counter):
        counter.run(0.4)
        counter.t += 2.5
        scale = client.get("/api/station/state").json()["scale"]
        assert scale["link"] == "asleep" and "g" not in scale
        assert scale["title"] == "Scale asleep" and scale["help"] == "Tap it to wake it."

    def test_with_no_counter_node_it_says_so(self, client):
        assert client.get("/api/station/state").json()["scale"]["title"] == "No counter node"


class TestPickingTheJar:
    def test_every_jar_is_a_button_with_its_usual_feed(self, client, jar):
        page = client.get("/station").text
        assert "Old Rye" in page and "30 : 100 : 100 · whole rye" in page
        assert 'name="jar_id" value="%d"' % jar.id in page
        assert "jar 412 g empty" in page

    def test_a_jar_never_weighed_goes_to_be_weighed(self, client, session):
        bare = jar_service.create_jar(session, name="New", origin=JarOrigin.HOMEMADE)
        session.commit()
        page = client.get("/station").text
        assert "Not weighed empty yet" in page and f'href="/jars/{bare.id}/station"' in page
        answer = client.post("/station/start", data={"jar_id": bare.id}, follow_redirects=False)
        assert answer.headers["location"] == f"/jars/{bare.id}/station?weigh=1"
        assert station.current() is None

    def test_a_feed_under_way_is_gone_back_to(self, client, jar):
        client.post("/station/start", data={"jar_id": jar.id})
        assert client.get("/station", follow_redirects=False).headers["location"] == "/station/feed"

    def test_without_a_feed_the_flow_page_sends_you_to_pick(self, client):
        assert client.get("/station/feed", follow_redirects=False).headers["location"] == "/station"

    def test_the_jar_page_offers_it(self, client, jar):
        page = client.get(f"/jars/{jar.id}").text
        assert f'href="/jars/{jar.id}/station"' in page and "Feed on the scale" in page
        ways = client.get(f"/jars/{jar.id}/station").text
        assert 'name="mode" value="same"' in ways and 'name="mode" value="clean"' in ways


class TestTheFlowPage:
    def test_it_carries_every_card_and_the_first_picture(self, client, jar):
        client.post("/station/start", data={"jar_id": jar.id})
        page = client.get("/station/feed").text
        for step in ("clear", "jar_on", "discard", "water", "mix", "flour", "summary"):
            assert f'data-art="{step}"' in page
        assert page.count("<svg") >= 8
        assert "/static/js/station.js" in page and "/static/css/station.css" in page
        initial = json.loads(page.split('id="station-initial">', 1)[1].split("</script>", 1)[0])
        assert initial["session"]["step"] == "clear"
        assert initial["session"]["lead"] == "Take everything off. It zeroes itself."

    def test_the_tips_are_hints_and_can_be_put_away(self, client, session, jar):
        client.post("/station/start", data={"jar_id": jar.id})
        assert "Scrape the walls clean" in client.get("/station/feed").text
        client.post("/hints/station-scrape-walls/dismiss")
        assert "Scrape the walls clean" not in client.get("/station/feed").text

    def test_the_script_and_styles_are_served(self, client):
        assert "EventSource" in client.get("/static/js/station.js").text
        assert ".st-ring" in client.get("/static/css/station.css").text

    def test_the_chime_can_be_switched_off_and_stays_off(self, client, session, jar):
        client.post("/station/start", data={"jar_id": jar.id})
        assert 'data-chime="1"' in client.get("/station/feed").text
        assert client.post("/station/chime", data={"on": "0"}).json() == {"chime": False}
        assert 'data-chime="0"' in client.get("/station/feed").text


class TestAWholeFeed:
    def test_it_is_saved_with_what_was_weighed(self, client, session, counter, jar):
        feed(counter, jar, water=101.0, flour=99.0)
        view = client.get("/api/station/state").json()["session"]
        assert view["summary"]["actual_ratio"] == "30 : 99 : 101"
        assert session.scalars(select(Feeding)).all() == []        # not until Save

        answer = counter.press("save")
        assert answer.status_code == 200 and answer.json()["session"]["step"] == "saved"

        session.expire_all()
        feeding = session.scalars(select(Feeding)).one()
        assert (feeding.starter_g, feeding.flour_g, feeding.water_g) == (30.0, 99.0, 101.0)
        assert feeding.source == "scale" and feeding.flour_type == "whole rye"
        log = json.loads(feeding.scale_log)
        assert log["empty_g"] == EMPTY
        assert log["readings"]["after_water"] == EMPTY + 30.0 + 101.0
        assert log["planned"] == {
            "keep_g": 30.0, "water_g": 100.0, "flours": [{"name": "whole rye", "g": 100.0}]
        }

    def test_saving_twice_is_one_feeding(self, client, session, counter, jar):
        feed(counter, jar)
        assert counter.press("save").status_code == 200
        assert counter.press("save").status_code == 200
        assert len(session.scalars(select(Feeding)).all()) == 1

    def test_the_jars_clock_starts_again(self, client, session, counter, jar):
        feed(counter, jar)
        counter.press("save")
        page = client.get(f"/jars/{jar.id}").text
        assert "30 g" in page and "100 g" in page
        leave = client.post("/station/cancel", follow_redirects=False)
        assert leave.headers["location"] == f"/jars/{jar.id}"
        assert station.current() is None

    def test_cancelling_at_any_point_saves_nothing(self, client, session, counter, jar):
        feed(counter, jar)
        leave = client.post("/station/cancel", follow_redirects=False)
        assert leave.headers["location"] == "/station"
        assert session.scalars(select(Feeding)).all() == []
        assert counter.press("save").status_code == 409

    def test_a_drifted_scale_is_zeroed_through_the_bridge(self, client, counter, jar):
        counter.scale.zero = -5.0
        client.post("/station/start", data={"jar_id": jar.id})
        counter.until("jar_on")
        assert counter.tares == 1

    def test_weights_are_shown_in_the_readers_unit(self, client, session, counter, jar):
        settings_store.set_setting(session, "weight_unit", "us_weight")
        session.commit()
        client.post("/station/start", data={"jar_id": jar.id})
        counter.until("jar_on")
        counter.scale.put(EMPTY + 180.0)
        counter.until("discard")
        view = client.get("/api/station/state").json()["session"]
        assert view["big"].endswith("oz") and "oz" in view["lead"]

    def test_a_button_that_is_not_there_is_a_conflict_not_a_crash(self, client, jar):
        assert client.post("/station/press", data={"action": "done"}).status_code == 409
        client.post("/station/start", data={"jar_id": jar.id})
        assert client.post("/station/press", data={"action": "done"}).status_code == 409


class TestAJarsSettings:
    def test_the_usual_feed_and_the_jar_type_are_saved(self, client, session, jar):
        kind = JarType(name="40 oz wide-mouth")
        session.add(kind)
        session.commit()
        answer = client.post(
            f"/jars/{jar.id}/station",
            data={
                "jar_type_id": str(kind.id), "empty_g": "405",
                "feed_keep_g": "25", "feed_water_g": "90",
                "flour_type_0": "whole rye", "flour_g_0": "60",
                "flour_type_1": "bread flour", "flour_g_1": "30",
                "flour_type_2": "", "flour_g_2": "",
            },
            follow_redirects=False,
        )
        assert answer.status_code == 303
        session.expire_all()
        jar = session.get(Jar, jar.id)
        assert jar.jar_type.name == "40 oz wide-mouth" and jar.empty_weight_g == 405.0
        plan = station.plan_for(session, jar)
        assert (plan.keep_g, plan.water_g) == (25.0, 90.0)
        assert [(f.name, f.grams) for f in plan.flours] == [("whole rye", 60.0), ("bread flour", 30.0)]
        assert "25 : 90 : 90 · whole rye + bread flour" in client.get(f"/jars/{jar.id}/station").text

    def test_a_new_type_can_be_named_on_the_spot(self, client, session, jar):
        client.post(f"/jars/{jar.id}/station", data={"new_type": "32 oz straight"})
        session.expire_all()
        assert session.get(Jar, jar.id).jar_type.name == "32 oz straight"

    def test_blank_amounts_follow_the_last_feeding(self, client, session, jar):
        jar.feed_keep_g = jar.feed_water_g = None
        jar.feed_flours = []
        jar_service.log_feeding(
            session, jar, starter_g=15.0, flour_g=45.0, water_g=40.0, flour_type="dark rye"
        )
        session.commit()
        plan = station.plan_for(session, jar)
        assert (plan.keep_g, plan.water_g) == (15.0, 40.0)
        assert [(f.name, f.grams) for f in plan.flours] == [("dark rye", 45.0)]

    def test_a_jar_takes_its_types_weight_until_it_has_its_own(self, session, jar):
        kind = JarType(name="24 oz", empty_g=300.0)
        session.add(kind)
        session.flush()
        jar.jar_type_id, jar.empty_g = kind.id, None
        session.commit()
        assert session.get(Jar, jar.id).empty_weight_g == 300.0
        jar.empty_g = 296.0
        assert jar.empty_weight_g == 296.0

    def test_a_bad_amount_comes_back_with_what_was_typed(self, client, jar):
        answer = client.post(f"/jars/{jar.id}/station", data={"feed_keep_g": "lots"})
        assert answer.status_code == 400 and 'value="lots"' in answer.text

    def test_a_flour_amount_needs_a_name(self, client, jar):
        answer = client.post(f"/jars/{jar.id}/station", data={"flour_g_0": "50"})
        assert answer.status_code == 400 and "needs the flour" in answer.text


class TestWeighingAJarEmpty:
    def test_the_settled_reading_becomes_the_jars_weight(self, client, session, counter, jar):
        jar.empty_g = None
        session.commit()
        counter.scale.put(398.0)
        counter.run(3.0)
        answer = client.post(f"/jars/{jar.id}/station/weigh", follow_redirects=False)
        assert answer.status_code == 303
        session.expire_all()
        assert session.get(Jar, jar.id).empty_g == 398.0

    def test_the_first_jar_of_its_kind_sets_the_types_weight(self, client, session, counter, jar):
        kind = JarType(name="40 oz wide-mouth")
        session.add(kind)
        session.flush()
        jar.jar_type_id = kind.id
        session.commit()
        counter.scale.put(398.0)
        counter.run(3.0)
        client.post(f"/jars/{jar.id}/station/weigh")
        session.expire_all()
        assert session.get(JarType, kind.id).empty_g == 398.0

    def test_a_moving_weight_is_not_saved(self, client, session, counter, jar):
        counter.scale.put(398.0, over=5.0)
        counter.run(1.0)
        assert client.post(f"/jars/{jar.id}/station/weigh").status_code == 409
        session.expire_all()
        assert session.get(Jar, jar.id).empty_g == EMPTY

    def test_nor_is_an_empty_scale_or_a_sleeping_one(self, client, counter, jar):
        assert client.post(f"/jars/{jar.id}/station/weigh").status_code == 409
        counter.run(3.0)
        assert client.post(f"/jars/{jar.id}/station/weigh").status_code == 409


class TestIntoACleanJar:
    """The other way to feed: what is kept is spooned into a fresh jar."""

    def clean_feed(self, counter: Counter, jar: Jar, clean_jar: float = 405.0) -> None:
        answer = counter.client.post(
            "/station/start", data={"jar_id": jar.id, "mode": "clean"}, follow_redirects=False
        )
        assert answer.headers["location"] == "/station/feed"
        counter.until("jar_on")
        counter.scale.put(clean_jar)
        counter.until("starter")
        counter.scale.add(30.0, over=2.0)
        counter.until("water")
        counter.scale.add(100.0, over=2.0)
        counter.until("mix")
        counter.press("done")
        counter.run(1.5)
        counter.scale.add(100.0, over=2.0)
        counter.until("summary")

    def test_both_ways_are_offered_for_each_jar(self, client, jar):
        page = client.get("/station").text
        assert 'name="mode" value="same"' in page and 'name="mode" value="clean"' in page
        assert "Same jar" in page and "Clean jar" in page

    def test_the_whole_way_through_and_saved(self, client, session, counter, jar):
        self.clean_feed(counter, jar)
        view = client.get("/api/station/state").json()["session"]
        assert view["mode"] == "clean"
        assert view["summary"]["rows"][0] == {"what": "Starter in", "planned": "30 g", "actual": "30 g"}
        assert view["summary"]["actual_ratio"] == "30 : 100 : 100"
        assert view["summary"]["clean_jar"] == "405 g"

        assert counter.press("save").status_code == 200
        session.expire_all()
        feeding = session.scalars(select(Feeding)).one()
        assert (feeding.starter_g, feeding.flour_g, feeding.water_g) == (30.0, 100.0, 100.0)
        assert feeding.source == "scale" and feeding.fresh_jar
        log = json.loads(feeding.scale_log)
        assert log["mode"] == "clean" and log["empty_g"] == 405.0
        assert log["readings"] == {
            "clean_jar": 405.0, "after_starter": 435.0, "after_water": 535.0, "after_flour_1": 635.0,
        }

    def test_the_clean_jars_weight_becomes_the_jars(self, client, session, counter, jar):
        assert jar.empty_weight_g == EMPTY
        self.clean_feed(counter, jar, clean_jar=405.0)
        counter.press("save")
        session.expire_all()
        assert session.get(Jar, jar.id).empty_g == 405.0

    def test_cancelling_leaves_the_jars_weight_alone(self, client, session, counter, jar):
        self.clean_feed(counter, jar, clean_jar=405.0)
        client.post("/station/cancel")
        session.expire_all()
        assert session.get(Jar, jar.id).empty_g == EMPTY
        assert session.scalars(select(Feeding)).all() == []

    def test_it_needs_no_weighing_first(self, client, session, counter):
        bare = jar_service.create_jar(session, name="New", origin=JarOrigin.HOMEMADE)
        bare.feed_keep_g, bare.feed_water_g = 30.0, 100.0
        bare.feed_flours = [JarFeedFlour(position=0, flour_type="rye", grams=100.0)]
        session.commit()
        assert bare.empty_weight_g is None
        self.clean_feed(counter, bare, clean_jar=398.0)
        assert counter.press("save").status_code == 200
        session.expire_all()
        assert session.get(Jar, bare.id).empty_g == 398.0

    def test_the_card_says_clean_jar_and_starter(self, client, counter, jar):
        client.post("/station/start", data={"jar_id": jar.id, "mode": "clean"})
        counter.until("jar_on")
        view = client.get("/api/station/state").json()["session"]
        assert view["name"] == "Clean jar on"
        assert view["steps"] == ["clear", "jar_on", "starter", "water", "mix", "flour", "summary"]
        counter.scale.put(405.0)
        counter.until("starter")
        view = client.get("/api/station/state").json()["session"]
        assert view["name"] == "Starter" and view["number"] == 3
        assert view["lead"] == "Spoon in 30 g of starter from the old jar."
        assert view["big"] == "0 g" and view["big_label"] == "of 30 g"
        page = client.get("/station/feed").text
        assert 'data-art="starter"' in page and 'data-dot="starter"' in page
        assert 'data-dot="discard"' not in page

    def test_the_old_full_jar_put_on_by_habit_is_questioned(self, client, counter, jar):
        client.post("/station/start", data={"jar_id": jar.id, "mode": "clean"})
        counter.until("jar_on")
        counter.scale.put(EMPTY + 180.0)             # not a clean jar
        counter.run(4.0)
        view = client.get("/api/station/state").json()["session"]
        assert view["step"] == "jar_on"
        assert view["note"] == "Old Rye weighs about 412 g empty. Is this one empty?"
        assert view["buttons"] == [{"id": "accept_jar", "label": "It is empty: 592 g"}]
        counter.scale.put(405.0)                     # the right one
        counter.until("starter")

    def test_a_heavier_jar_can_be_insisted_on(self, client, counter, jar):
        client.post("/station/start", data={"jar_id": jar.id, "mode": "clean"})
        counter.until("jar_on")
        counter.scale.put(470.0)
        counter.run(4.0)
        assert counter.press("accept_jar").status_code == 200
        view = client.get("/api/station/state").json()["session"]
        assert view["step"] == "starter" and view["empty_g"] == 470.0

    def test_too_much_starter_waits_for_a_spoonful_back_or_a_yes(self, client, counter, jar):
        client.post("/station/start", data={"jar_id": jar.id, "mode": "clean"})
        counter.until("jar_on")
        counter.scale.put(405.0)
        counter.until("starter")
        counter.scale.add(41.0, over=1.0)
        counter.run(4.0)
        view = client.get("/api/station/state").json()["session"]
        assert view["step"] == "starter" and view["note"] == "Over by 11 g."
        assert view["gauge"]["zone"] == "over"
        assert view["buttons"] == [{"id": "accept", "label": "Carry on with 41 g"}]
        counter.scale.add(-10.0, over=1.0)           # a spoonful back out
        counter.until("water")
        assert client.get("/api/station/state").json()["session"]["step"] == "water"

    def test_lifting_the_clean_jar_pauses(self, client, counter, jar):
        client.post("/station/start", data={"jar_id": jar.id, "mode": "clean"})
        counter.until("jar_on")
        counter.scale.put(405.0)
        counter.until("starter")
        counter.scale.add(15.0, over=1.0)
        counter.run(2.0)
        counter.scale.lift()
        counter.run(2.0)
        assert client.get("/api/station/state").json()["session"]["paused"]
        counter.scale.put(420.0)
        counter.run(2.0)
        view = client.get("/api/station/state").json()["session"]
        assert not view["paused"] and view["big"] == "15 g"

    def test_the_jars_page_says_it_went_into_a_clean_jar(self, client, counter, jar):
        self.clean_feed(counter, jar)
        counter.press("save")
        assert "into a clean jar" in client.get(f"/jars/{jar.id}").text

    def test_a_same_jar_feed_does_not_say_so(self, client, counter, jar):
        feed(counter, jar)
        counter.press("save")
        page = client.get(f"/jars/{jar.id}").text
        assert "weighed" in page and "into a clean jar" not in page

    def test_an_unknown_way_is_refused(self, client, jar):
        answer = client.post("/station/start", data={"jar_id": jar.id, "mode": "sideways"})
        assert answer.status_code == 422


TAG = "04a1b2c3d4e5f6"


class TestTheTagEndpoint:
    def test_a_tag_nobody_owns_is_held_and_named_to_no_jar(self, client):
        answer = client.post("/api/sensors/tag", json={"uid": TAG})
        assert answer.status_code == 200 and answer.json() == {"ok": True, "jar": None}
        assert client.get("/api/station/state").json()["tag"] == {
            "uid": TAG, "jar_id": None, "jar": None,
        }

    def test_a_jars_tag_names_the_jar(self, client, session, jar):
        jar.nfc_uid = TAG
        session.commit()
        assert client.post("/api/sensors/tag", json={"uid": TAG}).json()["jar"] == "Old Rye"
        assert client.get("/api/station/state").json()["tag"]["jar_id"] == jar.id

    def test_it_is_tidied_as_it_comes_in(self, client):
        client.post("/api/sensors/tag", json={"uid": "04:A1:B2:C3:D4:E5:F6"})
        assert client.get("/api/station/state").json()["tag"]["uid"] == TAG

    def test_leaving_clears_it(self, client):
        client.post("/api/sensors/tag", json={"uid": TAG})
        client.post("/api/sensors/tag", json={"uid": TAG, "present": False})
        assert client.get("/api/station/state").json()["tag"] is None

    def test_another_tag_leaving_does_not_clear_this_one(self, client):
        client.post("/api/sensors/tag", json={"uid": TAG})
        client.post("/api/sensors/tag", json={"uid": "deadbeef", "present": False})
        assert client.get("/api/station/state").json()["tag"]["uid"] == TAG

    def test_a_reader_gone_quiet_clears_whatever_was_on_it(self, client):
        client.post("/api/sensors/tag", json={"uid": TAG})
        client.post("/api/sensors/tag", json={"present": False})
        assert client.get("/api/station/state").json()["tag"] is None

    def test_a_tag_not_heard_of_for_a_while_is_no_longer_believed(self, client, counter):
        client.post("/api/sensors/tag", json={"uid": TAG})
        counter.t += 6
        assert client.get("/api/station/state").json()["tag"] is not None
        counter.t += 7
        assert client.get("/api/station/state").json()["tag"] is None

    def test_nothing_is_stored(self, client, session):
        client.post("/api/sensors/tag", json={"uid": TAG})
        assert session.scalars(select(Jar)).all() == []
        assert client.get("/api/sensors/scale/latest").json()["latest"] is None

    @pytest.mark.parametrize(
        "body", [{}, {"uid": ""}, {"uid": "xyz"}, {"uid": "04a1b"}, {"uid": 7},
                 {"uid": "00" * 11}, {"uid": TAG, "present": "no"}, [TAG]],
    )
    def test_anything_else_is_refused(self, client, body):
        assert client.post("/api/sensors/tag", json=body).status_code == 422


class TestGivingAJarItsTag:
    def test_the_tag_on_the_reader_becomes_the_jars(self, client, session, jar):
        page = client.get(f"/jars/{jar.id}/station").text
        assert "This jar has no tag yet" in page and "data-tag-button" in page
        client.post("/api/sensors/tag", json={"uid": TAG})
        answer = client.post(f"/jars/{jar.id}/station/tag", follow_redirects=False)
        assert answer.status_code == 303
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid == TAG
        assert TAG in client.get(f"/jars/{jar.id}/station").text
        # and the reader, which was holding "a tag nobody owns", knows at once
        assert client.get("/api/station/state").json()["tag"]["jar"] == "Old Rye"

    def test_without_a_tag_on_the_reader_there_is_nothing_to_give(self, client, jar):
        assert client.post(f"/jars/{jar.id}/station/tag").status_code == 409

    def test_a_tag_marks_one_jar_so_it_moves(self, client, session, jar):
        other = jar_service.create_jar(session, name="Rye DIY", origin=JarOrigin.HOMEMADE)
        other.nfc_uid = TAG
        session.commit()
        client.post("/api/sensors/tag", json={"uid": TAG})
        client.post(f"/jars/{jar.id}/station/tag")
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid == TAG
        assert session.get(Jar, other.id).nfc_uid is None

    def test_the_tag_can_be_taken_off(self, client, session, jar):
        jar.nfc_uid = TAG
        session.commit()
        client.post("/api/sensors/tag", json={"uid": TAG})
        client.post(f"/jars/{jar.id}/station/tag", data={"remove": "on"})
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid is None
        assert client.get("/api/station/state").json()["tag"]["jar"] is None

    def test_an_archived_jars_tag_identifies_nothing(self, client, session, jar):
        jar.nfc_uid = TAG
        jar.archived = True
        session.commit()
        assert client.post("/api/sensors/tag", json={"uid": TAG}).json()["jar"] is None


class TestTheJarSaysWhichItIs:
    def test_the_jar_on_the_reader_is_marked_on_the_picker(self, client, session, jar):
        other = jar_service.create_jar(session, name="Rye DIY", origin=JarOrigin.HOMEMADE)
        jar.nfc_uid = TAG
        session.commit()
        page = client.get("/station").text
        assert 'data-here="1"' not in page
        client.post("/api/sensors/tag", json={"uid": TAG})
        page = client.get("/station").text
        assert f'data-jar="{jar.id}" data-here="1"' in page
        assert f'data-jar="{other.id}" data-here' not in page
        assert "On the reader" in page

    def test_nothing_starts_by_itself_the_way_is_still_chosen(self, client, session, jar):
        jar.nfc_uid = TAG
        session.commit()
        client.post("/api/sensors/tag", json={"uid": TAG})
        assert client.get("/station", follow_redirects=False).status_code == 200
        assert station.current() is None

    def test_a_feed_started_with_the_tag_on_the_reader_says_so(self, client, session, counter, jar):
        jar.nfc_uid = TAG
        session.commit()
        client.post("/api/sensors/tag", json={"uid": TAG})
        feed(counter, jar)
        counter.press("save")
        session.expire_all()
        log = json.loads(session.scalars(select(Feeding)).one().scale_log)
        assert log["identified_by"] == "tag"

    def test_and_one_picked_by_hand_says_that(self, client, session, counter, jar):
        feed(counter, jar)
        counter.press("save")
        session.expire_all()
        assert json.loads(session.scalars(select(Feeding)).one().scale_log)["identified_by"] == "hand"

    def test_an_unknown_tag_is_pointed_out(self, client, jar):
        assert "data-newtag hidden" in client.get("/station").text

    def test_a_jar_already_on_the_scale_need_not_come_off(self, client, session, counter, jar):
        """The jar went on to be read; the scale was at zero before it did."""
        counter.run(2.0)
        counter.scale.put(EMPTY + 180.0)
        counter.run(2.0)
        client.post("/station/start", data={"jar_id": jar.id})
        counter.run(3.0)
        view = client.get("/api/station/state").json()["session"]
        assert view["step"] == "clear" and view["note"] == "Something is still on it."
        assert view["buttons"] == [{"id": "skip_clear", "label": "The scale was at zero: carry on"}]
        assert counter.press("skip_clear").status_code == 200
        counter.until("discard")
        view = client.get("/api/station/state").json()["session"]
        assert view["sub"] == "180 g in the jar"
        assert counter.tares == 0


def test_the_nfc_migration_keeps_every_feeding(tmp_path):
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

    alembic("upgrade", "6701e9a68e4f")  # the schema as 1.6.0 left it
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO jar (id, name, origin, state, feed_interval_room_h,"
            " feed_interval_fridge_h, is_control, archived, created_at)"
            " VALUES (1, 'Old Rye', 'PURCHASED', 'ACTIVE', 12, 168, 0, 0, '2026-11-01 09:00:00')"
        )
        conn.execute(
            "INSERT INTO feeding (jar_id, fed_at, starter_g, flour_g, water_g, source, created_at)"
            " VALUES (1, '2026-11-30 08:00:00', 30, 100, 100, 'manual', '2026-11-30 08:00:05')"
        )
    alembic("upgrade", "8b41c7d2a9e0")
    assert feedings() == 1
    alembic("downgrade", "6701e9a68e4f")
    assert feedings() == 1
