"""docs/feed-flow.md, row by row: the rows this file adds to what
`test_station.py` and `test_station_routes.py` already hold.

Table C is a jar on the scale with no feed under way: it either starts its
feed or the baker is told why not, in words, on whatever page is open. The
D rows here are the questions that used to need a finger on the screen and
now take the scale pressed twice.
"""

from __future__ import annotations

import pytest

from app.models import Feeding
from app.services import jar_ident, station
from app.services import jars as jar_service

from app.models.enums import JarOrigin
from tests.test_station_routes import EMPTY, Counter, _fresh_station, counter, jar  # noqa: F401

UID = "04aa11bb22cc33"


@pytest.fixture
def tagged(session, jar):  # noqa: F811
    jar_ident.assign(session, jar, UID)
    session.commit()
    return jar


def note(client) -> str | None:
    return client.get("/api/station/tap").json()["note"]


def waiting(client) -> dict | None:
    return client.get("/api/station/state").json()["waiting"]


def press_twice(counter: Counter) -> None:  # noqa: F811
    counter.run(1.4)
    for _ in range(2):
        counter.scale.add(300.0, over=0.1)
        counter.run(0.4)
        counter.scale.add(-300.0, over=0.1)
        counter.run(0.6)


def read_tag(counter: Counter) -> None:  # noqa: F811
    counter.client.post("/api/sensors/tag", json={"uid": UID})


class TestAJarThatIsKnownIsNeverMetWithSilence:
    def test_c1_nothing_known_says_nothing(self, client, counter, tagged):
        counter.run(3.0)
        assert note(client) is None and waiting(client) is None

    def test_c6_the_scale_switched_on_under_the_jar(self, client, counter, tagged):
        """2026-12-15 23:25: tag read, scale at zero, and the app did nothing."""
        counter.scale.put(0.0)
        read_tag(counter)
        counter.run(1.0)
        assert "put it on the scale" in note(client)
        counter.run(3.0)
        assert "the scale reads zero" in note(client) and "lift the jar off" in note(client)
        assert waiting(client)["reason"] == "zero" and waiting(client)["jar"] == "Old Rye"
        assert station.current() is None

    def test_c10_lifted_off_a_scale_zeroed_under_it_the_scale_is_zeroed(self, client, counter, tagged):
        counter.scale.put(EMPTY + 180.0)
        counter.run(2.0)
        counter.scale.tare()                      # switched on under the jar
        counter.run(0.4)
        read_tag(counter)
        counter.run(3.0)
        assert waiting(client)["reason"] == "zero"
        before = counter.tares
        counter.scale.lift()                      # reads minus the jar
        read_tag(counter)                         # the node repeats what it holds
        counter.run(3.0)
        assert counter.tares == before + 1
        counter.scale.put(EMPTY + 180.0)          # and back: now it reads true
        read_tag(counter)
        counter.run(3.0)
        assert station.current() is not None and station.current().jar_name == "Old Rye"

    def test_c10_never_without_a_jar_known(self, counter, tagged):
        counter.scale.put(500.0)
        counter.run(2.0)
        counter.scale.tare()
        counter.scale.lift()
        counter.run(6.0)
        assert counter.tares == 0

    def test_c7_the_scale_is_asleep(self, client, counter, tagged):
        read_tag(counter)                         # no reading has ever come
        assert waiting(client)["reason"] == "asleep"
        assert "wake it" in note(client)

    def test_c5_lighter_than_the_jar(self, client, counter, tagged):
        counter.scale.put(EMPTY - 60.0)
        read_tag(counter)
        counter.run(3.0)
        assert waiting(client)["reason"] == "too_light" and station.current() is None

    def test_c8_never_weighed_empty(self, client, session, counter, tagged):
        tagged.empty_g = None
        session.commit()
        counter.scale.put(600.0)
        read_tag(counter)
        counter.run(3.0)
        assert waiting(client)["reason"] == "no_empty" and "Pick it below" in note(client)

    def test_c9_it_stops_when_the_tag_has_been_gone_a_while(self, client, counter, tagged):
        counter.scale.put(0.0)
        read_tag(counter)
        counter.run(3.0)
        assert note(client)
        counter.client.post("/api/sensors/tag", json={"uid": UID, "present": False})
        counter.run(station.TAG_START_S + 2.0)
        assert note(client) is None

    def test_a_jar_left_standing_on_the_reader_is_still_armed(self, client, counter, tagged):
        """The tag read long before the scale woke: the feed still starts."""
        read_tag(counter)
        counter.t += 30.0
        read_tag(counter)                         # still there
        counter.t += 30.0
        read_tag(counter)
        counter.scale.put(EMPTY + 180.0)
        counter.run(3.0)
        assert station.current() is not None

    def test_the_lid_does_not_make_it_another_jar(self, counter, tagged):
        """Feed 94: weighed with its lid (26 g), the empty jar was refused."""
        counter.scale.put(EMPTY - 26.0)
        read_tag(counter)
        counter.run(3.0)
        assert station.current() is not None and station.current().mode == station.CLEAN


