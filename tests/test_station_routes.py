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
    yield
    station.cancel()
    scale_live.hub.reset()
    scale_live.hub._clock = time.monotonic
    jar_ident.use(jar_ident.PickByHand())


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
        assert "Weigh it empty first" in client.get("/station").text
        answer = client.post("/station/start", data={"jar_id": bare.id}, follow_redirects=False)
        assert answer.headers["location"] == f"/jars/{bare.id}/station?weigh=1"
        assert station.current() is None

    def test_a_feed_under_way_is_gone_back_to(self, client, jar):
        client.post("/station/start", data={"jar_id": jar.id})
        assert client.get("/station", follow_redirects=False).headers["location"] == "/station/feed"

    def test_without_a_feed_the_flow_page_sends_you_to_pick(self, client):
        assert client.get("/station/feed", follow_redirects=False).headers["location"] == "/station"

    def test_a_reader_that_knows_the_jar_skips_the_picking(self, client, jar):
        """What an NFC reader will do: the interface is already there."""

        class Tag:
            def identified(self, session):
                return session.get(Jar, jar.id)

            def candidates(self, session):
                return []

        jar_ident.use(Tag())
        assert client.get("/station", follow_redirects=False).headers["location"] == "/station/feed"
        assert station.current().jar_id == jar.id

    def test_the_jar_page_offers_it(self, client, jar):
        page = client.get(f"/jars/{jar.id}").text
        assert 'action="/station/start"' in page and "Feed on the scale" in page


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
