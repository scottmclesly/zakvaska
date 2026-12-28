"""Cheese and kefir: the amounts, the timeline, the salt, and how a batch is
said to be doing."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from app.models.alert import Alert
from app.models.cheese import Cheese, CheeseIngredientUse
from app.models.enums import AlertKind, BakeStatus
from app.models.ingredient import Ingredient
from app.services import alerts as alert_service
from app.services import bakeplan, cheese, kitchen_clock, measures, push, settings_store, supplies

NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _litres(session):
    """These speak litres; the gallons have tests of their own
    (tests/test_volume_units.py)."""
    settings_store.set_setting(session, "volume_unit", measures.LITRE)
    session.commit()


def mix(**changed) -> cheese.Mix:
    return cheese.Mix(**{"salt_pct": 1.0, **changed})


def kefir(**changed) -> cheese.Mix:
    return cheese.Mix(**{"kind": "kefir", "culture": "grains", "culture_per_l": 60.0, "litres": 1.0, **changed})


def made(session, one=None, *, at=NOW, upto=None) -> Cheese:
    """A batch begun at `at`, with every step before `upto` done on time and
    `upto` itself running."""
    one = one or mix()
    found = cheese.start_from_plan(session, one, bakeplan.forward(cheese.specs(one), at), now=at)
    if upto:
        for step in found.stage_logs:
            step.actual_start = step.planned_start
            if step.step_key == upto:
                break
            step.actual_end = step.planned_end
    session.flush()
    return found


class TestAmounts:
    def test_five_gallons_of_milk(self):
        litres = measures.parse_volume("5 gal", measures.LITRE)
        assert litres == pytest.approx(18.93, abs=0.01)
        by_name = {line.name: line for line in cheese.lines(mix(litres=litres))}
        assert by_name["Milk"].litres == litres
        assert by_name["Kefir"].grams == pytest.approx(1893, abs=1)

    @pytest.mark.parametrize(("text", "unit", "litres"), [
        ("4", measures.LITRE, 4), ("2.5 l", measures.LITRE, 2.5), ("4.12 kg", measures.LITRE, 4),
        ("1", measures.GALLON, 3.785), ("3 qt", measures.LITRE, 2.839), ("", measures.LITRE, None),
    ])
    def test_milk_is_read_as_it_is_said(self, text, unit, litres):
        found = measures.parse_volume(text, unit)
        assert found is None if litres is None else found == pytest.approx(litres, abs=0.01)

    @pytest.mark.parametrize("text", ["-2 l", "some", "5 jugs"])
    def test_nonsense_is_not_a_volume(self, text):
        with pytest.raises(ValueError):
            measures.parse_volume(text)

    def test_the_salt_waits_for_the_curd_and_follows_it(self, session):
        batch = made(session, mix(salt_pct=1.5), upto="cheese_salt")
        salt = lambda: next(line for line in cheese.lines(batch) if line.name == "Salt")  # noqa: E731
        assert salt().grams is None
        cheese.set_curd(session, batch, curd_g=1076.0, whey_l=3.0, salt_pct=1.5)
        assert salt().grams == pytest.approx(16.14)

    def test_the_yield_is_of_the_milk(self, session):
        batch = made(session, mix(litres=4.0))
        assert cheese.yield_of(batch) is None
        cheese.set_curd(session, batch, curd_g=618.0, whey_l=None, salt_pct=1.0)
        assert cheese.yield_of(batch).percent == pytest.approx(15)
        assert cheese.yield_of(batch).per_l_g == pytest.approx(154.5)

    @pytest.mark.parametrize("wrong", [
        {"curd_g": 9000.0}, {"curd_g": 0.0}, {"whey_l": 40.0}, {"salt_pct": 30.0},
    ])
    def test_a_slip_of_the_hand_is_refused(self, session, wrong):
        with pytest.raises(ValueError):
            cheese.set_curd(session, made(session), **{"curd_g": None, "whey_l": None, "salt_pct": 1.0, **wrong})

    def test_how_many_vessels(self):
        assert cheese.vessels(mix()) is None
        assert cheese.vessels(mix(litres=19, vessel_l=6)) == 4


class TestTimeline:
    def keys(self, one):
        return [step.key for step in cheese.specs(one)]

    def test_only_the_steps_that_were_chosen(self):
        plain = ["cheese_mix", "cheese_set", "cheese_ladle", "cheese_drain", "cheese_chill"]
        assert self.keys(mix(salt_pct=0)) == plain
        assert "cheese_salt" in self.keys(mix(salt_pct=0, flavour="garlic"))
        assert self.keys(mix(warm_c=48.0, pressed=True)) == [
            "cheese_mix", "cheese_set", "cheese_warm", "cheese_ladle", "cheese_drain",
            "cheese_salt", "cheese_press", "cheese_chill",
        ]
        assert self.keys(kefir()) == ["kefir_mix", "kefir_ferment", "kefir_strain", "kefir_chill"]

    def test_a_warmed_curd_can_cool_in_its_whey(self):
        keys = self.keys(mix(warm_c=48.0, cool_min=180))
        assert keys[2:5] == ["cheese_warm", "cheese_cool", "cheese_ladle"]
        cooling = next(step for step in cheese.specs(mix(warm_c=48.0, cool_min=180)) if step.key == "cheese_cool")
        assert (cooling.duration_min, cooling.hands_on, cooling.temp_c) == (180, False, None)
        # Nothing was warmed, so nothing cools.
        assert "cheese_cool" not in self.keys(mix(cool_min=180))

    def test_ten_degrees_warmer_takes_half_the_time(self):
        def hours(one):
            return cheese.specs(one)[1].duration_min / 60

        assert hours(mix(temp_c=22)) == 16
        assert hours(mix(temp_c=32)) == pytest.approx(8, abs=0.02)
        # The baker's own hours are at the temperature it stands at.
        assert hours(mix(temp_c=18, set_h=30)) == pytest.approx(30, abs=0.02)

    def test_the_written_steps_run_on_from_each_other(self, session):
        steps = made(session, mix(warm_c=48.0, pressed=True)).stage_logs
        for one, after in zip(steps, steps[1:], strict=False):
            assert one.planned_end == after.planned_start


class TestState:
    def at(self, session, batch, key, hours):
        return cheese.state_of(session, batch, now=batch.step(key).actual_start + timedelta(hours=hours))

    def test_the_hours_alone(self, session):
        batch = made(session, upto="cheese_set")  # 16 h at 22 °C
        assert self.at(session, batch, "cheese_set", 1).label == "Just started"
        assert self.at(session, batch, "cheese_set", 8).key == "setting"
        assert self.at(session, batch, "cheese_set", 15).label == "Ready to drain"
        assert self.at(session, batch, "cheese_set", 28).key == "over"

    @pytest.mark.parametrize(("read", "key"), [
        ({"ph": 5.2}, "setting"), ({"ph": 4.6}, "ready"), ({"ph": 4.0}, "over"),
        ({"look": "liquid"}, "setting"), ({"look": "clean"}, "ready"), ({"look": "split"}, "over"),
        ({"taste": "balanced"}, "ready"),
        # The acidity is a measurement, the look is not.
        ({"ph": 5.2, "look": "clean"}, "setting"),
    ])
    def test_a_reading_beats_the_clock(self, session, read, key):
        batch = made(session, upto="cheese_set")
        at = batch.step("cheese_set").actual_start + timedelta(hours=10)
        cheese.add_check(session, batch, now=at, **read)
        assert cheese.state_of(session, batch, now=at).key == key

    def test_a_curd_to_be_warmed_is_cut_sooner(self, session):
        batch = made(session, mix(warm_c=48.0), upto="cheese_set")
        at = batch.step("cheese_set").actual_start + timedelta(hours=10)
        cheese.add_check(session, batch, now=at, ph=4.8)
        assert cheese.state_of(session, batch, now=at).label == "Ready to warm"

    def test_still_liquid_moves_everything_after_it(self, session):
        batch = made(session, upto="cheese_set")
        step = batch.step("cheese_set")
        at = step.actual_start + timedelta(hours=16)
        cheese.add_check(session, batch, now=at, look="liquid")
        assert step.planned_end > at + timedelta(minutes=50)
        assert batch.step("cheese_ladle").planned_start == step.planned_end

    def test_a_cooler_room_takes_longer(self, session):
        batch = made(session, upto="cheese_set")
        step = batch.step("cheese_set")
        before = step.planned_end
        cheese.add_check(session, batch, now=step.actual_start + timedelta(hours=1), temp_c=18.0)
        assert step.planned_end > before + timedelta(hours=3)

    def test_too_hot_a_curd_is_said(self, session):
        batch = made(session, mix(warm_c=48.0), upto="cheese_warm")
        at = batch.step("cheese_warm").actual_start + timedelta(minutes=20)
        cheese.add_check(session, batch, now=at, temp_c=56.0)
        assert "tough" in cheese.state_of(session, batch, now=at).todo

    def test_cooling_goes_by_the_clock_until_a_thermometer_says(self, session):
        batch = made(session, mix(warm_c=48.0, cool_min=180), upto="cheese_cool")
        at = batch.step("cheese_cool").actual_start + timedelta(hours=1)
        state = cheese.state_of(session, batch, now=at)
        assert (state.label, state.tone, state.temp_c, state.vessel) == ("Cooling", "working", None, "curd")
        cheese.add_check(session, batch, now=at, temp_c=35.0)
        assert cheese.state_of(session, batch, now=at).label == "Cooling"
        cheese.add_check(session, batch, now=at, temp_c=24.0)
        assert cheese.state_of(session, batch, now=at).label == "Cool enough?"
        late = cheese.state_of(session, batch, now=at + timedelta(hours=6))
        assert (late.label, late.tone) == ("Ladle it out", "over")

    def test_spoiled_ends_it(self, session):
        batch = made(session, upto="cheese_set")
        cheese.add_check(session, batch, now=NOW, spoiled=True)
        assert cheese.state_of(session, batch, now=NOW).label == "Throw it out"

    def test_an_empty_check_is_refused(self, session):
        with pytest.raises(ValueError):
            cheese.add_check(session, made(session), now=NOW, look=None, spoiled=False)

    def test_it_keeps_a_few_days_and_fewer_with_garlic(self, session):
        for flavour, days in ((None, 6), ("garlic", 4)):
            batch = made(session, mix(flavour=flavour), upto="cheese_chill")
            assert cheese.keeps_until(batch) - batch.step("cheese_chill").actual_start == timedelta(days=days)
        assert cheese.keeps_until(made(session)) is None

    @pytest.mark.parametrize("one", [mix(warm_c=48.0, pressed=True), kefir()])
    def test_every_moment_has_a_state_and_a_drawing(self, session, one):
        drawn = set()
        for step in cheese.specs(one):
            batch = made(session, one, upto=step.key)
            for hours in (0, 1, 20, 400):
                state = self.at(session, batch, step.key, hours)
                assert state.label
                assert state.x is None or 0 <= state.x <= 1
                drawn.add(state.vessel)
        assert drawn <= {"milk", "set", "curd", "drain", "press", "made", "jar", "bottle"}


class TestAlertsAndClock:
    def test_a_step_is_called_once_and_told_plainly(self, client, session):
        batch = made(session, upto="cheese_drain")
        due = batch.step("cheese_drain").planned_end
        alert_service.reconcile(session, due)
        alert_service.reconcile(session, due + timedelta(minutes=1))
        fired = list(alert_service.showing(session, due + timedelta(minutes=1)))
        assert [one.kind for one in fired] == [AlertKind.CHEESE_DUE]
        assert fired[0].url == f"/cheese/{batch.id}"
        message = push.message_for(fired[0], tz=UTC, temp_unit="F", base_url=None)
        assert message.title.startswith("Cheese: ")

    def test_the_banner_says_what_it_is(self, client, session):
        batch = made(session, at=datetime.now(UTC) - timedelta(hours=17), upto="cheese_set")
        alert_service.reconcile(session, datetime.now(UTC))
        session.commit()
        page = client.get("/partials/alerts").text
        assert "cheese step due" in page and f'href="/cheese/{batch.id}"' in page
        assert "feed" not in page.lower()

    def test_an_archived_one_goes_quiet(self, session):
        made(session).archived = True
        session.flush()
        alert_service.reconcile(session, NOW)
        assert session.query(Alert).count() == 0

    def test_it_is_on_the_kitchen_clock(self, client):
        began = client.post("/cheese/start", data={"kind": "cheese"}, follow_redirects=False)
        url = began.headers["location"]
        card = client.get("/").text.split('class="card kitchen-clock"')[1].split("</section>")[0]
        assert f'<a class="clock-open" href="{url}"' in card and "is-cheese" in card
        assert any(one.__name__ == "_cheeses" for one in kitchen_clock._SOURCES)


def test_it_takes_what_it_used_from_the_cupboard(session):
    milk, salt = Ingredient(name="Milk"), Ingredient(name="Salt")
    session.add_all([milk, salt])
    session.flush()
    batch = made(session, mix(litres=4.0))
    assert [use.grams for use in session.query(CheeseIngredientUse)] == [4120]
    cheese.set_curd(session, batch, curd_g=600.0, whey_l=None, salt_pct=1.0)
    assert supplies.usage(session)[salt.id][0][1] == 6
    assert supplies.usage(session)[milk.id][0][1] == 4120


class TestPages:
    def walk(self, client, session, data):
        url = client.post("/cheese/start", data=data, follow_redirects=False).headers["location"]
        batch = session.query(Cheese).one()
        for step in batch.stage_logs:
            assert client.post(f"{url}/stages/{step.id}/start").status_code == 200
            page = client.get(url)
            assert page.status_code == 200
            if step.step_key in cheese.SETTING:
                assert "How is it?" in page.text
                assert client.post(f"{url}/checks", data={"look": "clean", "temp": "72"}).status_code == 200
                assert client.post(f"{url}/checks", data={}).status_code == 400
                assert client.post(f"{url}/checks", data={"ph": "12"}).status_code == 400
            if step.step_key == "cheese_salt":
                assert "Weigh the curd first" in page.text
                assert client.post(f"{url}/curd", data={"grams": "9 kg"}).status_code == 400
                saved = client.post(f"{url}/curd", data={"grams": "600 g", "whey": "3 l", "salt": "1.5"})
                assert "9 g" in saved.text
            client.post(f"{url}/stages/{step.id}/end")
        assert "Record the result" in client.get(url).text
        client.post(f"{url}/result", data={"rating": "4", "next_time": "less salt"})
        session.expire_all()
        assert batch.status is BakeStatus.DONE
        assert "less salt" in client.get("/cheese").text
        return batch

    def test_a_pressed_cheese_from_the_planner_to_the_verdict(self, client, session):
        page = client.get("/cheese/new")
        assert page.status_code == 200 and 'class="is-cheese"' in page.text
        batch = self.walk(client, session, {
            "kind": "cheese", "culture": "kefir", "was_culture": "kefir", "was_kind": "cheese",
            "litres": "4 l", "warm": "1", "pressed": "1", "was_pressed": "1", "salt_pct": "1.5", "flavour": "garlic",
        })
        assert (batch.curd_g, batch.whey_l, batch.warm_c, batch.flavour) == (600, 3, 48, "garlic")
        assert round(batch.checks[0].temp_c, 1) == 22.2
        again = client.get(f"/cheese/new?again={batch.id}").text
        assert 'value="garlic"' in again and "Press" in again

    def test_cooled_in_the_whey_is_chosen_on_the_form_and_kept(self, client, session):
        asked = {"kind": "cheese", "coagulant": "kefir", "was_coagulant": "kefir", "was_kind": "cheese",
                 "litres": "4 l", "warm": "1", "warm_min": "3 h", "cool_min": "2 h"}
        page = client.get("/cheese/new/form", params=asked).text
        assert "Cool in the whey" in page and 'name="cool_min" id="cheese-cool" value="2 h"' in page
        client.post("/cheese/start", data=asked)
        batch = session.query(Cheese).one()
        assert (batch.warm_min, batch.cool_min, batch.step("cheese_cool").planned_min) == (180, 120, 120)
        again = client.get(f"/cheese/new?again={batch.id}").text
        assert 'id="cheese-cool" value="2 h"' in again
        # Emptied, it is not cooled; and unwarmed, the field is not there.
        assert "Cool in the whey" not in client.get("/cheese/new/form", params={**asked, "cool_min": ""}).text
        assert "cheese-cool" not in client.get("/cheese/new/form", params={**asked, "warm": "0"}).text
        running = batch.step("cheese_cool")
        for step in batch.stage_logs[:running.seq]:
            step.actual_start, step.actual_end = step.planned_start, step.planned_end
        running.actual_start = running.planned_start
        session.commit()
        assert 'name="temp"' in client.get(f"/cheese/{batch.id}").text

    def test_kefir_has_no_curd(self, client, session):
        batch = self.walk(client, session, {"kind": "kefir"})
        assert batch.culture == "grains" and batch.salt_pct == 0
        page = client.get(f"/cheese/{batch.id}").text
        assert "Drained curd" not in page and "Salt" not in page
        assert client.post(f"/cheese/{batch.id}/curd", data={"grams": "600 g"}).status_code == 409

    def test_changing_what_is_made_brings_its_own_amounts(self, client):
        page = client.get("/cheese/new/form", params={
            "kind": "kefir", "was_kind": "cheese", "culture": "kefir", "was_culture": "kefir",
            "culture_per_l": "100", "litres": "9 l", "set_h": "30",
        }).text
        assert re.search(r'id="cheese-culture_per_l"[^>]*value="50 g"', page)
        assert "cheese-salt" not in page

    def test_pressing_brings_its_own_salt_and_the_bakers_own_stays(self, client):
        def salt(**params):
            page = client.get("/cheese/new/form", params={"kind": "cheese", "was_kind": "cheese", **params}).text
            return re.search(r'id="cheese-salt"[^>]*value="([^"]*)"', page)[1], "very salty" in page

        assert salt(pressed="1", was_pressed="0", salt_pct="1") == ("1.5", False)
        assert salt(pressed="1", was_pressed="1", salt_pct="4") == ("4", True)

    @pytest.mark.parametrize("query", [
        "litres=abc", "at=never", "offset=1e99", "again=999", "kind=x&culture=y", "temp=nan", "litres=1e999",
        "kind=kefir&culture=buttermilk", "warm=1&warm_c=900", "drain_h=-3", "salt_pct=99",
    ])
    def test_nonsense_does_not_take_the_planner_away(self, client, query):
        assert client.get(f"/cheese/new?{query}").status_code == 200

    def test_starting_does_not_ring_for_what_was_just_started(self, client, session):
        client.post("/cheese/start", data={"kind": "cheese"})
        assert alert_service.showing(session, datetime.now(UTC)) == []

    def test_only_cheese_wears_milk_white(self, client):
        assert '<html lang="en" class="is-cheese">' in client.get("/cheese").text
        for path in ("/bakes", "/kvas"):
            assert "is-cheese" not in client.get(path).text

    def test_a_check_can_be_taken_back(self, client, session):
        batch = made(session, at=datetime.now(UTC) - timedelta(hours=8), upto="cheese_set")
        planned = batch.step("cheese_set").planned_end
        cheese.add_check(session, batch, now=datetime.now(UTC), look="clean")
        session.commit()
        client.post(f"/cheese/{batch.id}/checks/{batch.checks[0].id}/undo")
        session.expire_all()
        assert batch.checks == []
        assert abs(batch.step("cheese_set").planned_end - planned) <= timedelta(minutes=1)


def test_the_chat_opens_on_the_batch_it_was_asked_from(client, session):
    from app.services.assistant import chat, tools

    batch = made(session, upto="cheese_set")
    cheese.add_check(session, batch, now=NOW, ph=5.0)
    cheese.set_curd(session, batch, curd_g=600.0, whey_l=None, salt_pct=1.0)
    session.commit()
    assert f"/assistant/launcher?cheese_id={batch.id}" in client.get(f"/cheese/{batch.id}").text
    assert f"About {batch.label}" in client.get(f"/assistant/chat?cheese_id={batch.id}").text
    about = chat.open_chat(session, None, cheese_id=batch.id)
    assert about.cheese_id == batch.id
    assert f"cheese_id {batch.id}" in chat.system_prompt(session, about)
    read = tools.get_cheese(tools.context(session, NOW), {"cheese_id": batch.id})
    assert read["checks"][0]["ph"] == 5.0
    assert read["coagulant"] == "Kefir" and read["milk"].endswith("of milk")
    assert len(read["steps"]) == len(batch.stage_logs)


class TestRightNow:
    def test_it_is_on_the_batch_and_not_on_the_section(self, client, session):
        batch = made(session, upto="cheese_set")
        session.commit()
        section = client.get("/cheese").text
        assert f'href="/cheese/{batch.id}"' in section and "Right now" not in section
        page = client.get(f"/cheese/{batch.id}").text
        assert page.count("Right now") == 1 and "data-counter-on" in page

    def test_a_finished_one_says_how_long_it_keeps_and_what_is_left(self, client, session):
        batch = made(session, upto="cheese_chill")
        batch.stage_logs[-1].actual_start = datetime.now(UTC) - timedelta(hours=4)
        batch.stage_logs[-1].actual_end = datetime.now(UTC)
        session.commit()
        client.post(f"/cheese/{batch.id}/finish", data={"status": "done"})
        page = client.get(f"/cheese/{batch.id}").text
        now = page.split("Right now", 1)[1].split("</section>", 1)[0]
        assert "Keeps until" in now and "Record the result" in now
        for once in ("Keeps until", "Record the result", "Make it again"):
            assert page.count(once) == 1, once
        client.post(f"/cheese/{batch.id}/result", data={"rating": "4"})
        page = client.get(f"/cheese/{batch.id}").text
        assert "Make it again" in page.split("Right now", 1)[1].split("</section>", 1)[0]
        assert page.count("Make it again") == 1

    def test_every_cheese_to_make_shows_at_once(self, client, session):
        from app.services import cheese_recipes

        cheese_recipes.seed(session)
        session.commit()
        page = client.get("/cheese").text
        assert 'class="recipe-grid"' in page and "data-shelf-step" not in page
        assert page.count('class="card recipe-card') == 9
        assert "data-shelf-step" in client.get("/recipes").text
