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
from app.models import Ingredient  # noqa: E402
from app.services import ingredients as ingredient_service  # noqa: E402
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
        self.sent: list[str] = []      # what would go on to the scale's screen
        self.scale_takes_names = True
        self.answers = True            # False: the line is lost and nothing comes back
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
                if command == "tare":
                    self.scale.tare()
                    self.tares += 1
                    # ...and the scale reports it, as it does any tare.
                    self.client.post("/api/sensors/scale", json={"type": "tare"})
                else:
                    assert command.startswith("send 44"), command
                    self.sent.append(command)
                    # ...and the node says whether the scale took it.
                    if not self.answers:
                        continue
                    self.client.post(
                        "/api/sensors/scale/live",
                        json={"ack": command.split()[1], "ok": self.scale_takes_names},
                    )

    def tap(self, uid: str) -> None:
        """Hold a tag to the reader for a moment, as the node reports it."""
        self.client.post("/api/sensors/tag", json={"uid": uid})
        self.run(0.6)
        self.client.post("/api/sensors/tag", json={"uid": uid, "present": False})

    def shown(self) -> list[str]:
        """The names sent to the scale's screen, in order ("" clears it)."""
        names = []
        for line in self.sent:
            op, payload = line.split()[1], self.payload(line)
            if op == "4444":
                names.append(payload[1:1 + payload[0]].decode())
        return names

    @staticmethod
    def payload(line: str) -> bytes:
        """The bytes of a `send` line, checked against the sum on its end."""
        parts = line.split(" ")
        body = bytes.fromhex(parts[2])
        assert f"{sum(body) & 0xFF:02x}" == parts[3], line
        return body

    def view(self) -> dict:
        return self.client.get("/api/station/state").json()["session"]

    def step(self) -> str:
        return self.client.get("/api/station/state").json()["session"]["step"]

    def until(self, step: str, limit: float = 30.0, phase: str = "measure") -> None:
        """Run until `step` is up and its "up next" card has gone."""
        waited = 0.0
        while (self.view()["step"], self.view()["phase"]) != (step, phase):
            self.run(0.2)
            waited += 0.2
            assert waited < limit, f"still at {self.step()} ({self.view()['phase']})"

    def press(self, action: str):
        return self.client.post("/station/press", data={"action": action})


@pytest.fixture(autouse=True)
def _fresh_station():
    import time

    station.cancel()
    scale_live.hub.reset()
    jar_ident.reader.reset()
    station.reset_idle()  # the reader's tap count starts again with it
    ingredient_service.mark_changed()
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
    counter.until("stir")
    assert counter.press("done").status_code == 200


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


class TestAReminderWithTheScaleUp:
    """A feed reminder's "Fed it" is the typed form when nothing is on
    the counter, and the station, that jar first, once the node reports."""

    def test_with_no_node_the_link_is_the_typed_form(self, client, jar):
        answer = client.get(f"/jars/{jar.id}/feed", follow_redirects=False)
        assert answer.status_code == 200 and "<form" in answer.text

    def test_with_the_node_reporting_it_is_the_station(self, client, counter, jar, session):
        other = jar_service.create_jar(session, name="Spare", origin=JarOrigin.PURCHASED)
        session.commit()
        counter.run(0.4)
        answer = client.get(f"/jars/{other.id}/feed", follow_redirects=False)
        assert answer.status_code == 303
        assert answer.headers["location"] == f"/station?jar={other.id}"
        page = client.get(answer.headers["location"]).text
        # That jar first and marked, and still only offered: nothing started.
        assert page.index(f'data-jar="{other.id}"') < page.index(f'data-jar="{jar.id}"')
        assert 'data-asked="1"' in page and "Due a feed" in page
        assert f'href="/jars/{other.id}/feed?typed=1"' in page
        assert station.current() is None

    def test_a_sleeping_scale_still_counts_as_one_on_the_counter(self, client, counter, jar):
        counter.run(0.4)
        counter.t += 2.5
        assert scale_live.hub.live().link == scale_live.ASLEEP
        answer = client.get(f"/jars/{jar.id}/feed", follow_redirects=False)
        assert answer.headers["location"] == f"/station?jar={jar.id}"

    def test_typed_is_the_form_whatever_the_scale_does(self, client, counter, jar):
        counter.run(0.4)
        answer = client.get(f"/jars/{jar.id}/feed?typed=1", follow_redirects=False)
        assert answer.status_code == 200 and "<form" in answer.text


class TestTheFlowPage:
    def test_it_carries_every_card_and_the_first_picture(self, client, jar):
        client.post("/station/start", data={"jar_id": jar.id})
        page = client.get("/station/feed").text
        for step in ("clear", "jar_on", "discard", "water", "mix", "flour", "stir", "summary"):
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


class TestAJarTappedOutsideAFeed:
    def tap(self, client):
        return client.get("/api/station/tap").json()

    def test_it_is_the_jar_pages_go_to(self, client, session, jar):
        jar.nfc_uid = TAG
        session.commit()
        assert (self.tap(client)["seq"], self.tap(client)["jar_id"]) == (0, None)
        client.post("/api/sensors/tag", json={"uid": TAG})
        assert (self.tap(client)["seq"], self.tap(client)["jar_id"]) == (1, jar.id)

    def test_a_tag_that_stays_is_one_tap_and_coming_back_is_another(self, client, session, jar):
        jar.nfc_uid = TAG
        session.commit()
        for _ in range(3):                          # the node says it again while it stays
            client.post("/api/sensors/tag", json={"uid": TAG})
        assert self.tap(client)["seq"] == 1
        client.post("/api/sensors/tag", json={"uid": TAG, "present": False})
        client.post("/api/sensors/tag", json={"uid": TAG})
        assert self.tap(client)["seq"] == 2

    def test_not_during_a_feed(self, client, session, jar):
        jar.nfc_uid = TAG
        session.commit()
        client.post("/station/start", data={"jar_id": jar.id})
        client.post("/api/sensors/tag", json={"uid": TAG})
        assert self.tap(client)["seq"] == 0

    def test_not_a_tag_that_is_no_jars(self, client, session):
        client.post("/api/sensors/tag", json={"uid": TAG})
        assert self.tap(client)["seq"] == 0

    def test_every_page_but_the_stations_own_asks(self, client, jar):
        assert "/api/station/tap" in client.get("/static/js/app.js").text
        assert 'id="station"' in client.get("/station").text   # which is what stops it there


class TestTheTone:
    def test_it_is_off_until_asked_for_and_remembered(self, client, jar):
        client.post("/station/start", data={"jar_id": jar.id})
        assert 'data-tone="0"' in client.get("/station/feed").text
        assert client.post("/station/tone", data={"on": "1"}).json() == {"tone": True}
        assert 'data-tone="1"' in client.get("/station/feed").text
        assert client.post("/station/tone", data={"on": "0"}).json() == {"tone": False}
        assert 'data-tone="0"' in client.get("/station/feed").text


