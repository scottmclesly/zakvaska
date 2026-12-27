"""Kvas: the ratios, the timeline, and how a brew is said to be doing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.models.alert import Alert
from app.models.brew import Brew, BrewIngredientUse
from app.models.enums import AlertKind, BakeStatus, BubbleLevel
from app.models.ingredient import Ingredient
from app.services import alerts as alert_service
from app.services import bakeplan, followalong, kitchen_clock, kvas, measures, push, settings_store, supplies

NOW = datetime(2026, 12, 25, 15, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _litres(session):
    """These speak litres; the gallons have tests of their own
    (tests/test_volume_units.py)."""
    settings_store.set_setting(session, "volume_unit", measures.LITRE)
    session.commit()


def mix(**changed) -> kvas.Mix:
    return kvas.Mix(**{"grist_per_l": 144, "sugar_per_l": 50, "culture_per_l": 1, **changed})


def brewed(session, *, at=NOW, upto=None, **changed) -> Brew:
    """A brew begun at `at`, with every step before `upto` done on time and
    `upto` itself running."""
    made = mix(**changed)
    brew = kvas.start_from_plan(session, made, bakeplan.forward(kvas.specs(made), at), now=at)
    if upto:
        for step in brew.stage_logs:
            step.actual_start = step.planned_start
            if step.step_key == upto:
                break
            step.actual_end = step.planned_end
    session.flush()
    return brew


class TestRatios:
    def test_scotts_crusts_for_a_litre(self):
        by_name = {line.name: line.grams for line in kvas.lines(mix(litres=1))}
        assert by_name["Dried rye crusts"] == 144
        # A litre to drink, and what the crusts keep.
        assert by_name["Water"] == 1000 + 144 * 1.5
        assert by_name["Sugar"] == 50

    def test_sugar_and_yeast_follow_what_came_through_the_strainer(self):
        by_name = {line.name: line.grams for line in kvas.lines(mix(litres=3, strained_l=2))}
        assert by_name["Sugar"] == 100
        assert by_name["Dried rye crusts"] == 432

    def test_malt_is_scalded_in_part_of_the_water(self):
        water = [line for line in kvas.lines(mix(style="malt", grist_per_l=10)) if line.name == "Water"]
        assert [line.note for line in water] == ["boiling", "cool, to top up"]
        assert sum(line.grams for line in water) == pytest.approx(3030)


class TestTimeline:
    def hours(self, **changed):
        return {one.key: one.duration_min / 60 for one in kvas.specs(mix(**changed))}

    def test_ten_degrees_warmer_takes_half_the_time(self):
        assert self.hours(temp_c=30)["kvas_ferment"] == pytest.approx(
            self.hours(temp_c=20)["kvas_ferment"] / 2, abs=0.02
        )

    def test_a_starter_is_slower_and_sour_takes_longer(self):
        assert self.hours(culture="starter")["kvas_ferment"] > self.hours()["kvas_ferment"]
        assert self.hours(sourness="sour")["kvas_ferment"] > self.hours()["kvas_ferment"]

    def test_malt_needs_no_toasting(self):
        assert "kvas_toast" not in self.hours(style="malt")

    def test_the_written_steps_run_on_from_each_other(self, session):
        steps = brewed(session).stage_logs
        for one, after in zip(steps, steps[1:], strict=False):
            assert one.planned_end == after.planned_start


class TestState:
    def at(self, session, brew, hours):
        ferment = brew.step("kvas_ferment")
        return kvas.state_of(session, brew, now=ferment.actual_start + timedelta(hours=hours))

    def test_the_hours_alone(self, session):
        brew = brewed(session, upto="kvas_ferment")  # medium at 20 °C: 18 h
        assert self.at(session, brew, 1).key == "waking"
        assert self.at(session, brew, 9).key == "fermenting"
        assert self.at(session, brew, 17).key == "bottle"
        assert self.at(session, brew, 30).key == "over"

    def test_a_warmer_reading_brings_it_forward(self, session):
        brew = brewed(session, upto="kvas_ferment")
        step = brew.step("kvas_ferment")
        before = step.planned_end
        kvas.add_check(session, brew, now=step.actual_start + timedelta(hours=1), temp_c=28.0)
        assert step.planned_end < before
        # What follows moved with it.
        assert brew.step("kvas_bottle").planned_start == step.planned_end

    def test_still_sweet_holds_it_back_and_then_lets_go(self, session):
        brew = brewed(session, upto="kvas_ferment")
        step = brew.step("kvas_ferment")
        tasted = step.actual_start + timedelta(hours=17)
        kvas.add_check(session, brew, now=tasted, taste="sweet")
        assert kvas.state_of(session, brew, now=tasted).key == "fermenting"
        assert step.planned_end > tasted + timedelta(hours=2)
        assert kvas.state_of(session, brew, now=tasted + timedelta(hours=4)).key == "bottle"

    @pytest.mark.parametrize(("taste", "key"), [("balanced", "bottle"), ("sour", "over")])
    def test_a_taste_beats_the_clock(self, session, taste, key):
        brew = brewed(session, upto="kvas_ferment")
        at = brew.step("kvas_ferment").actual_start + timedelta(hours=8)
        kvas.add_check(session, brew, now=at, taste=taste)
        assert kvas.state_of(session, brew, now=at).key == key

    def test_the_newest_reading_speaks(self, session):
        brew = brewed(session, upto="kvas_ferment")
        begun = brew.step("kvas_ferment").actual_start
        kvas.add_check(session, brew, now=begun + timedelta(hours=8), ph=4.5)
        kvas.add_check(session, brew, now=begun + timedelta(hours=10), ph=4.0)
        assert self.at(session, brew, 10).key == "bottle"

    def test_no_bubbles_well_on_is_stuck(self, session):
        brew = brewed(session, upto="kvas_ferment")
        at = brew.step("kvas_ferment").actual_start + timedelta(hours=10)
        kvas.add_check(session, brew, now=at, bubbles=BubbleLevel.NONE)
        assert kvas.state_of(session, brew, now=at).key == "stuck"

    def test_mould_ends_it(self, session):
        brew = brewed(session, upto="kvas_ferment")
        kvas.add_check(session, brew, now=NOW, mould=True)
        assert kvas.state_of(session, brew, now=NOW).key == "mould"

    def test_a_hard_bottle_is_chilled_now(self, session):
        brew = brewed(session, upto="kvas_fizz")
        at = brew.step("kvas_fizz").actual_start + timedelta(hours=1)
        kvas.add_check(session, brew, now=at, feel="hard")
        assert kvas.state_of(session, brew, now=at).label == "Chill it now"
        assert brew.step("kvas_fizz").planned_end <= at

    def test_lost_weight_is_sugar_eaten(self, session):
        brew = brewed(session, upto="kvas_ferment", litres=3.0)
        begun = brew.step("kvas_ferment").actual_start
        kvas.add_check(session, brew, now=begun, weight_g=4820.0)
        assert kvas.sugar_of(brew) is None
        kvas.add_check(session, brew, now=begun + timedelta(hours=9), weight_g=4798.0)
        assert kvas.sugar_of(brew).eaten_g == pytest.approx(45)
        assert 0.5 < kvas.sugar_of(brew).abv < 1.5
        # Another vessel, or some poured off: no figure sooner than a wrong one.
        kvas.add_check(session, brew, now=begun + timedelta(hours=10), weight_g=3000.0)
        assert kvas.sugar_of(brew) is None

    def test_an_empty_check_is_refused(self, session):
        with pytest.raises(ValueError):
            kvas.add_check(session, brewed(session), now=NOW, taste=None, mould=False)

    def test_every_moment_of_a_brew_has_a_state(self, session):
        for step in kvas.specs(mix()):
            brew = brewed(session, upto=step.key)
            for hours in (0, 1, 20, 400):
                state = kvas.state_of(session, brew, now=brew.step(step.key).actual_start + timedelta(hours=hours))
                assert state.label
                assert state.x is None or 0 <= state.x <= 1


class TestDrying:
    def test_bread_loses_the_right_weight(self):
        # 45 % water down to 6 %: what is left of 100 g is 58.5 g.
        assert kvas.bread_for(432) == pytest.approx(740, abs=5)

    def fresh(self, session, **changed):
        return brewed(session, upto="kvas_dry", bread_g=740.0, dry_temp_c=79.4, **changed)

    def test_the_grams_come_down_to_the_crusts(self, session):
        brew = self.fresh(session)
        begun = brew.step("kvas_dry").actual_start
        seen = [kvas.drying_of(brew, now=begun + timedelta(hours=h)).now_g for h in (0, 1, 2, 3, 9)]
        assert seen[0] == pytest.approx(740)
        assert seen == sorted(seen, reverse=True)
        assert seen[-1] == pytest.approx(740 * 0.55 / 0.94)
        assert 3 < brew.step("kvas_dry").planned_min / 60 < 4

    def test_a_weight_on_the_way_sets_the_pace(self, session):
        brew = self.fresh(session)
        step = brew.step("kvas_dry")
        at = step.actual_start + timedelta(hours=1)
        before = kvas.drying_of(brew, now=at)
        kvas.add_check(session, brew, now=at, weight_g=before.now_g + 60)
        after = kvas.drying_of(brew, now=at)
        assert after.now_g == pytest.approx(before.now_g + 60, abs=1)
        assert after.ready_at > before.ready_at
        assert abs(step.planned_end - after.ready_at) <= timedelta(minutes=1)
        assert brew.step("kvas_toast").planned_start == step.planned_end

    def test_lighter_than_the_crusts_is_dry(self, session):
        brew = self.fresh(session)
        at = brew.step("kvas_dry").actual_start + timedelta(hours=2)
        kvas.add_check(session, brew, now=at, weight_g=400.0)
        assert kvas.drying_of(brew, now=at).crusts_g == 400
        assert kvas.state_of(session, brew, now=at).key == "dried"

    def test_the_planner_asks_which(self, client):
        page = client.get("/kvas/new/form", params={"crusts": "fresh", "litres": "3"}).text
        assert "Dry the bread" in page and "740 g" in page and 'value="175"' in page
        assert "Dry the bread" not in client.get("/kvas/new").text
        used = client.get("/kvas/new/form", params={"crusts": "fresh", "have": "740 g"}).text
        assert "433 g" in used

    def test_a_brew_begun_with_dried_crusts_can_go_back_to_drying(self, client, session):
        now = datetime.now(UTC)
        brew = brewed(session, at=now - timedelta(hours=1), upto="kvas_toast")
        session.commit()
        url = f"/kvas/{brew.id}"
        assert "Drying fresh bread for it?" in client.get(url).text
        assert client.post(f"{url}/bread", data={"grams": "700 g", "temp": "175"}).status_code == 200
        session.expire_all()
        assert [one.step_key for one in brew.stage_logs][:3] == ["kvas_dry", "kvas_toast", "kvas_pour"]
        assert brew.step("kvas_dry").is_running and brew.step("kvas_toast").actual_start is None
        page = client.get(url).text
        assert page.count('class="kvas-dry"') == 2 and "kvas-progress" in page
        # Said again, it is a correction and not another step.
        client.post(f"{url}/bread", data={"grams": "650 g"})
        session.expire_all()
        assert brew.bread_g == 650 and len(brew.stage_logs) == 9

    def test_the_litres_fit_the_crusts_there_are(self, client, session):
        brew = brewed(session, upto="kvas_toast")
        session.commit()
        url = f"/kvas/{brew.id}"
        assert client.post(f"{url}/crusts", data={"grams": "1 g"}).status_code == 400
        client.post(f"{url}/crusts", data={"grams": "140 g"})
        session.expire_all()
        assert brew.litres == pytest.approx(140 / 144)
        brew.step("kvas_pour").actual_start = NOW
        session.commit()
        assert client.post(f"{url}/crusts", data={"grams": "300 g"}).status_code == 409


class TestMaltWithTheCrusts:
    def test_it_is_weighed_out_and_holds_its_own_water(self):
        plain = {one.name: one.grams for one in kvas.lines(mix())}
        made = {one.name: one.grams for one in kvas.lines(mix(malt_g=40.0))}
        assert made["Red rye malt"] == 40
        assert made["Water"] == plain["Water"] + 40
        assert made["Sugar"] == plain["Sugar"]

    def test_it_can_be_added_while_it_steeps_and_not_after(self, client, session):
        brew = brewed(session, upto="kvas_steep")
        session.commit()
        url = f"/kvas/{brew.id}"
        assert client.post(f"{url}/malt", data={"grams": "40 g"}).status_code == 200
        session.expire_all()
        assert brew.malt_g == 40
        assert "Red rye malt" in client.get(url).text
        assert client.post(f"{url}/malt", data={"grams": "9 kg"}).status_code == 400
        client.post(f"{url}/malt", data={"grams": ""})
        session.expire_all()
        assert brew.malt_g is None
        brew.step("kvas_strain").actual_start = NOW
        session.commit()
        assert client.post(f"{url}/malt", data={"grams": "40 g"}).status_code == 409

    def test_the_planner_takes_it_and_the_next_brew_copies_it(self, client, session):
        page = client.get("/kvas/new/form", params={"style": "crusts", "malt": "40 g"}).text
        assert "Red rye malt</td>" in page
        assert "kvas-malt" not in client.get("/kvas/new/form", params={"style": "malt", "malt": "40 g"}).text
        client.post("/kvas/start", data={"style": "crusts", "litres": "3", "malt": "40 g"})
        brew = kvas.live_brews(session)[-1]
        assert brew.malt_g == 40
        again = client.get("/kvas/new", params={"again": str(brew.id)}).text
        assert "Red rye malt</td>" in again
        emptied = client.get("/kvas/new/form", params={"again": str(brew.id), "style": "crusts", "malt": ""})
        assert "Red rye malt</td>" not in emptied.text


class TestAlertsAndClock:
    def test_a_step_is_called_once_and_told_plainly(self, session):
        brew = brewed(session, upto="kvas_ferment")
        due = brew.step("kvas_ferment").planned_end
        alert_service.reconcile(session, due)
        alert_service.reconcile(session, due + timedelta(minutes=1))
        fired = [one for one in alert_service.showing(session, due + timedelta(minutes=1))]
        assert [one.kind for one in fired] == [AlertKind.BREW_DUE]
        assert alert_service.headline(fired[0]) == "Bottle with raisins"
        assert fired[0].url == f"/kvas/{brew.id}"
        message = push.message_for(fired[0], tz=UTC, temp_unit="F", base_url=None)
        assert message.title == "Kvas: Bottle with raisins"

    def test_an_archived_brew_goes_quiet(self, session):
        brew = brewed(session)
        brew.archived = True
        session.flush()
        alert_service.reconcile(session, NOW)
        assert session.query(Alert).count() == 0

    def test_the_brew_is_on_the_kitchen_clock(self, session):
        brew = brewed(session, upto="kvas_steep")
        found = kitchen_clock._brews(session, NOW, cards=[], plans={}, underway=[])
        assert [(one.kind, one.what, one.url) for one in found] == [("brew", "Steep", f"/kvas/{brew.id}")]

    def test_a_press_on_the_clock_goes_to_the_brew_and_not_to_a_timer(self, client, session):
        def clock():
            return client.get("/").text.split('class="card kitchen-clock"')[1].split("</section>")[0]

        assert 'popovertarget="timer-form"' in clock()
        made = client.post("/kvas/start", data={"style": "crusts", "litres": "3"}, follow_redirects=False)
        url = made.headers["location"]
        card = clock()
        assert f'<a class="clock-open" href="{url}"' in card and "popovertarget" not in card


def test_it_takes_its_ingredients_from_the_cupboard(session):
    sugar = Ingredient(name="Sugar")
    session.add(sugar)
    session.flush()
    brew = brewed(session, litres=3.0)
    assert [use.grams for use in session.query(BrewIngredientUse)] == [150]
    assert supplies.usage(session)[sugar.id][0][1] == 150
    brew.strained_l = 2.0
    kvas.write_uses(session, brew)
    assert [use.grams for use in session.query(BrewIngredientUse)] == [100]


class TestPages:
    def test_a_brew_from_the_planner_to_the_verdict(self, client, session):
        page = client.get("/kvas/new")
        assert page.status_code == 200 and 'class="is-kvas"' in page.text
        made = client.post("/kvas/start", data={"style": "crusts", "litres": "3"}, follow_redirects=False)
        url = made.headers["location"]
        brew = session.query(Brew).one()
        assert brew.status is BakeStatus.IN_PROGRESS
        for step in brew.stage_logs:
            assert client.post(f"{url}/stages/{step.id}/start").status_code == 200
            assert client.get(url).status_code == 200
            if step.step_key == "kvas_strain":
                client.post(f"{url}/strained", data={"litres": "2.5"})
            if step.step_key == "kvas_ferment":
                assert "Still sweet" in client.get(url).text
                assert client.post(f"{url}/checks", data={"taste": "balanced", "temp": "72"}).status_code == 200
                assert client.post(f"{url}/checks", data={}).status_code == 400
                assert client.post(f"{url}/checks", data={"ph": "12"}).status_code == 400
            client.post(f"{url}/stages/{step.id}/end")
        assert "Record the result" in client.get(url).text
        client.post(f"{url}/result", data={"rating": "4", "next_time": "less sugar"})
        session.expire_all()
        assert brew.status is BakeStatus.DONE and brew.strained_l == 2.5
        assert round(brew.checks[0].temp_c, 1) == 22.2
        assert "less sugar" in client.get("/kvas").text
        assert client.get(f"/kvas/new?again={brew.id}").status_code == 200

    def test_the_crusts_on_hand_decide_the_litres(self, client):
        page = client.get("/kvas/new/form", params={"style": "crusts", "have": "288 g", "litres": "9"}).text
        assert 'name="litres" id="kvas-litres" value="2 L"' in page

    def test_changing_the_grist_brings_its_own_ratio(self, client):
        page = client.get("/kvas/new/form", params={"style": "malt", "was_style": "crusts", "grist_per_l": "144"}).text
        assert 'id="kvas-grist" type="number" min="0" step="any" value="10"' in page

    @pytest.mark.parametrize("query", [
        "litres=abc", "at=never", "offset=1e99", "again=999", "jar=x&culture=starter", "temp=nan", "litres=inf",
    ])
    def test_nonsense_does_not_take_the_planner_away(self, client, query):
        assert client.get(f"/kvas/new?{query}").status_code == 200

    def test_starting_does_not_ring_for_what_was_just_started(self, client, session):
        client.post("/kvas/start", data={"litres": "3"})
        assert alert_service.showing(session, datetime.now(UTC)) == []

    def test_only_kvas_wears_the_darker_brown(self, client):
        assert "is-kvas" not in client.get("/bakes").text


def test_the_chat_opens_on_the_brew_it_was_asked_from(client, session):
    from app.services.assistant import chat, tools

    brew = brewed(session, upto="kvas_ferment")
    kvas.add_check(session, brew, now=NOW, taste="sweet")
    session.commit()
    for page in ("/kvas", "/kvas/new"):
        assert 'hx-get="/assistant/launcher"' in client.get(page).text
    assert f"/assistant/launcher?brew_id={brew.id}" in client.get(f"/kvas/{brew.id}").text
    assert f"About Kvas {brew.id}" in client.get(f"/assistant/chat?brew_id={brew.id}").text

    about = chat.open_chat(session, None, brew.id)
    general = chat.open_chat(session, None)
    assert about.brew_id == brew.id and general.id != about.id
    assert f"brew_id {brew.id}" in chat.system_prompt(session, about)
    read = tools.get_brew(tools.context(session, NOW), {"brew_id": brew.id})
    assert read["checks"][0]["taste"] == "sweet"
    assert len(read["steps"]) == len(brew.stage_logs)


def test_a_check_can_be_taken_back(client, session):
    at = datetime.now(UTC) - timedelta(hours=12)
    brew = brewed(session, at=at, upto="kvas_ferment")
    planned = brew.step("kvas_ferment").planned_end
    kvas.add_check(session, brew, now=datetime.now(UTC), taste="balanced")
    session.commit()
    client.post(f"/kvas/{brew.id}/checks/{brew.checks[0].id}/undo")
    session.expire_all()
    assert brew.checks == []
    assert abs(brew.step("kvas_ferment").planned_end - planned) <= timedelta(minutes=1)
    assert followalong.has_plan(brew)


def of(page: str, start: str, end: str) -> str:
    return page.split(start, 1)[1].split(end, 1)[0]


class TestPouredIntoAnother:
    @pytest.fixture
    def pair(self, session):
        first = brewed(session, at=NOW - timedelta(hours=12), upto="kvas_strain")
        second = brewed(session, at=NOW - timedelta(hours=11), upto="kvas_strain")
        session.commit()
        return first, second

    def test_it_is_over_and_the_other_carries_on(self, client, session, pair):
        first, second = pair
        assert client.post(f"/kvas/{second.id}/pour", data={"into": first.id}, follow_redirects=False).status_code == 303
        session.expire_all()
        assert second.joined_id == first.id and second.status is BakeStatus.DONE
        assert not any(step.is_running for step in second.stage_logs)
        assert kvas.live_brews(session) == [first]
        state = kvas.state_of(session, second, now=NOW)
        assert state.label == f"Went into {first.label}"

    def test_its_page_follows_the_other_one(self, client, session, pair):
        first, second = pair
        client.post(f"/kvas/{second.id}/pour", data={"into": first.id})
        page = client.get(f"/kvas/{second.id}").text
        now = of(page, "Right now", "</section>")
        running = first.step("kvas_strain")
        assert f'href="/kvas/{first.id}"' in now and "Strain and start it" in now
        assert f"/kvas/{first.id}/stages/{running.id}/end" in now
        # Nothing it never got to is offered, and there is no result to record.
        assert "Start Ferment" not in page and f"/kvas/{second.id}/stages/{second.step('kvas_ferment').id}" not in page
        assert f"/kvas/{second.id}/result" not in page
        # The raisins go in the bottles, and the bottles are the other one's.
        assert "Raisins" not in page and "Raisins" in client.get(f"/kvas/{first.id}").text
        # The button comes back to the page it was on.
        done = client.post(f"/kvas/{first.id}/stages/{running.id}/end", data={"back": f"/kvas/{second.id}"},
                           follow_redirects=False)
        assert done.headers["location"] == f"/kvas/{second.id}"
        session.expire_all()
        assert running.is_done

    def test_it_can_be_taken_back(self, client, session, pair):
        first, second = pair
        client.post(f"/kvas/{second.id}/pour", data={"into": first.id})
        client.post(f"/kvas/{second.id}/pour", data={"into": ""})
        session.expire_all()
        assert second.joined_id is None and second.status is BakeStatus.IN_PROGRESS
        client.post(f"/kvas/{second.id}/pour", data={"into": first.id})
        client.post(f"/kvas/{second.id}/finish", data={"status": "in_progress"})
        session.expire_all()
        assert second.joined_id is None

    def test_only_into_another_brew_under_way(self, client, session, pair):
        first, second = pair
        client.post(f"/kvas/{second.id}/pour", data={"into": first.id})
        assert client.post(f"/kvas/{first.id}/pour", data={"into": first.id}).status_code == 400
        assert client.post(f"/kvas/{first.id}/pour", data={"into": second.id}).status_code == 400
        assert client.post(f"/kvas/{first.id}/pour", data={"into": "x"}).status_code == 400
        assert client.post(f"/kvas/{first.id}/pour", data={"into": 999}).status_code == 404

    def test_the_page_holds_when_the_other_is_finished(self, client, session, pair):
        first, second = pair
        client.post(f"/kvas/{second.id}/pour", data={"into": first.id})
        client.post(f"/kvas/{first.id}/finish", data={"status": "done"})
        page = client.get(f"/kvas/{second.id}").text
        assert f'href="/kvas/{first.id}/result"' in of(page, "Right now", "</section>")
        assert f'<option value="{first.id}" selected>' in page

    def test_the_assistant_is_told_where_it_went(self, client, session, pair):
        from app.services.assistant import tools

        first, second = pair
        client.post(f"/kvas/{second.id}/pour", data={"into": first.id})
        session.expire_all()
        read = tools.get_brew(tools.context(session, NOW), {"brew_id": second.id})
        assert read["poured_into_brew_id"] == first.id and read["next"] is None
        assert read["state"] == f"Went into {first.label}"

    def test_the_clock_and_the_alerts_count_it_once(self, client, session, pair):
        first, second = pair
        client.post(f"/kvas/{second.id}/pour", data={"into": first.id})
        clock = kitchen_clock.read(session, now=NOW, tz=UTC)
        assert [due.url for due in clock.lines] == [f"/kvas/{first.id}"]
        alert_service.reconcile(session, NOW + timedelta(days=2))
        steps = {step.id for step in second.stage_logs}
        assert not [one for one in alert_service.showing(session, NOW + timedelta(days=2)) if one.brew_step_id in steps]


class TestTastedAfterTheFerment:
    def test_it_is_asked_at_every_step_after_and_between_them(self, client, session):
        brew = brewed(session, upto="kvas_ferment")
        session.commit()
        url = f"/kvas/{brew.id}"
        assert 'name="tasted"' not in client.get(url).text
        after = brew.stage_logs[brew.stage_logs.index(brew.step("kvas_ferment")):]
        for number, step in enumerate(after):
            client.post(f"{url}/stages/{step.id}/start")
            assert ('name="tasted"' in client.get(url).text) is (number > 0)
            client.post(f"{url}/stages/{step.id}/end")
            assert ('name="tasted"' in client.get(url).text) is (step is not after[-1])

    def test_the_verdict_is_kept_and_the_brew_goes_on(self, client, session):
        brew = brewed(session, upto=kvas.CHILL)
        session.commit()
        url = f"/kvas/{brew.id}"
        said = {"verdict": "1", "rating": "4", "tasted": "good", "fizz": "lively"}
        assert client.post(f"{url}/checks", data=said).status_code == 200
        session.expire_all()
        assert (brew.rating, brew.taste, brew.fizz) == (4, "good", "lively")
        assert brew.checks == [] and not brew.status.is_finished
        # A reading alone leaves it be, and an emptied field is emptied.
        client.post(f"{url}/checks", data={"temp": "70"})
        client.post(f"{url}/checks", data={**said, "fizz": ""})
        session.expire_all()
        assert (brew.rating, brew.taste, brew.fizz) == (4, "good", None) and len(brew.checks) == 1
        # The result is still asked for at the end, with all of it in it.
        client.post(f"{url}/stages/{brew.step(kvas.CHILL).id}/end")
        page = client.get(url).text
        assert page.count("Record the result") == 1 and "Edit the result" not in page
        form = client.get(f"{url}/result").text
        assert 'value="good"' in form and 'name="rating" value="4" checked' in form


class TestRightNow:
    def test_a_finished_brew_says_what_it_is_and_what_is_left(self, client, session):
        brew = brewed(session, upto=kvas.CHILL)
        brew.step(kvas.CHILL).actual_end = datetime.now(UTC)
        session.commit()
        client.post(f"/kvas/{brew.id}/finish", data={"status": "done"})
        page = client.get(f"/kvas/{brew.id}").text
        now = of(page, "Right now", "</section>")
        assert "Best by" in now and "Record the result" in now
        assert page.count("Record the result") == 1 and page.count("Brew it again") == 1
        client.post(f"/kvas/{brew.id}/result", data={"rating": "4"})
        page = client.get(f"/kvas/{brew.id}").text
        assert "Brew it again" in of(page, "Right now", "</section>")
        assert page.count("Brew it again") == 1 and page.count("Edit the result") == 1

    def test_it_is_on_the_brew_and_not_on_the_section(self, client, session):
        brew = brewed(session, upto=kvas.STEEP)
        session.commit()
        section = client.get("/kvas").text
        assert f'href="/kvas/{brew.id}"' in section and "Right now" not in section
        page = client.get(f"/kvas/{brew.id}").text
        assert page.count("Right now") == 1 and "Done with Steep" in page and "data-counter-on" in page

    @pytest.mark.parametrize("back", ["", "https://example.com", "//example.com", "/settings", "/kvas", "/kvas/1/../..", "/kvas\n"])
    def test_a_button_leads_only_to_a_brew(self, client, session, back):
        brew = brewed(session, upto=kvas.STEEP)
        session.commit()
        reply = client.post(f"/kvas/{brew.id}/replan", data={"back": back}, follow_redirects=False)
        assert reply.headers["location"] == f"/kvas/{brew.id}"
