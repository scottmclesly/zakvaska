"""Milk and kvas in litres or in US gallons: read as shown, shown as read, and
never changed by being looked at."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from html import unescape

import pytest

from app.models.brew import Brew
from app.models.cheese import Cheese
from app.services import measures, settings_store
from app.services.assistant import tools
from app.services.measures import GALLON, LITRE, parse_volume, volume_from, volume_text

GAL = 3.785411784


@pytest.mark.parametrize(("litres", "gallons", "litre"), [
    (GAL, "1 gal", "3.79 L"), (GAL / 2, "½ gal", "1.89 L"), (GAL * 0.75, "¾ gal", "2.84 L"),
    (GAL * 5, "5 gal", "18.93 L"), (GAL / 4, "1 qt", "946 ml"), (GAL / 16, "1 cup", "237 ml"),
    (GAL * 1.5, "1 ½ gal", "5.68 L"),
])
def test_a_volume_reads_as_it_is_bought(litres, gallons, litre):
    assert volume_text(litres, GALLON) == gallons
    assert volume_text(litres, LITRE) == litre
    assert parse_volume(gallons, LITRE) == pytest.approx(litres)


@pytest.mark.parametrize(("typed", "litres"), [
    ("1", GAL), ("1/2", GAL / 2), ("3 qt", GAL * 0.75), ("2 pt", GAL / 4), ("8 cups", GAL / 2),
    ("16 fl oz", GAL / 8), ("4 l", 4), ("500 ml", 0.5),
])
def test_a_bare_number_is_gallons_and_a_word_wins(typed, litres):
    assert parse_volume(typed, GALLON) == pytest.approx(litres)


@pytest.mark.parametrize("unit", [GALLON, LITRE])
@pytest.mark.parametrize("litres", [GAL, 4.0, 2.6, 3.0, 0.3, 18.93])
def test_what_is_sent_back_as_shown_is_what_it_was(unit, litres):
    now = litres
    for _ in range(10):
        now = volume_from(volume_text(now, unit), unit, kept=now)
    assert now == litres


def test_it_follows_the_temperature_until_it_is_chosen(session):
    assert settings_store.volume_unit(session) == GALLON
    settings_store.set_setting(session, "temp_unit", "C")
    assert settings_store.volume_unit(session) == LITRE
    settings_store.set_setting(session, "volume_unit", GALLON)
    assert settings_store.volume_unit(session) == GALLON


def fields(page: str) -> dict[str, str]:
    """A page's first form as a browser would send it back."""
    form = page.split("<form", 1)[1].split("</form>")[0]
    sent = {}
    for tag in re.findall(r"<input[^>]*>", form):
        name, value = re.search(r'name="([^"]+)"', tag), re.search(r'value="([^"]*)"', tag)
        if name and ('type="checkbox"' not in tag or "checked" in tag):
            sent[name[1]] = unescape(value[1]) if value else ""
    for name, options in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', form, re.S):
        sent[name] = re.search(r'value="([^"]*)"\s+selected', options)[1]
    for name, text in re.findall(r'<textarea name="([^"]+)"[^>]*>(.*?)</textarea>', form, re.S):
        sent[name] = unescape(text)
    return sent


@pytest.mark.parametrize("start", ["/cheese/new", "/cheese/new?coagulant=rennet", "/kvas/new"])
def test_the_planner_drawn_ten_times_plans_the_same(client, session, start):
    part = start.split("?")[0]
    sent = first = fields(client.get(start).text)
    assert first["litres"] == ("1 gal" if "cheese" in start else "¾ gal")
    for _ in range(9):
        sent = fields(client.get(f"{part}/form", params=sent).text)
    def same(form):
        return {k: float(v) if k.startswith("exact_") else v for k, v in form.items() if k != "at"}

    assert same(sent) == same(first)
    client.post(part.replace("/new", "/start"), data=sent)
    kept = session.query(Cheese if "cheese" in start else Brew).one()
    assert kept.litres == (GAL if "cheese" in start else GAL * 0.75)
    if start == "/kvas/new":
        assert (kept.grist_per_l, kept.sugar_per_l) == (144, 50)


def test_choosing_a_unit_changes_no_stored_figure(client, session):
    client.post("/kvas/start", data={"litres": "3 l", "grist_per_l": "545.1", "exact_grist_per_l": "144.0"})
    client.post("/cheese/start", data={"kind": "cheese", "litres": "4 l"})
    brew, batch = session.query(Brew).one(), session.query(Cheese).one()
    held = [(one.litres, one.culture_per_l) for one in (brew, batch)] + [brew.grist_per_l]
    assert held[0][0] == 3 and held[1][0] == 4 and brew.grist_per_l == 144
    for unit in (LITRE, GALLON, LITRE):
        client.post("/settings/units", data={"temp_unit": "F", "weight_unit": "g", "volume_unit": unit})
        for url in ("/kvas", f"/kvas/{brew.id}", "/cheese", f"/cheese/{batch.id}"):
            page = client.get(url).text
            assert ("0.79 gal" in page or "3.17 qt" in page or "1.06 gal" in page) is (unit == GALLON)
        session.expire_all()
        assert [(one.litres, one.culture_per_l) for one in (brew, batch)] + [brew.grist_per_l] == held


def test_settings_offers_it_and_the_assistant_says_it(client, session):
    page = client.get("/settings").text
    assert re.search(r'name="volume_unit".*?value="gallon"\s+selected', page, re.S)
    client.post("/cheese/start", data={"kind": "cheese", "litres": "2"})
    ctx = tools.context(session, datetime.now(UTC))
    now = tools.whats_happening(ctx, {})
    assert now["units"]["liquids"] == measures.VOLUME_LABELS[GALLON]
    assert now["cheeses"][0]["milk"].startswith("2 gal")
