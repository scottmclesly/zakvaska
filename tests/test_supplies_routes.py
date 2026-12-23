"""Settings → Supplies: the list, a product's page, its stock and its tag."""

from __future__ import annotations

import pytest

from app.models import Ingredient, Jar
from app.models.enums import JarOrigin
from app.services import ingredients as ingredient_service
from app.services import jar_ident, supplies
from app.services import jars as jar_service

FOB, OTHER_FOB = "04a1b2c3d4e5f6", "04ffeeddccbbaa"


@pytest.fixture(autouse=True)
def _empty_reader():
    jar_ident.reader.reset()
    yield
    jar_ident.reader.reset()


@pytest.fixture
def pantry(session):
    made = {
        name: ingredient_service.create(session, name=name, role=role)
        for name, role in [("Water", "water"), ("Whole rye flour", "flour"),
                           ("Salt", "salt"), ("Bread flour", "flour")]
    }
    session.commit()
    return made


def fresh(session, row):
    session.expire_all()
    return session.get(type(row), row.id)


class TestTheList:
    def test_it_is_a_tab_of_settings_grouped_by_kind(self, client, pantry):
        page = client.get("/supplies").text
        assert 'href="/supplies"' in page and 'aria-current="page">Supplies' in page
        assert page.index(">Flour</h2>") < page.index(">Water</h2>") < page.index(">Salt</h2>")
        assert page.count('class="supply-row"') == 4

    def test_a_row_says_what_is_left_and_whose_fob(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        supplies.update_details(session, rye, brand="Bob's", tag_label="red fob", package_g=1000)
        supplies.log_event(session, rye, "purchase", packages=1)
        jar_ident.assign_ingredient(session, rye, FOB)
        session.commit()
        page = client.get("/supplies").text
        assert "1000 g" in page and "Bob&#39;s" in page
        assert "red fob" in page and "#c8372d" in page
        assert "not counted yet" in page    # the others

    def test_low_stock_is_badged(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        supplies.update_details(session, rye, reorder_min_g=500)
        supplies.log_event(session, rye, "purchase", grams=200)
        session.commit()
        assert "badge-low" in client.get("/supplies").text

    def test_moving_keeps_to_its_kind_and_reorders_the_scale(self, client, session, pantry):
        client.post(f"/supplies/{pantry['Bread flour'].id}/move", data={"direction": "up"})
        names = [i.name for i in ingredient_service.all_ingredients(session)]
        assert names == ["Water", "Bread flour", "Whole rye flour", "Salt"]

    def test_the_station_links_here_rather_than_keeping_a_copy(self, client, pantry):
        assert client.get("/ingredients", follow_redirects=False).headers["location"] == "/supplies"
        assert 'href="/supplies"' in client.get("/station").text


class TestAProduct:
    def test_adding_one_with_its_details(self, client, session):
        made = client.post("/supplies", data={
            "name": "Dark rye", "role": "flour", "product_name": "Organic Dark Rye Flour",
            "brand": "Bob's Red Mill", "barcode": "036000291452", "package": "1 kg",
        }, follow_redirects=False)
        assert made.status_code == 303
        row = session.query(Ingredient).one()
        assert (row.barcode, row.package_g, row.title) == ("0036000291452", 1000.0, "Organic Dark Rye Flour")

    def test_a_name_too_long_for_the_scale_is_refused_and_nothing_is_made(self, client, session):
        answer = client.post("/supplies", data={"name": "Stone-ground whole rye flour"})
        assert answer.status_code == 400 and "20 characters" in answer.text
        assert session.query(Ingredient).count() == 0

    def test_specs_follow_the_kind(self, client, session, pantry):
        rye, water = pantry["Whole rye flour"], pantry["Water"]
        assert "Protein %" in client.get(f"/supplies/{rye.id}").text
        assert "TDS ppm" in client.get(f"/supplies/{water.id}").text
        client.post(f"/supplies/{rye.id}", data={
            "name": rye.name, "role": "flour", "spec_grind": "coarse", "spec_protein_pct": "9.5",
            "spec_source": "tap", "reorder_days": "10",
        })
        rye = fresh(session, rye)
        assert rye.spec == {"protein_pct": "9.5", "grind": "coarse"} and rye.reorder_days == 10

    def test_log_purchase_defaults_to_one_package(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        supplies.update_details(session, rye, package_g=2270)
        session.commit()
        page = client.get(f"/supplies/{rye.id}").text
        assert 'name="packages" value="1"' in page
        client.post(f"/supplies/{rye.id}/stock", data={"kind": "purchase", "packages": "1", "store": "Co-op"})
        assert supplies.stock_of(session, fresh(session, rye)).on_hand_g == 2270
        assert "Co-op" in client.get(f"/supplies/{rye.id}").text

    def test_count_it_and_a_correction(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        client.post(f"/supplies/{rye.id}/stock", data={"kind": "count", "grams": "750 g"})
        client.post(f"/supplies/{rye.id}/stock", data={"kind": "adjust", "grams": "50", "sign": "minus"})
        assert supplies.stock_of(session, fresh(session, rye)).on_hand_g == 700

    def test_a_weight_is_read_in_the_unit_on_display(self, client, session, pantry):
        client.post("/settings/units", data={"temp_unit": "F", "weight_unit": "imperial"})
        rye = pantry["Whole rye flour"]
        client.post(f"/supplies/{rye.id}/stock", data={"kind": "count", "grams": "1 lb"})
        assert supplies.stock_of(session, fresh(session, rye)).on_hand_g == pytest.approx(453.6, abs=0.1)

    def test_a_bad_entry_is_said_and_nothing_is_written(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        answer = client.post(f"/supplies/{rye.id}/stock", data={"kind": "purchase", "packages": "1"})
        assert answer.status_code == 400 and "one package" in answer.text
        assert not supplies.events(session, rye.id)

    def test_putting_away_frees_the_fob_and_is_not_deletion(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        jar_ident.assign_ingredient(session, rye, FOB)
        session.commit()
        client.post(f"/supplies/{rye.id}/archive", data={"archived": "1"})
        rye = fresh(session, rye)
        assert rye.archived and rye.nfc_uid is None
        assert "Bring back Whole rye flour" in client.get("/supplies").text


class TestItsTag:
    def tap(self, client, uid):
        assert client.post("/api/sensors/tag", json={"uid": uid}).status_code < 300

    def test_nothing_on_the_reader(self, client, pantry):
        answer = client.post(f"/supplies/{pantry['Salt'].id}/tag", data={"action": "give"})
        assert answer.status_code == 400 and "No tag was on the reader" in answer.text

    def test_a_free_fob_is_given_at_once(self, client, session, pantry):
        self.tap(client, FOB)
        client.post(f"/supplies/{pantry['Salt'].id}/tag", data={"action": "give"})
        assert fresh(session, pantry["Salt"]).nfc_uid == FOB

    def test_another_product_s_fob_asks_first(self, client, session, pantry):
        rye, salt = pantry["Whole rye flour"], pantry["Salt"]
        jar_ident.assign_ingredient(session, rye, FOB)
        session.commit()
        self.tap(client, FOB)
        asked = client.post(f"/supplies/{salt.id}/tag", data={"action": "give"})
        assert asked.status_code == 200 and "Move this fob?" in asked.text
        assert fresh(session, rye).nfc_uid == FOB           # nothing has moved
        client.post(f"/supplies/{salt.id}/tag", data={"action": "give", "uid": FOB, "confirm": "on"})
        assert fresh(session, salt).nfc_uid == FOB and fresh(session, rye).nfc_uid is None

    def test_a_jar_s_fob_asks_first_and_is_cleared_from_the_jar(self, client, session, pantry):
        jar = jar_service.create_jar(session, name="Old Rye", origin=JarOrigin.PURCHASED)
        jar_ident.assign(session, jar, FOB)
        session.commit()
        self.tap(client, FOB)
        salt = pantry["Salt"]
        asked = client.post(f"/supplies/{salt.id}/tag", data={"action": "give"})
        assert "Old Rye" in asked.text and "(a jar)" in asked.text
        client.post(f"/supplies/{salt.id}/tag", data={"action": "give", "uid": FOB, "confirm": "on"})
        assert fresh(session, salt).nfc_uid == FOB
        assert session.get(Jar, jar.id).nfc_uid is None

    def test_confirming_works_after_the_fob_is_lifted(self, client, session, pantry):
        rye, salt = pantry["Whole rye flour"], pantry["Salt"]
        jar_ident.assign_ingredient(session, rye, FOB)
        session.commit()
        client.post(f"/supplies/{salt.id}/tag", data={"action": "give", "uid": FOB, "confirm": "on"})
        assert fresh(session, salt).nfc_uid == FOB

    def test_removing_it(self, client, session, pantry):
        salt = pantry["Salt"]
        jar_ident.assign_ingredient(session, salt, FOB)
        session.commit()
        client.post(f"/supplies/{salt.id}/tag", data={"action": "remove"})
        assert fresh(session, salt).nfc_uid is None

    def test_buying_a_new_bag_never_touches_the_tag(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        jar_ident.assign_ingredient(session, rye, FOB)
        session.commit()
        client.post(f"/supplies/{rye.id}/stock", data={"kind": "purchase", "grams": "1 kg"})
        assert fresh(session, rye).nfc_uid == FOB


class TestItsPicture:
    def test_a_photo_goes_through_the_photo_pipeline(self, client, session, pantry):
        import io

        from PIL import Image

        shot = io.BytesIO()
        Image.new("RGB", (64, 48), "tan").save(shot, "JPEG")
        rye = pantry["Whole rye flour"]
        client.post(f"/supplies/{rye.id}/photo", files={"photo": ("bag.jpg", shot.getvalue(), "image/jpeg")})
        rye = fresh(session, rye)
        assert rye.photo_id is not None
        page = client.get(f"/supplies/{rye.id}").text
        assert f"/photos/{rye.photo_id}/thumb" in page


class TestTheRowLightsWhenItsTagIsRead:
    """Drawn by station.js from the live tag state; here, that the page gives
    it something to light and that the state names the product."""

    def test_rows_and_the_tag_card_carry_the_product_s_id(self, client, pantry):
        rye = pantry["Whole rye flour"]
        assert f'class="supply-row" data-ingredient="{rye.id}"' in client.get("/supplies").text
        assert f'id="tag" data-ingredient="{rye.id}"' in client.get(f"/supplies/{rye.id}").text

    def test_the_live_state_says_which_product_is_on_the_reader(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        jar_ident.assign_ingredient(session, rye, FOB)
        session.commit()
        client.post("/api/sensors/tag", json={"uid": FOB})
        tags = client.get("/api/station/state").json()["tags"]
        assert [t["ingredient_id"] for t in tags] == [rye.id]

    def test_the_script_lights_any_element_that_stands_for_it(self):
        from pathlib import Path

        script = (Path(__file__).parents[1] / "app/static/js/station.js").read_text()
        assert 'querySelectorAll("[data-ingredient]")' in script
        assert 'querySelectorAll("tr[data-ingredient]")' not in script


class TestTheReaderIsDrawn:
    def test_a_product_s_tag_card_shows_the_reader_waiting(self, client, pantry):
        rye = pantry["Whole rye flour"]
        page = client.get(f"/supplies/{rye.id}").text
        assert f'data-reader-art data-ingredient-id="{rye.id}" data-state="ready"' in page
        assert "Ready to read" in page and 'class="ra-fob"' in page

    def test_the_script_names_all_four_states_and_the_styles_draw_them(self):
        from pathlib import Path

        root = Path(__file__).parents[1] / "app/static"
        script = (root / "js/station.js").read_text()
        styles = (root / "css/app.css").read_text()
        for state in ("ready", "mine", "new", "other"):
            assert f'state = "{state}"' in script
        for state in ("mine", "new", "other"):
            assert f'.reader-art[data-state="{state}"]' in styles
        # Motion only where it is wanted, and only transform and opacity.
        moving = styles[styles.index("/* --- The tag reader, drawn"):]
        assert "prefers-reduced-motion: no-preference" in moving


class TestTheStationColour:
    """What the feeding station paints a product in: its own, else its kind's."""

    def test_its_kind_is_offered_until_it_has_its_own(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        page = client.get(f"/supplies/{rye.id}").text
        assert "Colour at the feeding station" in page and "--cap: #4f2f18" in page

    def test_its_own_is_kept_and_can_be_given_back(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        base = {"name": rye.name, "role": "flour", "reorder_days": "7"}
        client.post(f"/supplies/{rye.id}", data={**base, "colour_own": "1", "colour": "#AA3300"})
        assert fresh(session, rye).colour == "#aa3300"
        client.post(f"/supplies/{rye.id}", data={**base, "colour_own": "", "colour": "#aa3300"})
        assert fresh(session, rye).colour is None

    def test_a_colour_that_is_not_one_is_refused(self, client, session, pantry):
        rye = pantry["Whole rye flour"]
        answer = client.post(f"/supplies/{rye.id}", data={
            "name": rye.name, "role": "flour", "colour_own": "1", "colour": "brown"})
        assert answer.status_code == 400 and fresh(session, rye).colour is None