class TestC14NoTagRead:
    def fed(self, session, jar, total=180.0):
        from datetime import datetime, timedelta, timezone

        jar_service.log_feeding(
            session, jar, fed_at=datetime.now(timezone.utc) - timedelta(hours=8),
            starter_g=30.0, flour_g=(total - 30.0) / 2, water_g=(total - 30.0) / 2,
            source=station.SOURCE_SCALE,
        )
        session.commit()

    def test_the_one_jar_that_weighs_this_starts_its_feed(self, client, session, counter, jar):  # noqa: F811
        """2026-12-15 23:32: Old Rye stood on the scale at 866 g, a gram off
        its last feed, its tag out of the reader's reach, and nothing happened."""
        self.fed(session, jar)
        counter.scale.put(EMPTY + 181.0)
        counter.run(3.0)
        assert station.current() is None          # the tag is given its moment
        counter.run(3.0)
        feed = station.current()
        assert feed is not None and feed.jar_name == "Old Rye"
        assert feed.log["identified_by"] == "weight" and feed.log["started"] == "weight_on_scale"
        assert feed.asking is not None            # asked, never assumed

    def test_cancelled_it_does_not_come_straight_back(self, client, session, counter, jar):  # noqa: F811
        self.fed(session, jar)
        counter.scale.put(EMPTY + 181.0)
        counter.run(6.0)
        client.post("/station/cancel")
        counter.run(10.0)
        assert station.current() is None

    def test_something_no_jar_weighs_is_said_not_guessed(self, client, session, counter, jar):  # noqa: F811
        self.fed(session, jar)
        counter.scale.put(EMPTY + 300.0)
        counter.run(6.0)
        assert station.current() is None
        assert waiting(client)["reason"] == "no_tag" and "No tag was read" in note(client)
        counter.scale.lift()
        counter.run(1.0)
        assert note(client) is None

    def test_two_jars_too_alike_are_not_guessed_between(self, client, session, counter, jar):  # noqa: F811
        other = jar_service.create_jar(
            session, name="Wheat DIY", origin=JarOrigin.HOMEMADE, flour_type="wheat"
        )
        other.empty_g = EMPTY + 3.0
        self.fed(session, jar)
        self.fed(session, other)
        counter.scale.put(EMPTY + 181.0)
        counter.run(6.0)
        assert station.current() is None and waiting(client)["reason"] == "no_tag"

    def test_a_light_thing_on_the_scale_is_nobodys_business(self, client, counter, jar):  # noqa: F811
        counter.scale.put(60.0)
        counter.run(8.0)
        assert note(client) is None

    def test_a_tag_read_first_wins(self, client, session, counter, tagged):
        self.fed(session, tagged)
        counter.scale.put(EMPTY + 181.0)
        read_tag(counter)
        counter.run(3.0)
        assert station.current().log["identified_by"] == "tag"


class TestTheScalePressedTwiceIsTheButton:
    def test_d11_something_still_on_it_is_the_jar(self, client, counter, jar):  # noqa: F811
        counter.scale.put(EMPTY + 180.0)
        counter.run(2.0)
        client.post("/station/start", data={"jar_id": jar.id})
        counter.run(3.0)
        assert counter.view()["step"] == "clear"
        press_twice(counter)
        assert counter.view()["step"] in ("jar_on", "discard")
        assert station.current().log["skipped_clear"] is True

    def test_d16_a_heavy_clean_jar_is_empty(self, client, counter, jar):  # noqa: F811
        client.post("/station/start", data={"jar_id": jar.id, "mode": "clean"})
        counter.until("jar_on")
        counter.scale.put(EMPTY + 60.0)
        counter.run(4.0)
        assert "Press the scale twice" in counter.view()["note"]
        press_twice(counter)
        assert counter.view()["step"] == "starter"
        assert station.current().empty_g == pytest.approx(EMPTY + 60.0, abs=1.0)

    def test_d16_within_a_lid_of_it_is_not_asked_at_all(self, client, counter, jar):  # noqa: F811
        client.post("/station/start", data={"jar_id": jar.id, "mode": "clean"})
        counter.until("jar_on")
        counter.scale.put(EMPTY + 26.0)
        counter.run(5.0)
        assert counter.view()["step"] == "starter"

    def test_d7_an_unknown_jar_at_the_question_is_a_clean_one(self, client, counter, tagged):
        counter.scale.put(EMPTY + 180.0)
        read_tag(counter)
        counter.run(3.0)
        assert station.current().asking is not None
        counter.scale.lift()
        counter.run(1.5)
        counter.scale.put(EMPTY + 90.0)           # like no empty jar it knows
        counter.run(4.0)
        assert "press the scale twice" in counter.view()["question"]
        press_twice(counter)
        feed = station.current()
        assert feed.mode == station.CLEAN and feed.step.value == "starter"

    def test_a_single_press_is_never_enough(self, client, counter, jar):  # noqa: F811
        client.post("/station/start", data={"jar_id": jar.id, "mode": "clean"})
        counter.until("jar_on")
        counter.scale.put(EMPTY + 60.0)
        counter.run(4.0)
        counter.scale.add(300.0, over=0.1)
        counter.run(0.4)
        counter.scale.add(-300.0, over=0.1)
        counter.run(5.0)
        assert counter.view()["step"] == "jar_on"