class TestSavingFromTheScale:
    def press_twice(self, counter):
        counter.run(1.4)
        for _ in range(2):
            counter.scale.add(300.0, over=0.1)
            counter.run(0.4)
            counter.scale.add(-300.0, over=0.1)
            counter.run(0.6)

    def test_pressing_the_scale_twice_saves_the_feed(self, client, session, counter, jar):
        feed(counter, jar)
        assert session.scalars(select(Feeding)).all() == []
        self.press_twice(counter)
        assert counter.step() == "saved"
        session.expire_all()
        feeding = session.scalars(select(Feeding)).one()
        assert (feeding.starter_g, feeding.flour_g, feeding.water_g) == (30.0, 100.0, 100.0)
        assert json.loads(feeding.scale_log)["knocks"] == ["save"]

    def test_and_only_once(self, client, session, counter, jar):
        feed(counter, jar)
        self.press_twice(counter)
        self.press_twice(counter)
        session.expire_all()
        assert len(session.scalars(select(Feeding)).all()) == 1

    def test_a_saved_feed_is_left_for_the_jars_page(self, client, counter, jar):
        feed(counter, jar)
        counter.press("save")
        answer = client.post("/station/cancel", follow_redirects=False)
        assert answer.headers["location"] == f"/jars/{jar.id}"
        assert client.get("/api/station/state").json()["session"] is None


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
        # The amount follows the last feed; the name is the jar's own.
        assert [(f.name, f.grams) for f in plan.flours] == [("whole rye", 45.0)]

    def test_the_flour_is_named_by_the_jar_not_by_a_stopgap_feed(self, session, jar):
        # Scott, 2026-12-13: a rye jar fed bread flour once, while the rye
        # ran out, went on being called bread flour, aloud.
        rye = ingredient_service.create(session, name="Whole rye flour", role="flour")
        jar.feed_flours = []
        jar.flour_type, jar.flour_ingredient_id = "One in a Mill", rye.id
        jar_service.log_feeding(
            session, jar, starter_g=30.0, flour_g=100.0, water_g=100.0, flour_type="Bread flour"
        )
        session.commit()
        (flour,) = station.plan_for(session, jar).flours
        assert flour.name == "Whole rye flour" and flour.expected.id == rye.id
        jar.flour_ingredient_id = None
        assert station.plan_for(session, jar).flours[0].name == "One in a Mill"

    def test_the_station_feeds_flour_is_what_is_said(self, client, session, counter, jar):
        jar.feed_flours[0].flour_type = "Whole rye flour"
        session.commit()
        client.post("/station/start", data={"jar_id": jar.id})
        feed = station.current()
        feed.step, feed.phase = station.Step.FLOUR, station.Phase.BANNER
        view = counter.view()
        assert view["banner"]["say"].startswith("Next, Whole rye flour:")
        assert "bread" not in view["banner"]["say"].lower()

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
        counter.until("stir")
        assert counter.press("done").status_code == 200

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
        assert view["steps"] == ["clear", "jar_on", "starter", "water", "mix", "flour", "stir", "summary"]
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
        assert view["note"] == "Old Rye weighs about 412 g empty. Is this one empty? Press the scale twice if it is."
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
        assert answer.status_code == 200
        assert answer.json() == {"ok": True, "jar": None, "ingredient": None}
        tag = client.get("/api/station/state").json()["tag"]
        assert (tag["uid"], tag["kind"], tag["jar_id"], tag["ingredient_id"]) == (TAG, None, None, None)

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

    def test_without_a_tag_on_the_reader_there_is_nothing_to_give(self, client, session, jar):
        """Not a bare error page: back to the button, with the reason."""
        answer = client.post(f"/jars/{jar.id}/station/tag", follow_redirects=False)
        assert answer.status_code == 303
        assert answer.headers["location"] == f"/jars/{jar.id}/station?tag=none#tag-error"
        assert "No tag was on the reader" in client.get(f"/jars/{jar.id}/station?tag=none").text
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid is None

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

    def test_the_jars_edit_page_gives_and_removes_it_too(self, client, session, jar):
        page = client.get(f"/jars/{jar.id}/edit").text
        assert "This jar has no tag yet" in page and "data-tag-button" in page
        assert "Remove the tag" not in page
        client.post("/api/sensors/tag", json={"uid": TAG})
        answer = client.post(
            f"/jars/{jar.id}/station/tag", data={"back": "edit"}, follow_redirects=False
        )
        assert answer.status_code == 303
        assert answer.headers["location"] == f"/jars/{jar.id}/edit"
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid == TAG
        page = client.get(f"/jars/{jar.id}/edit").text
        assert TAG in page and "Remove the tag" in page
        answer = client.post(
            f"/jars/{jar.id}/station/tag",
            data={"back": "edit", "remove": "on"},
            follow_redirects=False,
        )
        assert answer.headers["location"] == f"/jars/{jar.id}/edit"
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid is None

    def test_a_new_jar_has_no_tag_card(self, client):
        assert "data-tag-button" not in client.get("/jars/new").text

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
        assert view["step"] == "clear" and view["note"] == "Something is still on it. If it is the jar, press the scale twice."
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


# --- ingredients and their tags ----------------------------------------------------

RYE_TAG, BREAD_TAG, WATER_TAG = "04aaaaaaaaaa01", "04aaaaaaaaaa02", "04aaaaaaaaaa03"


@pytest.fixture
def pantry(session, jar) -> dict[str, Ingredient]:
    """Water, the rye this jar is fed, and a bread flour it is not. Tagged."""
    made = {}
    for place, (name, role, uid) in enumerate(
        [("Water", "water", WATER_TAG), ("Whole rye flour", "flour", RYE_TAG),
         ("Bread flour", "flour", BREAD_TAG), ("Salt", "salt", None)], start=1,
    ):
        made[name] = Ingredient(name=name, role=role, position=place, nfc_uid=uid, calories=float(place))
        session.add(made[name])
    session.flush()
    jar.feed_flours[0].flour_type = "whole rye"          # called something else...
    jar.feed_flours[0].ingredient_id = made["Whole rye flour"].id   # ...but it is this
    session.commit()
    return made


def to_the_water(counter: Counter, jar: Jar) -> None:
    counter.client.post("/station/start", data={"jar_id": jar.id})
    counter.until("jar_on")
    counter.scale.put(EMPTY + 180.0)
    counter.until("discard")
    counter.scale.put(EMPTY + 30.0)
    counter.until("water")


def to_the_flour(counter: Counter, jar: Jar) -> None:
    to_the_water(counter, jar)
    counter.scale.add(100.0, over=2.0)
    counter.until("mix")
    counter.press("done")
    counter.run(1.5)


