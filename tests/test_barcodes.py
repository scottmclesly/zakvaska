"""Barcodes: scanning, looking one up, and reading one out of a photograph.

Both lookup services are stand-ins here (`barcode_lookup.http_get` is
replaced for every test): nothing in the suite may reach the network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.models import Ingredient
from app.services import barcode_image, barcode_lookup, supplies
from app.services import ingredients as ingredient_service

UPC, EAN = "039978003867", "0039978003867"      # one product, both spellings
FIXTURES = Path(__file__).parent / "fixtures"

OFF_ANSWER = {
    "status": 1,
    "code": EAN,
    "product": {
        "product_name": "Organic Dark Rye Flour",
        "brands": "Bob's Red Mill, Bob's",
        "quantity": "20 oz (567 g)",
        "product_quantity": "567",
        "product_quantity_unit": "g",
        "nutriments": {
            "energy-kcal_100g": 325, "proteins_100g": 15.9, "fat_100g": 2.2,
            "saturated-fat_100g": 0.3, "carbohydrates_100g": 68.6, "fiber_100g": 23.8,
            "sugars_100g": 2.3, "sodium_100g": 0.002, "iron_100g": 0.005,
        },
    },
}
UPCITEMDB_ANSWER = {"code": "OK", "items": [
    {"title": "King Arthur Unbleached Bread Flour 5 lb", "brand": "King Arthur", "size": "5 lb"}
]}


class Web:
    """The two services, as a test wants them to answer."""

    def __init__(self):
        self.off: tuple[int, object] = (404, {"status": 0})
        self.upcitemdb: tuple[int, object] = (404, {})
        self.down = False
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, url, headers, timeout):
        self.calls.append((url, headers))
        if self.down:
            raise OSError("no route to host")
        status, body = self.off if "openfoodfacts" in url else self.upcitemdb
        return status, json.dumps(body).encode()

    def asked(self, host):
        return [url for url, _ in self.calls if host in url]


@pytest.fixture(autouse=True)
def web(monkeypatch):
    stand_in = Web()
    monkeypatch.setattr(barcode_lookup, "http_get", stand_in)
    barcode_lookup.forget()
    yield stand_in
    barcode_lookup.forget()


class TestReadingTheAnswers:
    def test_open_food_facts(self):
        found = barcode_lookup.read_off(OFF_ANSWER, "{}")
        assert (found.product_name, found.brand, found.package_g) == (
            "Organic Dark Rye Flour", "Bob's Red Mill", 567.0)
        assert found.figures["calories"] == 325 and found.figures["protein"] == 15.9
        assert found.figures["sodium"] == 2.0 and found.figures["iron"] == 5.0   # g -> mg
        assert "trans_fat" not in found.figures                                  # not said: not made up
        assert found.scale_name == "Organic Dark Rye Flo" and "Open Food Facts" in found.credit

    def test_a_product_it_has_never_heard_of(self):
        assert barcode_lookup.read_off({"status": 0}, "{}") is None

    @pytest.mark.parametrize("words, grams", [
        ("5 lb (2.27 kg)", 2268.0), ("1 kg", 1000.0), ("500g", 500.0), ("32 oz", 907.2),
        ("1,5 l", 1500.0), ("a bag", None), ("", None),
    ])
    def test_a_package_weight_from_the_label_s_words(self, words, grams):
        assert barcode_lookup.package_grams(words) == grams

    def test_upcitemdb(self):
        found = barcode_lookup.read_upcitemdb(UPCITEMDB_ANSWER, "{}")
        assert (found.brand, found.package_g, found.figures) == ("King Arthur", 2268.0, {})
        assert found.credit is None


class TestLookingUp:
    def test_open_food_facts_is_asked_first_with_a_real_user_agent(self, session, web):
        web.off = (200, OFF_ANSWER)
        found = barcode_lookup.lookup(session, EAN)
        assert found.source == barcode_lookup.OFF and json.loads(found.raw) == OFF_ANSWER
        [(url, headers)] = web.calls
        assert url == f"https://world.openfoodfacts.org/api/v2/product/{EAN}.json"
        assert headers["User-Agent"].startswith("Zakvaska/")

    def test_upcitemdb_is_the_fallback_and_is_asked_in_twelve_digits(self, session, web):
        web.upcitemdb = (200, UPCITEMDB_ANSWER)
        assert barcode_lookup.lookup(session, EAN).source == barcode_lookup.UPCITEMDB
        assert web.asked("upcitemdb") == [f"https://api.upcitemdb.com/prod/trial/lookup?upc={UPC}"]

    def test_a_429_is_just_nothing_found(self, session, web):
        web.upcitemdb = (429, {"code": "TOO_FAST"})
        assert barcode_lookup.lookup(session, EAN) is None

    def test_offline_is_nothing_found_not_an_error(self, session, web):
        web.down = True
        assert barcode_lookup.lookup(session, EAN) is None

    def test_the_same_barcode_is_not_asked_twice(self, session, web):
        web.off = (200, OFF_ANSWER)
        barcode_lookup.lookup(session, EAN)
        barcode_lookup.lookup(session, EAN)
        assert len(web.calls) == 1

    def test_switched_off_nothing_is_asked(self, client, session, web):
        client.post("/supplies/lookups", data={})
        assert barcode_lookup.lookup(session, EAN) is None and web.calls == []


class TestScanning:
    def test_an_unknown_barcode_opens_new_supply_filled_in(self, client, session, web):
        web.off = (200, OFF_ANSWER)
        page = client.post("/supplies/scan", data={"code": UPC})
        assert page.status_code == 200 and "New supply" in page.text
        assert 'value="Organic Dark Rye Flour"' in page.text and 'value="567 g"' in page.text
        assert f'value="{EAN}"' in page.text
        assert "Open Food Facts" in page.text and "Open Database License" in page.text
        assert session.query(Ingredient).count() == 0         # a lookup never writes

    def test_saving_the_review_keeps_the_raw_answer(self, client, session, web):
        web.off = (200, OFF_ANSWER)
        client.post("/supplies/scan", data={"code": UPC})
        client.post("/supplies", data={
            "name": "Dark rye flour", "role": "flour", "product_name": "Organic Dark Rye Flour",
            "brand": "Bob's Red Mill", "barcode": EAN, "package": "567 g", "calories": "325",
        })
        row = session.query(Ingredient).one()
        assert row.lookup_source == "Open Food Facts" and json.loads(row.lookup_json) == OFF_ANSWER
        assert (row.package_g, row.calories) == (567.0, 325.0)

    def test_a_known_barcode_opens_log_purchase_and_asks_nobody(self, client, session, web):
        rye = ingredient_service.create(session, name="Dark rye flour", role="flour")
        supplies.update_details(session, rye, barcode=UPC)
        session.commit()
        for spelling in (UPC, EAN, "0 39978 00386 7"):
            answer = client.post("/supplies/scan", data={"code": spelling}, follow_redirects=False)
            assert answer.headers["location"] == f"/supplies/{rye.id}#purchase"
        assert web.calls == []

    def test_no_hit_is_a_blank_form_with_the_barcode_in_it(self, client, web):
        page = client.post("/supplies/scan", data={"code": UPC})
        assert page.status_code == 200 and f'value="{EAN}"' in page.text
        assert "Nothing was found" in page.text and "Open Database License" not in page.text

    def test_offline_is_the_same_blank_form(self, client, web):
        web.down = True
        page = client.post("/supplies/scan", data={"code": UPC})
        assert page.status_code == 200 and f'value="{EAN}"' in page.text

    def test_a_mistyped_digit_is_said(self, client, web):
        answer = client.post("/supplies/scan", data={"code": "039978003868"})
        assert answer.status_code == 400 and "check digit" in answer.text and web.calls == []

    def test_a_usb_scanner_s_field_is_on_the_page_with_the_photo_input(self, client):
        page = client.get("/supplies").text
        assert 'name="code"' in page and "autofocus" in page
        assert 'accept="image/*" capture="environment"' in page

    def test_a_photo_with_no_barcode_is_said(self, client, monkeypatch):
        monkeypatch.setattr(barcode_image, "decode", lambda data: None)
        answer = client.post("/supplies/scan", files={"photo": ("x.jpg", b"jpeg", "image/jpeg")})
        assert answer.status_code == 400 and "No barcode could be read" in answer.text

    def test_a_photo_s_barcode_goes_the_same_way_as_a_typed_one(self, client, web, monkeypatch):
        monkeypatch.setattr(barcode_image, "decode", lambda data: UPC)
        page = client.post("/supplies/scan", files={"photo": ("x.jpg", b"jpeg", "image/jpeg")})
        assert page.status_code == 200 and f'value="{EAN}"' in page.text

    def test_a_copy_without_the_decoder_says_so_and_still_takes_digits(self, client, monkeypatch):
        def missing(data):
            raise barcode_image.NoDecoder("This copy cannot read barcodes from pictures.")

        monkeypatch.setattr(barcode_image, "decode", missing)
        answer = client.post("/supplies/scan", files={"photo": ("x.jpg", b"jpeg", "image/jpeg")})
        assert answer.status_code == 400 and "cannot read barcodes" in answer.text


class TestReadingAPhotograph:
    """The two pictures under tests/fixtures/ are drawn, not taken: a
    barcode printed on a label on a paper-bag brown, turned a few degrees,
    blurred, with grain, saved as a middling JPEG."""

    @pytest.mark.parametrize("picture, digits", [
        ("barcode-upc-a.jpg", "039978003867"), ("barcode-ean-13.jpg", "4006381333931"),
    ])
    def test_the_fixture_pictures(self, picture, digits):
        path = FIXTURES / picture
        assert supplies.normalise_barcode(barcode_image.decode(path.read_bytes())) == \
            supplies.normalise_barcode(digits)

    def test_a_picture_with_no_barcode_in_it(self):
        import io

        from PIL import Image

        blank = io.BytesIO()
        Image.new("RGB", (400, 300), "tan").save(blank, "JPEG")
        assert barcode_image.decode(blank.getvalue()) is None

    def test_without_the_decoder_the_page_does_not_offer_a_photo(self, client, monkeypatch):
        monkeypatch.setattr(barcode_image, "available", lambda: False)
        page = client.get("/supplies").text
        assert 'name="photo"' not in page and 'name="code"' in page

    def test_what_is_not_a_picture_is_refused(self):
        with pytest.raises(ValueError, match="not a picture"):
            barcode_image.decode(b"not an image at all")
