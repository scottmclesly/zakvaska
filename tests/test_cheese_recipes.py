"""The cheeses in the recipe book: how they get there, their versions, the
coagulants, the rennet, and one batch beside another."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest

from app.models.cheese import Cheese, CheeseRecipe
from app.models.recipe import Recipe
from app.services import bakeplan, cheese, cheese_recipes, settings_store
from tests.test_volume_units import fields

GAL = 3.785411784
NOW = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)


@pytest.fixture
def book(session) -> dict[str, CheeseRecipe]:
    cheese_recipes.seed(session)
    session.commit()
    return {one.key: one for one in cheese_recipes.list_recipes(session)}


class TestTheBook:
    def test_seeding_twice_adds_nothing_and_keeps_edits(self, session, book):
        assert len(book) == 9
        book["cottage"].name, book["kefir"].archived = "Ours", True
        session.commit()
        assert cheese_recipes.seed(session) == 0
        assert session.get(CheeseRecipe, book["cottage"].id).name == "Ours"
        assert book["kefir"].archived and session.query(Recipe).count() == 0

    def test_every_one_has_a_source_steps_and_a_drawing(self, client, book):
        for one in book.values():
            assert one.source
            page = client.get(f"/recipes/cheese/{one.id}")
            assert page.status_code == 200 and f"is-{one.latest.shape}" in page.text
            assert client.get(f"/cheese/new?recipe={one.id}").status_code == 200

    def test_the_shelf_is_beside_the_breads(self, client, book):
        page = client.get("/recipes").text
        assert 'data-shelf="cheese"' in page and page.count('href="/recipes/cheese/') == 10
        assert 'data-family="cheese"' in page

    def test_scaled_to_the_milk_in_hand(self, client, book):
        page = client.get(f"/recipes/cheese/{book['mozzarella'].id}?milk=10").text
        assert "10 gal" in page and "¾ tablet" in page
        assert "not an amount of milk" in client.get(f"/recipes/cheese/{book['mozzarella'].id}?milk=9000").text

    def test_an_edit_is_a_new_version_and_the_batch_keeps_its_own(self, client, session, book):
        one = book["cottage"]
        client.post("/cheese/start", data={"version": one.latest.id})
        sent = fields(client.get(f"/recipes/cheese/{one.id}/edit").text)
        saved = client.post(f"/recipes/cheese/{one.id}/edit", data=sent)
        session.expire_all()
        assert saved.status_code == 200 and len(one.versions) == 1  # nothing was changed
        client.post(f"/recipes/cheese/{one.id}/edit", data=sent | {"set_h": "20 h"})
        session.expire_all()
        assert [v.version for v in one.versions] == [1, 2] and one.latest.set_h == 20
        batch = session.query(Cheese).one()
        assert batch.recipe_version.version == 1
        assert client.get(f"/recipes/cheese/{one.id}/v/1").status_code == 200
        assert client.get(f"/recipes/cheese/{one.id}/v/9").status_code == 404

    def test_a_recipe_can_cool_its_warmed_curd_in_the_whey(self, client, session, book):
        one = book["cottage"]
        sent = fields(client.get(f"/recipes/cheese/{one.id}/edit").text)
        client.post(f"/recipes/cheese/{one.id}/edit", data=sent | {"warm": "1", "cool_min": "3 h"})
        session.expire_all()
        assert one.latest.version == 2 and one.latest.warm_c and one.latest.cool_min == 180
        assert "Cool in the whey" in client.get(f"/recipes/cheese/{one.id}").text

    def test_a_recipe_of_ones_own(self, client, session):
        assert client.get("/recipes/cheese/new").status_code == 200
        made = client.post("/recipes/cheese/new", data={"name": "Mine", "kind": "cheese", "coagulant": "buttermilk"})
        assert made.status_code == 200 and "Mine" in made.text
        assert client.post("/recipes/cheese/new", data={"name": " "}).status_code == 400
        one = session.query(CheeseRecipe).one()
        client.post(f"/recipes/cheese/{one.id}/archive", data={"archived": "1"})
        assert "archived" in client.get("/recipes").text


class TestCoagulants:
    @pytest.mark.parametrize(("litres", "sets", "tablets"), [
        (GAL, 13 * GAL, 0.25), (3 * GAL, 13 * GAL, 0.25), (6.5 * GAL, 13 * GAL, 0.5), (13 * GAL, 13 * GAL, 1),
        (26 * GAL, 13 * GAL, 2), (10, 5, 2),
    ])
    def test_the_dose_is_the_packets(self, litres, sets, tablets):
        assert cheese.tablets(litres, sets) == tablets

    def test_what_one_tablet_sets_is_said_once(self, client, session):
        assert "13 gal" in client.get("/cheese/new?coagulant=rennet").text
        client.post("/cheese/start", data={"kind": "cheese", "coagulant": "rennet", "tablet_l": "5 gal"})
        assert session.query(Cheese).one().tablet_l == pytest.approx(5 * GAL)
        page = client.get("/cheese/new?coagulant=rennet").text
        assert re.search(r'id="cheese-tablet" value="5 gal"', page) and "from the packet" in page

    def test_rennet_warns_of_ultra_pasteurized_milk_and_souring_does_not(self, client):
        assert "ultra-pasteurized" in client.get("/cheese/new?coagulant=rennet").text
        assert "ultra-pasteurized" not in client.get("/cheese/new?coagulant=kefir").text

    def test_a_set_of_minutes_has_a_clean_break(self, client, session, book):
        at = datetime.now(UTC) - timedelta(minutes=30)
        mix = cheese_recipes.mix_of(book["mozzarella"].latest)
        batch = cheese.start_from_plan(session, mix, bakeplan.forward(cheese.specs(mix), at), now=at)
        for step in batch.stage_logs:
            step.actual_start = step.planned_start
            if step.step_key == "cheese_set":
                break
            step.actual_end = step.planned_end
        session.commit()
        began = batch.step("cheese_set").actual_start
        assert batch.step("cheese_set").planned_min <= 60
        page = client.get(f"/cheese/{batch.id}").text
        assert "Clean break" in page and 'name="ph"' not in page and 'name="taste"' not in page
        early = began + timedelta(minutes=5)
        cheese.add_check(session, batch, now=early, look="clean")
        assert cheese.state_of(session, batch, now=early).key == "ready"

    def test_hot_milk_and_an_acid_has_no_hours(self, book):
        steps = cheese.specs(cheese_recipes.mix_of(book["ricotta"].latest))
        assert sum(step.duration_min for step in steps) < 180
        assert not any(step.key == "cheese_mix" for step in steps)


class TestOneThingChanged:
    def test_again_with_buttermilk_and_beside_the_first(self, client, session, book):
        client.post("/cheese/start", data={"version": book["cottage"].latest.id})
        first = session.query(Cheese).one()
        client.post(f"/cheese/{first.id}/result", data={"rating": "4"})
        page = client.get(f"/cheese/{first.id}").text
        link = next(one for one in re.findall(r'href="(/cheese/new\?again=[^"]+)"', page) if "buttermilk" in one)
        planner = client.get(link.replace("&amp;", "&")).text
        assert re.search(r'value="buttermilk" selected', planner)
        client.post("/cheese/start", data={"again": first.id, "coagulant": "buttermilk"})
        second = session.query(Cheese).order_by(Cheese.id.desc()).first()
        assert (second.from_id, second.culture, second.temp_c) == (first.id, "buttermilk", first.temp_c)
        assert second.recipe_version_id == first.recipe_version_id
        client.post(f"/cheese/{second.id}/result", data={"rating": "5"})
        assert f"/cheese/compare?a={first.id}&amp;b={second.id}" in client.get(f"/cheese/{second.id}").text
        beside = client.get(f"/cheese/compare?a={first.id}&b={second.id}").text
        assert "Kefir" in beside and "Buttermilk" in beside and beside.count("is-changed") >= 1

    def test_kefir_is_never_offered_buttermilk(self, session, book):
        mix = cheese_recipes.mix_of(book["kefir"].latest)
        batch = cheese.start_from_plan(session, mix, bakeplan.forward(cheese.specs(mix), NOW), now=NOW)
        assert not any("uttermilk" in one.label for one in cheese_recipes.ideas(batch, temp_unit="F"))


def test_the_rennet_setting_is_a_plain_figure(session):
    settings_store.set_setting(session, cheese.TABLET_SETTING, "nonsense")
    assert cheese.tablet_sets(session) == 50