class TestTheRightTag:
    def test_the_step_says_what_to_tap(self, client, counter, jar, pantry):
        to_the_water(counter, jar)
        check = counter.view()["check"]
        assert check == {
            "expected": "Water", "state": "waiting", "name": None, "prompt": "Tap the Water tag.",
        }

    def test_tapping_it_checks_it_and_names_it_on_the_scale(self, client, counter, jar, pantry):
        to_the_water(counter, jar)
        counter.tap(WATER_TAG)
        check = counter.view()["check"]
        assert check["state"] == "ok" and check["prompt"] == "Water: checked."
        assert counter.shown() == ["Water"]
        assert not counter.view()["blocked"]

    def test_the_flour_is_checked_against_what_the_jar_takes(self, client, counter, jar, pantry):
        to_the_flour(counter, jar)
        assert counter.view()["check"]["prompt"] == "Tap the Whole rye flour tag."
        counter.tap(RYE_TAG)
        assert counter.view()["check"]["state"] == "ok"
        assert counter.shown()[-1] == "Whole rye flour"

    def test_a_whole_checked_feed_records_each_ingredient(self, client, session, counter, jar, pantry):
        to_the_water(counter, jar)
        counter.tap(WATER_TAG)
        counter.scale.add(100.0, over=2.0)
        counter.until("mix")
        counter.press("done")
        counter.run(1.5)
        counter.tap(RYE_TAG)
        counter.scale.add(100.0, over=2.0)
        counter.until("stir")
        assert counter.press("done").status_code == 200
        summary = counter.view()["summary"]
        assert not summary["unverified"] and summary["unverified_note"] is None
        assert [row.get("check") for row in summary["rows"]] == [
            None, "Water, by tag", "Whole rye flour, by tag",
        ]
        # the scale's screen: each name as it was tapped, taken off after
        assert counter.shown() == ["Water", "", "Whole rye flour", ""]

        counter.press("save")
        session.expire_all()
        feeding = session.scalars(select(Feeding)).one()
        log = json.loads(feeding.scale_log)
        # Each with the supply that was tapped, by id: that is what lets
        # the cupboard charge exactly what went in (services/supplies.py).
        assert log["components"] == [
            {"what": "water", "g": 100.0, "expected": "Water", "ingredient": "Water",
             "ingredient_id": pantry["Water"].id, "role": "water", "verified": "tag"},
            {"what": "whole rye", "g": 100.0, "expected": "Whole rye flour",
             "ingredient": "Whole rye flour", "ingredient_id": pantry["Whole rye flour"].id,
             "role": "flour", "verified": "tag"},
        ]
        from app.services import supplies

        used = supplies.usage(session)
        assert [g for _, g, _ in used[pantry["Whole rye flour"].id]] == [feeding.flour_g]
        assert [g for _, g, _ in used[pantry["Water"].id]] == [feeding.water_g]
        assert log["unverified"] is False and not feeding.unverified
        assert "unverified" not in client.get(f"/jars/{jar.id}").text


class TestTheWrongTag:
    def test_bread_flour_into_a_rye_jar_stops_the_step(self, client, counter, jar, pantry):
        to_the_flour(counter, jar)
        counter.tap(BREAD_TAG)
        view = counter.view()
        assert view["blocked"] and view["check"]["state"] == "wrong"
        assert view["note"] == "That is Bread flour. Old Rye takes Whole rye flour."
        assert view["check"]["prompt"] == "Tap the Whole rye flour tag instead."
        assert view["buttons"] == [{"id": "use_anyway", "label": "Use Bread flour anyway"}]
        assert view["big"] == "\u2014"
        assert "Bread flour" not in counter.shown()        # not put on the scale

    def test_nothing_is_recorded_while_it_stands(self, client, counter, jar, pantry):
        to_the_flour(counter, jar)
        counter.tap(BREAD_TAG)
        counter.scale.add(100.0, over=2.0)                 # poured anyway
        counter.run(6.0)
        assert counter.step() == "flour"                   # on target and still, and going nowhere
        assert station.current().flour_g == []

    def test_tapping_the_right_one_puts_it_right(self, client, counter, jar, pantry):
        to_the_flour(counter, jar)
        counter.tap(BREAD_TAG)
        counter.tap(RYE_TAG)
        view = counter.view()
        assert not view["blocked"] and view["check"]["state"] == "ok"
        counter.scale.add(100.0, over=2.0)
        counter.until("stir")
        assert counter.press("done").status_code == 200
        assert json.loads(station.current().scale_log())["components"][1]["verified"] == "tag"

    def test_use_it_anyway_carries_on_and_is_written_down(self, client, session, counter, jar, pantry):
        to_the_flour(counter, jar)
        counter.tap(BREAD_TAG)
        assert counter.press("use_anyway").status_code == 200
        view = counter.view()
        assert not view["blocked"] and view["check"]["prompt"] == "Bread flour: used anyway."
        counter.run(0.4)                                    # the name goes out with the next reading
        assert counter.shown()[-1] == "Bread flour"
        counter.scale.add(100.0, over=2.0)
        counter.until("stir")
        assert counter.press("done").status_code == 200
        assert counter.view()["summary"]["rows"][2]["check"] == "Bread flour, used anyway"
        counter.press("save")
        session.expire_all()
        log = json.loads(session.scalars(select(Feeding)).one().scale_log)
        assert log["overrides"] == [
            {"step": "flour", "expected": "Whole rye flour", "used": "Bread flour"}
        ]
        assert log["components"][1]["verified"] == "override"
        assert log["components"][1]["ingredient"] == "Bread flour"

    def test_the_wrong_thing_at_the_water_step_too(self, client, counter, jar, pantry):
        to_the_water(counter, jar)
        counter.tap(RYE_TAG)
        assert counter.view()["note"] == "That is Whole rye flour. Old Rye takes Water."

    def test_use_anyway_is_not_on_offer_without_a_wrong_tap(self, client, counter, jar, pantry):
        to_the_water(counter, jar)
        assert counter.press("use_anyway").status_code == 409


class TestNoTag:
    def test_the_step_still_works_and_the_feed_is_marked(self, client, session, counter, jar, pantry):
        feed(counter, jar)
        summary = counter.view()["summary"]
        assert summary["unverified"]
        assert summary["unverified_note"] == "Not every ingredient was checked by its tag."
        assert [row.get("check") for row in summary["rows"]] == [None, "not checked", "not checked"]
        assert counter.shown() == []                        # and nothing went to the scale's screen
        counter.press("save")
        session.expire_all()
        feeding = session.scalars(select(Feeding)).one()
        assert feeding.unverified and json.loads(feeding.scale_log)["unverified"] is True
        assert "unverified" in client.get(f"/jars/{jar.id}").text

    def test_one_checked_and_one_not_is_still_unverified(self, client, counter, jar, pantry):
        to_the_water(counter, jar)
        counter.tap(WATER_TAG)
        counter.scale.add(100.0, over=2.0)
        counter.until("mix")
        counter.press("done")
        counter.run(1.5)
        counter.scale.add(100.0, over=2.0)
        counter.until("stir")
        assert counter.press("done").status_code == 200
        assert counter.view()["summary"]["unverified"]

    def test_a_feed_typed_into_the_form_is_not_called_unverified(self, client, session, jar):
        jar_service.log_feeding(session, jar, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        assert not session.scalars(select(Feeding)).one().unverified

    def test_a_jars_tag_is_not_an_ingredient(self, client, session, counter, jar, pantry):
        jar.nfc_uid = TAG
        session.commit()
        to_the_water(counter, jar)
        counter.tap(TAG)
        assert counter.view()["check"]["state"] == "waiting"

    def test_a_tap_outside_the_two_steps_does_nothing(self, client, counter, jar, pantry):
        client.post("/station/start", data={"jar_id": jar.id})
        counter.until("jar_on")
        counter.tap(WATER_TAG)
        assert counter.view()["check"] is None and counter.shown() == []


class TestTheScalesScreen:
    def test_a_scale_that_will_not_take_the_name_does_not_stop_the_feed(self, client, session, counter, jar, pantry):
        counter.scale_takes_names = False
        to_the_water(counter, jar)
        counter.tap(WATER_TAG)
        counter.run(0.4)
        check = counter.view()["check"]
        assert check["state"] == "ok"
        assert check["prompt"] == "Water: checked. (The scale did not show it.)"
        counter.scale.add(100.0, over=2.0)
        counter.until("mix")
        assert json.loads(station.current().scale_log())["display_refused"] is True
        assert station.current().components[0]["verified"] == "tag"

    def test_a_sleeping_scale_is_sent_nothing_and_the_tap_still_counts(self, client, counter, jar, pantry):
        to_the_water(counter, jar)
        counter.scale.sleep()
        client.post("/api/sensors/scale/live", json={"state": "scale_off"})
        counter.t += 30
        client.post("/api/sensors/tag", json={"uid": WATER_TAG})
        assert counter.view()["check"]["state"] == "ok"
        assert client.get("/api/station/state").json()["scale"]["link"] != "live"
        assert counter.shown() == []                        # nothing reached the scale...
        client.post("/api/sensors/scale/live", json={"state": "connecting"})
        counter.scale.wake()
        client.post("/api/sensors/scale/live", json={"state": "ready"})
        counter.run(3.0)
        assert counter.shown() == []                        # ...and a stale name is not sent late
        assert counter.view()["check"]["state"] == "ok"

    def test_cancelling_takes_the_name_off_the_scale(self, client, counter, jar, pantry):
        to_the_water(counter, jar)
        counter.tap(WATER_TAG)
        client.post("/station/cancel")
        counter.run(0.4)
        assert counter.shown() == ["Water", ""]

    def test_zeros_are_sent_unless_figures_are_switched_on(self, client, session, counter, jar, pantry):
        to_the_water(counter, jar)
        counter.tap(WATER_TAG)
        assert counter.payload(counter.sent[-1]) == b"\x05Water" + bytes(33)
        client.post("/station/cancel")
        client.post("/ingredients/figures", data={"on": "on"})
        counter.scale.lift()
        counter.run(2.0)
        counter.sent.clear()
        to_the_water(counter, jar)
        counter.tap(WATER_TAG)
        shown = [line for line in counter.sent if line.split()[1] == "4444"]
        assert counter.payload(shown[-1])[6:9] == (10).to_bytes(3, "little")   # 1.0 kcal


class TestChosenOnTheScaleItself:
    """The fallback: the food picked with the scale's own keys and SET."""

    def test_it_counts_as_the_check(self, client, counter, jar, pantry):
        to_the_flour(counter, jar)
        client.post("/api/sensors/scale/live", json={"food": "Whole rye flour"})
        check = counter.view()["check"]
        assert check["state"] == "ok"
        counter.scale.add(100.0, over=2.0)
        counter.until("stir")
        assert counter.press("done").status_code == 200
        assert counter.view()["summary"]["rows"][2]["check"] == "Whole rye flour, chosen on the scale"

    def test_the_wrong_one_is_caught_the_same_way(self, client, counter, jar, pantry):
        to_the_flour(counter, jar)
        client.post("/api/sensors/scale/live", json={"food": "bread flour"})
        assert counter.view()["blocked"]

    def test_a_food_the_notebook_does_not_know_is_ignored(self, client, counter, jar, pantry):
        to_the_flour(counter, jar)
        client.post("/api/sensors/scale/live", json={"food": "Banana"})
        assert counter.view()["check"]["state"] == "waiting"


class TestWhatAJarExpects:
    def test_a_jar_fed_as_last_time_names_its_flour(self, client, session, counter, jar, pantry):
        jar.feed_flours = []
        jar_service.log_feeding(
            session, jar, starter_g=30.0, flour_g=100.0, water_g=100.0, flour_type="One in a Mill"
        )
        session.commit()
        assert station.plan_for(session, jar).flours[0].expected is None     # the bag's brand says nothing
        answer = client.post(
            f"/jars/{jar.id}/station",
            data={"flour_ingredient_id": str(pantry["Whole rye flour"].id), "empty_g": "412"},
            follow_redirects=False,
        )
        assert answer.status_code == 303
        session.expire_all()
        plan = station.plan_for(session, session.get(Jar, jar.id))
        assert plan.flours[0].expected == station.Expected(pantry["Whole rye flour"].id, "Whole rye flour")
        assert plan.flours[0].grams == 100.0                                  # the amounts still follow the last feed

    def test_a_flour_called_what_an_ingredient_is_called_needs_no_telling(self, session, jar, pantry):
        jar.feed_flours[0].ingredient_id = None
        jar.feed_flours[0].flour_type = "bread flour"
        session.commit()
        assert station.plan_for(session, jar).flours[0].expected.name == "Bread flour"

    def test_with_nothing_expected_any_ingredient_tag_checks_it(self, client, session, counter, jar, pantry):
        jar.feed_flours[0].ingredient_id = None
        jar.feed_flours[0].flour_type = "the good stuff"
        session.commit()
        to_the_flour(counter, jar)
        assert counter.view()["check"]["prompt"] == "Tap the ingredient's tag."
        counter.tap(BREAD_TAG)
        assert counter.view()["check"]["state"] == "ok"

    def test_the_jar_page_offers_the_flours(self, client, jar, pantry):
        page = client.get(f"/jars/{jar.id}/station").text
        assert 'name="flour_ingredient_id"' in page and "Whole rye flour" in page
        assert ">Salt<" not in page                                           # flours only


class TestAssigningTags:
    def test_an_unknown_tag_is_a_jar_or_an_ingredient(self, client, jar, pantry):
        client.post("/api/sensors/tag", json={"uid": TAG})
        page = client.get("/station/tag").text
        assert TAG in page and "marks nothing yet" in page
        assert 'name="kind" value="jar"' in page and 'name="kind" value="ingredient"' in page
        assert "Old Rye" in page and "Bread flour" in page

    def test_giving_it_to_an_ingredient(self, client, session, jar, pantry):
        client.post("/api/sensors/tag", json={"uid": TAG})
        answer = client.post(
            "/station/tag", data={"kind": "ingredient", "target": pantry["Salt"].id},
            follow_redirects=False,
        )
        assert answer.status_code == 303
        session.expire_all()
        assert session.get(Ingredient, pantry["Salt"].id).nfc_uid == TAG
        tag = client.get("/api/station/state").json()["tag"]
        assert tag["kind"] == "ingredient" and tag["ingredient"] == "Salt"

    def test_giving_it_to_a_jar(self, client, session, jar, pantry):
        client.post("/api/sensors/tag", json={"uid": TAG})
        client.post("/station/tag", data={"kind": "jar", "target": jar.id})
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid == TAG

    def test_a_tag_is_one_or_the_other_never_both(self, client, session, jar, pantry):
        client.post("/api/sensors/tag", json={"uid": RYE_TAG})            # the rye flour's
        client.post("/station/tag", data={"kind": "jar", "target": jar.id})
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid == RYE_TAG
        assert session.get(Ingredient, pantry["Whole rye flour"].id).nfc_uid is None
        client.post("/station/tag", data={"kind": "ingredient", "target": pantry["Salt"].id})
        session.expire_all()
        assert session.get(Jar, jar.id).nfc_uid is None
        assert session.get(Ingredient, pantry["Salt"].id).nfc_uid == RYE_TAG

    def test_with_no_tag_on_the_reader_there_is_nothing_to_give(self, client, jar, pantry):
        assert "no tag on the reader" in client.get("/station/tag").text
        answer = client.post("/station/tag", data={"kind": "jar", "target": jar.id})
        # back on the page, with why: never a bare error
        assert answer.status_code == 200 and "No tag was on the reader" in answer.text

    def test_a_jar_and_an_ingredient_can_be_on_the_reader_together(self, client, session, jar, pantry):
        jar.nfc_uid = TAG
        session.commit()
        client.post("/api/sensors/tag", json={"uid": TAG})
        client.post("/api/sensors/tag", json={"uid": WATER_TAG})
        state = client.get("/api/station/state").json()
        assert {t["kind"] for t in state["tags"]} == {"jar", "ingredient"}
        assert state["tag"]["jar"] == "Old Rye"                           # the picker still knows the jar
        client.post("/api/sensors/tag", json={"uid": WATER_TAG, "present": False})
        assert [t["kind"] for t in client.get("/api/station/state").json()["tags"]] == ["jar"]

    def test_a_tag_held_on_the_reader_is_one_tap_not_one_every_five_seconds(self, client, counter, jar, pantry):
        to_the_flour(counter, jar)
        client.post("/api/sensors/tag", json={"uid": BREAD_TAG})
        counter.press("use_anyway")
        counter.t += 5
        client.post("/api/sensors/tag", json={"uid": BREAD_TAG})          # the node saying it again
        assert not counter.view()["blocked"]


class TestTheIngredientList:
    def test_the_page_lists_them_in_order(self, client, pantry):
        # The list lives in Settings → Supplies now, grouped by kind; the old
        # address goes there.
        page = client.get("/ingredients").text
        assert page.index("<strong>Whole rye flour</strong>") < page.index("<strong>Bread flour</strong>")
        assert page.index("<strong>Bread flour</strong>") < page.index("<strong>Salt</strong>")
        assert "tag …aa01" in page and "no tag" in page

    def test_adding_one(self, client, session, pantry):
        assert client.post("/ingredients", data={"name": "Red rye malt", "role": "other"},
                           follow_redirects=False).status_code == 303
        names = [i.name for i in ingredient_service.all_ingredients(session)]
        assert names[-1] == "Red rye malt"

    def test_a_name_longer_than_the_scale_shows_is_refused(self, client, pantry):
        answer = client.post("/ingredients", data={"name": "Stone-ground whole rye flour"})
        assert answer.status_code == 400 and "20 characters" in answer.text

    def test_two_cannot_have_one_name(self, client, pantry):
        answer = client.post("/ingredients", data={"name": "bread FLOUR"})
        assert answer.status_code == 400 and "already" in answer.text

    def test_renaming_and_its_figures(self, client, session, pantry):
        salt = pantry["Salt"]
        client.post(f"/ingredients/{salt.id}", data={
            "action": "save", "name": "Sea salt", "role": "salt", "sodium": "38758", "calories": "0",
        })
        session.expire_all()
        salt = session.get(Ingredient, salt.id)
        assert (salt.name, salt.sodium, salt.calories) == ("Sea salt", 38758.0, 0.0)

    def test_moving_one_up_changes_its_place_on_the_scale(self, client, session, pantry):
        client.post(f"/ingredients/{pantry['Salt'].id}", data={"action": "up"})
        names = [i.name for i in ingredient_service.all_ingredients(session)]
        assert names == ["Water", "Whole rye flour", "Salt", "Bread flour"]

    def test_putting_one_away_keeps_it_and_frees_its_tag(self, client, session, pantry):
        bread = pantry["Bread flour"]
        client.post(f"/ingredients/{bread.id}", data={"action": "archive"})
        session.expire_all()
        bread = session.get(Ingredient, bread.id)
        assert bread.archived and bread.nfc_uid is None
        assert "Bread flour" not in [i.name for i in ingredient_service.all_ingredients(session)]
        assert "Bring back Bread flour" in client.get("/ingredients").text
        client.post(f"/ingredients/{bread.id}", data={"action": "restore"})
        session.expire_all()
        assert not session.get(Ingredient, bread.id).archived

    def test_giving_and_removing_a_tag_from_the_list(self, client, session, pantry):
        salt = pantry["Salt"]
        assert client.post(f"/ingredients/{salt.id}", data={"action": "tag"}).status_code == 400
        client.post("/api/sensors/tag", json={"uid": TAG})
        client.post(f"/ingredients/{salt.id}", data={"action": "tag"})
        session.expire_all()
        assert session.get(Ingredient, salt.id).nfc_uid == TAG
        client.post(f"/ingredients/{salt.id}", data={"action": "untag"})
        session.expire_all()
        assert session.get(Ingredient, salt.id).nfc_uid is None


class TestTheScalesMenuFollowsTheList:
    def menus(self, counter: Counter) -> list[list[str]]:
        """Each menu sent to the scale, as the names on it."""
        out, names = [], []
        for line in counter.sent:
            if line.split()[1] != "4440":
                continue
            body = counter.payload(line)
            page, pages, count = body[0], body[1], body[2]
            at = 3
            for _ in range(count):
                n = body[at + 1]
                names.append(body[at + 2:at + 2 + n].decode())
                at += 2 + n + 36
            if page == pages:
                out.append(names)
                names = []
        return out

    def test_it_is_sent_when_the_scale_is_first_heard_from(self, client, counter, pantry):
        counter.run(1.0)
        assert self.menus(counter) == [["Water", "Whole rye flour", "Bread flour", "Salt"]]

    def test_and_not_again_until_something_changes(self, client, counter, pantry):
        counter.run(1.0)
        counter.run(5.0)
        ingredient_service.mark_changed()          # a restart looks again, and finds nothing new
        counter.run(1.0)
        assert len(self.menus(counter)) == 1

    def test_a_change_made_while_the_scale_sleeps_goes_when_it_wakes(self, client, counter, pantry):
        counter.run(1.0)
        counter.scale.sleep()
        counter.t += 60
        client.post("/ingredients", data={"name": "Red rye malt"})
        assert len(self.menus(counter)) == 1
        counter.scale.wake()
        counter.run(1.0)
        assert self.menus(counter)[-1] == ["Water", "Whole rye flour", "Bread flour", "Salt", "Red rye malt"]

    def test_a_menu_the_scale_did_not_take_is_sent_again(self, client, counter, pantry):
        counter.scale_takes_names = False
        counter.run(3.0)
        assert len(self.menus(counter)) == 1       # refused once, and not offered five times a second
        counter.scale_takes_names = True
        counter.t += 61
        counter.run(1.0)
        assert len(self.menus(counter)) == 2
        counter.run(3.0)
        assert len(self.menus(counter)) == 2       # taken: that is the end of it

    def test_a_menu_lost_on_the_way_is_not_called_sent(self, client, session, counter, pantry):
        """What happened on the real board: the long lines never arrived whole,
        nothing answered, and the app had already written the menu down as sent."""
        counter.answers = False
        counter.run(3.0)
        assert len(self.menus(counter)) == 1
        assert not settings_store.get_setting(session, ingredient_service.SYNCED_KEY)
        counter.t += 20                            # no answer came
        counter.run(1.0)
        counter.answers = True
        counter.t += 61
        counter.run(1.0)
        assert len(self.menus(counter)) == 2
        session.expire_all()
        assert settings_store.get_setting(session, ingredient_service.SYNCED_KEY)

    def test_an_empty_notebook_never_empties_the_scale(self, client, counter):
        counter.run(2.0)
        assert counter.sent == []

    def test_the_figures_are_zeros_unless_switched_on(self, client, counter, pantry):
        counter.run(1.0)
        body = counter.payload(counter.sent[0])
        assert body[3:5] == b"\x01\x05" and body[5:10] == b"Water"
        assert body[10:13] == (1000).to_bytes(3, "little")                # per 100.0 g
        assert body[13:46] == bytes(33)
        client.post("/ingredients/figures", data={"on": "on"})
        counter.run(1.0)
        body = counter.payload([l for l in counter.sent if l.split()[1] == "4440"][-1])
        assert body[13:16] == (10).to_bytes(3, "little")                  # Water's 1.0 kcal


def test_the_ingredients_migration_seeds_the_list_and_keeps_every_feeding(tmp_path):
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

    def count(table: str) -> int:
        with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
            return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    alembic("upgrade", "8b41c7d2a9e0")  # the schema as 1.7.0 left it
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
    alembic("upgrade", "3d9f5a1c7b62")
    assert count("feeding") == 1 and count("jar") == 1
    with sqlite3.connect(tmp_path / "zakvaska.db") as conn:
        rows = conn.execute("SELECT name, role, position FROM ingredient ORDER BY position").fetchall()
    assert rows[:4] == [("Starter", "levain", 1), ("Water", "water", 2),
                        ("Bread flour", "flour", 3), ("Whole rye flour", "flour", 4)]
    assert len(rows) == 31 and all(len(name) <= 20 for name, _, _ in rows)
    alembic("downgrade", "8b41c7d2a9e0")
    assert count("feeding") == 1


def test_the_seed_list_in_the_migration_is_the_data_file():
    """Two copies of one list: the file a reader finds, and the migration
    that cannot depend on it. They must say the same thing."""
    import importlib.util

    from app.config import PROJECT_ROOT

    spec = importlib.util.spec_from_file_location(
        "ingredients_migration", PROJECT_ROOT / "migrations/versions/20261201_0900_ingredients.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    data = json.loads((PROJECT_ROOT / "app/data/baking_foods.json").read_text())
    assert [list(row) for row in module.STARTING_LIST] == data["foods"]
    assert data["columns"] == ["name", "role", *module.FIGURES]


class TestTheWrongJarOnTheCounter:
    OTHER = "04b1b2c3d4e5f7"

    @pytest.fixture
    def other(self, session) -> Jar:
        other = jar_service.create_jar(session, name="Soviet", origin=JarOrigin.PURCHASED)
        other.nfc_uid = self.OTHER
        session.commit()
        return other

    def test_it_stops_the_feed_and_says_so(self, client, counter, jar, other):
        client.post("/station/start", data={"jar_id": jar.id})
        counter.until("jar_on")
        client.post("/api/sensors/tag", json={"uid": self.OTHER})
        counter.scale.put(EMPTY + 180.0)
        counter.run(5.0)
        view = counter.view()
        assert view["step"] == "jar_on" and view["blocked"]
        assert view["note"] == "Wrong jar. That is Soviet. This feed is for Old Rye."
        assert [b["label"] for b in view["buttons"]] == ["It is Old Rye: carry on"]

    def test_a_tap_is_a_moment_and_the_stop_outlasts_it(self, client, session, counter, jar, other):
        jar.nfc_uid = TAG
        session.commit()
        client.post("/station/start", data={"jar_id": jar.id})
        counter.until("jar_on")
        client.post("/api/sensors/tag", json={"uid": self.OTHER})
        client.post("/api/sensors/tag", json={"uid": self.OTHER, "present": False})
        counter.scale.put(EMPTY + 180.0)
        counter.run(3.0)
        assert counter.view()["blocked"] and counter.step() == "jar_on"
        client.post("/api/sensors/tag", json={"uid": TAG})      # the right jar frees it
        assert not counter.view()["blocked"]
        counter.until("discard")

    def test_a_jar_tapped_just_before_picking_another(self, client, counter, jar, other):
        client.post("/api/sensors/tag", json={"uid": self.OTHER})
        client.post("/api/sensors/tag", json={"uid": self.OTHER, "present": False})
        client.post("/station/start", data={"jar_id": jar.id})
        assert counter.view()["blocked"]

    def test_a_node_on_wifi_says_it_too(self, client, session, counter, jar, other):
        from app.services import node_lines

        client.post("/station/start", data={"jar_id": jar.id})
        node_lines.take_tag(session, {"uid": self.OTHER})   # where a node's own lines land
        assert counter.view()["blocked"]

    def test_picking_one_jar_with_another_on_the_reader(self, client, counter, jar, other):
        client.post("/api/sensors/tag", json={"uid": self.OTHER})
        client.post("/station/start", data={"jar_id": jar.id})
        assert counter.view()["blocked"]

    def test_the_right_jars_own_tag_is_no_alarm(self, client, session, counter, jar, other):
        jar.nfc_uid = TAG
        session.commit()
        client.post("/api/sensors/tag", json={"uid": TAG})
        client.post("/station/start", data={"jar_id": jar.id})
        assert not counter.view()["blocked"]

    def test_saying_it_is_this_jar_is_written_down(self, client, session, counter, jar, other):
        client.post("/api/sensors/tag", json={"uid": self.OTHER})
        client.post("/station/start", data={"jar_id": jar.id})
        assert counter.press("this_jar").status_code == 200
        assert not counter.view()["blocked"]
        client.post("/api/sensors/tag", json={"uid": self.OTHER})   # still there: not asked twice
        assert not counter.view()["blocked"]
        log = json.loads(station.current().scale_log())
        assert log["overrides"] == [{"step": "clear", "expected": "Old Rye", "used": "Soviet"}]

    def test_nothing_is_saved_while_it_is_there(self, client, session, counter, jar, other):
        feed(counter, jar)
        client.post("/api/sensors/tag", json={"uid": self.OTHER})
        assert counter.press("save").status_code == 409
        assert session.scalars(select(Feeding)).all() == []


class TestATareMidFeed:
    """Scott, 2026-12-13: the scale's tare button, pressed by mistake at the
    flour, stopped the feed. The jar is still on the scale: what it read is
    carried on, and the step goes on where it was."""

    def test_the_flour_carries_on_after_the_scale_is_tared(self, client, session, counter, jar):
        client.post("/station/start", data={"jar_id": jar.id})
        counter.until("jar_on")
        counter.scale.put(EMPTY + 180.0)
        counter.until("discard")
        counter.scale.lift()
        counter.run(2.0)
        counter.scale.put(EMPTY + 30.0)
        counter.until("water")
        counter.scale.add(100.0, over=2.0)
        counter.until("mix")
        counter.run(1.4)
        counter.press("done")
        counter.until("flour")
        counter.scale.add(40.0, over=1.0)
        counter.run(2.0)
        counter.scale.tare()                                 # the button, by a floury thumb
        client.post("/api/sensors/scale", json={"type": "tare"})
        counter.run(2.0)
        view = counter.view()
        assert view["step"] == "flour" and not view["paused"]
        assert view["big"] == "40 g"
        counter.scale.add(60.0, over=1.0)
        counter.until("stir")
        assert station.current().flour_g == [pytest.approx(100.0, abs=0.5)]
        assert station.current().log["tared"] == [
            {"step": "flour", "g": pytest.approx(EMPTY + 170.0, abs=0.5)}
        ]

    def test_the_clear_steps_own_tare_still_zeroes_the_scale(self, client, counter, jar):
        counter.scale.zero = 12.0           # left tared under a spoon: reads -12 g
        counter.run(1.0)
        client.post("/station/start", data={"jar_id": jar.id})
        counter.until("jar_on")
        assert counter.tares == 1 and "tared" not in station.current().log


class TestTheTrace:
    def test_the_last_readings_can_be_looked_back_over(self, client, counter):
        counter.scale.put(300.0)
        counter.run(2.0)
        readings = client.get("/api/station/trace").json()["readings"]
        assert len(readings) >= 5 and readings[-1][1:] == [300.0, True]
        assert readings[0][0] > readings[-1][0]                     # oldest first


class TestSeenFromAcrossTheCounter:
    def start(self, client, jar):
        client.post("/station/start", data={"jar_id": jar.id}, follow_redirects=False)

    def test_the_voice_follows_the_tone_until_it_is_set(self, client, session, jar):
        self.start(client, jar)
        page = client.get("/station/feed").text
        assert 'data-voice="0"' in page and 'data-voice-set="0"' in page
        client.post("/station/tone", data={"on": "1"})
        assert 'data-voice="1"' in client.get("/station/feed").text
        client.post("/station/voice", data={"on": "0"})
        page = client.get("/station/feed").text
        assert 'data-voice="0"' in page and 'data-voice-set="1"' in page

    def test_the_page_has_its_gate_card_and_tick(self, client, session, jar):
        self.start(client, jar)
        page = client.get("/station/feed").text
        for part in ('id="st-gate"', 'id="st-banner"', 'id="st-done"', 'id="st-band"', 'id="st-togo"'):
            assert part in page

    def test_a_tap_on_the_card_goes_on(self, client, counter, jar):
        self.start(client, jar)
        assert counter.view()["phase"] == "banner"
        answer = counter.press("next")
        assert answer.status_code == 200 and answer.json()["session"]["phase"] == "measure"
        assert counter.press("next").status_code == 200       # a second tap is nothing

    def test_the_card_time_setting_reaches_the_feed(self, client, session, jar):
        settings_store.set_setting(session, station.BANNER_KEY, "6")
        session.commit()
        self.start(client, jar)
        assert station.current().banner_s == 6.0

    def test_the_flours_colour_comes_from_its_supply(self, client, session, counter, jar):
        rye = ingredient_service.create(session, name="Whole rye", role="flour")
        rye.colour = "#123456"
        jar.feed_flours[0].ingredient_id = rye.id
        session.commit()
        self.start(client, jar)
        feed = station.current()
        feed.step = station.Step.FLOUR
        assert counter.view()["look"]["colour"] == "#123456"


class TestAJarOnTheScaleStartsItsOwnFeed:
    """A jar's tag read with that jar standing on the scale starts its feed:
    starter in it is fed in the jar, an empty jar is fed as a clean one."""

    UID = "04aa11bb22cc33"

    @pytest.fixture
    def tagged(self, session, jar) -> Jar:
        jar_ident.assign(session, jar, self.UID)
        session.commit()
        return jar

    def put_on_and_read(self, counter: Counter, grams: float) -> None:
        counter.scale.put(grams)
        counter.client.post("/api/sensors/tag", json={"uid": self.UID})
        counter.run(3.0)

    def test_starter_in_it_asks_this_jar_or_a_clean_one(self, client, counter, tagged):
        before = client.get("/api/station/tap").json()["feed"]
        self.put_on_and_read(counter, EMPTY + 180.0)
        view = counter.view()
        # Scott, 2026-12-08: a hungry jar went straight into its own feed.
        assert view["step"] == "jar_on" and view["phase"] == "measure"
        assert [b["id"] for b in view["buttons"]] == ["way_same", "way_clean"]
        assert view["buttons"][0]["label"] == "Feed in Old Rye"
        assert view["question"] == (
            "Old Rye has 180 grams of starter in it. Put an empty jar on the scale for a"
            " clean jar, or press the scale twice to feed in this jar."
        )
        assert view["knock"].startswith("Hands full? Press the scale twice for this jar")
        assert client.get("/api/station/tap").json()["feed"] == before + 1
        # Nothing moves while it asks, however long the jar sits there.
        counter.run(10.0)
        assert counter.view()["step"] == "jar_on"

    def test_this_jar_is_fed_in_the_same_jar(self, client, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 180.0)
        counter.press("way_same")
        view = counter.view()
        assert view["mode"] == station.SAME and view["step"] == "discard" and view["phase"] == "banner"
        assert view["question"] is None
        counter.until("discard")
        counter.scale.lift()
        counter.run(2.0)
        counter.scale.put(EMPTY + 30.0)
        counter.until("water")
        assert station.current().starter_g == pytest.approx(30.0, abs=0.5)
        assert station.current().log["identified_by"] == "tag"
        assert station.current().log["asked"]["chose"] == station.SAME

    def test_a_clean_jar_waits_for_the_old_one_to_come_off(self, client, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 180.0)
        counter.press("way_clean")
        counter.until("jar_on")
        view = counter.view()
        assert view["mode"] == station.CLEAN
        assert view["note"] == "Take Old Rye off the scale, then put the clean, empty jar on."
        assert view["buttons"] == []  # not "it is empty": it is the old jar
        counter.run(5.0)
        assert counter.view()["step"] == "jar_on"
        counter.scale.lift()
        counter.run(2.0)
        counter.scale.put(EMPTY + 2.0)
        counter.until("starter")
        assert station.current().empty_g == pytest.approx(EMPTY + 2.0, abs=0.5)
        counter.scale.put(EMPTY + 2.0 + 30.0)
        counter.until("water")
        assert station.current().starter_g == pytest.approx(30.0, abs=0.5)

    # Scott, 2026-12-13: choosing this jar or a clean one took the mouse.
    def press_scale(self, counter: Counter, grams: float = 200.0) -> None:
        counter.scale.add(grams, over=0.1)
        counter.run(0.4)
        counter.scale.add(-grams, over=0.1)
        counter.run(0.4)

    def test_pressing_the_scale_twice_is_this_jar(self, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 180.0)
        self.press_scale(counter)
        assert counter.view()["step"] == "jar_on"       # one press is not it
        self.press_scale(counter)
        view = counter.view()
        assert view["mode"] == station.SAME and view["step"] == "discard"
        log = station.current().log
        assert log["asked"] == {"contents_g": 180.0, "chose": station.SAME, "by": "scale"}
        assert log["knocks"] == ["way_same"]

    def test_an_empty_jar_put_on_in_its_place_is_the_clean_jar(self, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 180.0)
        counter.scale.lift()
        counter.run(1.0)
        assert counter.view()["note"] == "Now put the empty jar on the scale. Or put Old Rye back."
        counter.scale.put(EMPTY + 6.0)                  # another jar of the same kind
        counter.run(4.0)
        view = counter.view()
        assert view["mode"] == station.CLEAN and view["step"] == "starter"
        assert view["banner"]["opening"] == "A clean jar, 418 g. Feeding Old Rye into it."
        assert station.current().empty_g == pytest.approx(EMPTY + 6.0, abs=0.5)
        assert station.current().log["asked"]["by"] == "scale"
        counter.scale.put(EMPTY + 6.0 + 30.0)
        counter.until("water")
        assert station.current().starter_g == pytest.approx(30.0, abs=0.5)

    def test_any_empty_jar_the_notebook_knows_will_do(self, session, counter, tagged):
        small = jar_service.create_jar(session, name="Spare", origin=JarOrigin.HOMEMADE)
        small.empty_g = 300.0
        session.commit()
        self.put_on_and_read(counter, EMPTY + 180.0)
        counter.scale.lift()
        counter.run(1.0)
        counter.scale.put(305.0)
        counter.run(4.0)
        assert counter.view()["step"] == "starter"
        assert station.current().empty_g == pytest.approx(305.0, abs=0.5)

    def test_the_old_jar_put_back_is_still_a_question(self, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 180.0)
        counter.scale.lift()
        counter.run(1.0)
        counter.scale.put(EMPTY + 180.0)
        counter.run(3.0)
        view = counter.view()
        assert view["step"] == "jar_on" and view["buttons"][0]["id"] == "way_same"
        self.press_scale(counter)
        self.press_scale(counter)
        assert counter.view()["step"] == "discard"

    def test_a_jar_that_weighs_like_no_empty_one_is_asked_about(self, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 180.0)
        counter.scale.lift()
        counter.run(1.0)
        counter.scale.put(EMPTY + 90.0)
        counter.run(4.0)
        view = counter.view()
        assert view["step"] == "jar_on" and view["note"].startswith("That does not weigh like")
        counter.press("way_clean")                      # it is one after all
        counter.run(3.0)
        view = counter.view()
        assert view["mode"] == station.CLEAN
        assert [b["id"] for b in view["buttons"]] == ["accept_jar"]   # not "take the old one off"

    def test_pressing_an_empty_scale_is_not_this_jar(self, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 180.0)
        counter.scale.lift()
        counter.run(2.0)
        self.press_scale(counter)
        self.press_scale(counter)
        assert counter.view()["step"] == "jar_on"

    def test_an_empty_jar_is_fed_as_a_clean_one(self, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 3.0)
        view = counter.view()
        assert view["mode"] == station.CLEAN and view["step"] == "starter"
        assert view["banner"]["opening"] == "Old Rye is empty. Feeding into it as a clean jar."
        assert station.current().empty_g == pytest.approx(EMPTY + 3.0)

    def test_the_tag_read_before_the_jar_settles_still_starts_it(self, counter, tagged):
        counter.client.post("/api/sensors/tag", json={"uid": self.UID})
        counter.run(2.0)
        assert station.current() is None          # nothing on the scale yet
        counter.scale.put(EMPTY + 120.0, over=2.0)
        counter.run(4.0)
        assert counter.view()["mode"] == station.SAME

    @pytest.mark.parametrize("grams", [EMPTY - 45.0, 5.0])
    def test_lighter_than_the_jar_or_nothing_on_the_scale_starts_nothing(self, counter, tagged, grams):
        self.put_on_and_read(counter, grams)
        assert station.current() is None

    def test_a_jar_never_weighed_empty_starts_nothing(self, session, counter, tagged):
        tagged.empty_g = None
        session.commit()
        self.put_on_and_read(counter, 600.0)
        assert station.current() is None

    def test_one_tap_one_feed_and_never_over_one_under_way(self, client, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 180.0)
        first = station.current()
        client.post("/station/cancel")
        counter.run(3.0)                          # the same tag, still there
        assert station.current() is None
        client.post("/api/sensors/tag", json={"uid": self.UID, "present": False})
        counter.run(0.4)
        self.put_on_and_read(counter, EMPTY + 180.0)   # lifted and put back: a new tap
        assert station.current() is not None and station.current() is not first
        again = station.current()
        self.put_on_and_read(counter, EMPTY + 180.0)
        assert station.current() is again

    def test_the_picker_goes_to_it(self, client, counter, tagged):
        self.put_on_and_read(counter, EMPTY + 180.0)
        assert client.get("/station", follow_redirects=False).headers["location"] == "/station/feed"
