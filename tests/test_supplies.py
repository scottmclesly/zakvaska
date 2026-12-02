"""Supplies: stock in, usage read from the notebook, and running low."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config import PROJECT_ROOT
from app.models import Alert, AlertKind, BakeIngredientUse, JarFeedFlour
from app.models.enums import IngredientRole, JarOrigin, RecipeCategory
from app.models.ingredient import ADJUST, COUNT, PURCHASE
from app.services import alerts as alert_service
from app.services import bakes as bake_service
from app.services import ingredients as ingredient_service
from app.services import jars as jar_service
from app.services import recipes as recipe_service
from app.services import supplies
from app.services.recipes import IngredientSpec

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def days_ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


@pytest.fixture
def rye(session):
    made = ingredient_service.create(session, name="Whole rye flour", role="flour")
    supplies.update_details(session, made, package_g=1000.0)
    return made


@pytest.fixture
def spring(session):
    return ingredient_service.create(session, name="Spring water", role="water")


@pytest.fixture
def jar(session, rye):
    made = jar_service.create_jar(session, name="Homemade rye", origin=JarOrigin.HOMEMADE)
    made.flour_ingredient_id = rye.id
    session.flush()
    return made


def feed(session, jar, days: float, *, flour=40.0, water=40.0, water_id=None):
    return jar_service.log_feeding(
        session, jar, fed_at=days_ago(days), starter_g=20.0, flour_g=flour, water_g=water,
        water_ingredient_id=water_id,
    )


class TestBarcodes:
    def test_a_upc_a_and_its_ean_13_are_one_barcode(self):
        assert supplies.normalise_barcode("036000291452") == "0036000291452"
        assert supplies.normalise_barcode("0036000291452") == "0036000291452"

    def test_spaces_and_dashes_are_not_part_of_it(self):
        assert supplies.normalise_barcode(" 4 006381-333931 ") == "4006381333931"

    def test_an_ean_8_stays_as_it_is(self):
        assert supplies.normalise_barcode("73513537") == "73513537"

    def test_blank_is_none(self):
        assert supplies.normalise_barcode("") is None
        assert supplies.normalise_barcode(None) is None

    @pytest.mark.parametrize("bad", ["036000291453", "12345", "40063813339x1", "٠٣٦٠٠٠٢٩١٤٥٢"])
    def test_what_is_not_a_barcode_is_refused(self, bad):
        with pytest.raises(supplies.SupplyError):
            supplies.normalise_barcode(bad)

    def test_one_product_cannot_be_stored_under_both_forms(self, session, rye):
        supplies.update_details(session, rye, barcode="036000291452")
        other = ingredient_service.create(session, name="Bread flour", role="flour")
        with pytest.raises(supplies.SupplyError, match="already"):
            supplies.update_details(session, other, barcode="0036000291452")


class TestStockArithmetic:
    def test_nothing_is_tracked_before_the_first_stock_event(self, session, rye, jar):
        feed(session, jar, 3)
        assert supplies.stock_of(session, rye, NOW).tracked is False

    def test_a_purchase_by_the_package(self, session, rye):
        supplies.log_event(session, rye, PURCHASE, packages=2, at=days_ago(1), now=NOW)
        stock = supplies.stock_of(session, rye, NOW)
        assert stock.tracked and stock.on_hand_g == 2000.0

    def test_a_purchase_by_the_package_needs_a_package_weight(self, session, spring):
        with pytest.raises(supplies.SupplyError, match="one package"):
            supplies.log_event(session, spring, PURCHASE, packages=1, now=NOW)

    def test_usage_before_tracking_began_is_ignored(self, session, rye, jar):
        feed(session, jar, 10)
        supplies.log_event(session, rye, PURCHASE, grams=1000, at=days_ago(5), now=NOW)
        feed(session, jar, 2)
        assert supplies.stock_of(session, rye, NOW).on_hand_g == 960.0

    def test_a_count_is_where_the_sum_starts_again(self, session, rye, jar):
        supplies.log_event(session, rye, PURCHASE, grams=1000, at=days_ago(9), now=NOW)
        feed(session, jar, 8)
        supplies.log_event(session, rye, COUNT, grams=300, at=days_ago(4), now=NOW)
        feed(session, jar, 3)
        supplies.log_event(session, rye, PURCHASE, grams=1000, at=days_ago(2), now=NOW)
        assert supplies.stock_of(session, rye, NOW).on_hand_g == 300 - 40 + 1000

    def test_an_adjustment_is_signed(self, session, rye):
        supplies.log_event(session, rye, PURCHASE, grams=1000, at=days_ago(3), now=NOW)
        supplies.log_event(session, rye, ADJUST, grams=-150, at=days_ago(2), now=NOW)
        supplies.log_event(session, rye, ADJUST, grams=25, at=days_ago(1), now=NOW)
        assert supplies.stock_of(session, rye, NOW).on_hand_g == 875.0

    def test_it_never_goes_below_nothing(self, session, rye, jar):
        supplies.log_event(session, rye, PURCHASE, grams=50, at=days_ago(3), now=NOW)
        feed(session, jar, 2)
        feed(session, jar, 1)
        assert supplies.stock_of(session, rye, NOW).on_hand_g == 0.0

    def test_days_left_come_from_the_last_fortnight(self, session, rye, jar):
        supplies.log_event(session, rye, PURCHASE, grams=1000, at=days_ago(30), now=NOW)
        feed(session, jar, 29, flour=400)       # an old binge, outside the window
        for day in range(1, 8):
            feed(session, jar, day, flour=28)   # 196 g in the last 14 days
        stock = supplies.stock_of(session, rye, NOW)
        assert stock.daily_g == pytest.approx(14.0)
        assert stock.days_left == pytest.approx((1000 - 400 - 196) / 14.0)

    def test_with_too_little_lately_it_falls_back_to_all_usage(self, session, rye, jar):
        supplies.log_event(session, rye, PURCHASE, grams=1000, at=days_ago(40), now=NOW)
        feed(session, jar, 40, flour=100)
        feed(session, jar, 20, flour=100)
        stock = supplies.stock_of(session, rye, NOW)
        assert stock.daily_g == pytest.approx(200 / 40)

    def test_nothing_used_means_no_days_left_to_say(self, session, rye):
        supplies.log_event(session, rye, PURCHASE, grams=1000, at=days_ago(1), now=NOW)
        stock = supplies.stock_of(session, rye, NOW)
        assert stock.days_left is None and stock.low is False


class TestUsage:
    def test_a_blend_is_shared_by_the_jar_s_usual_flours(self, session, rye, jar):
        bread = ingredient_service.create(session, name="Bread flour", role="flour")
        jar.feed_flours = [
            JarFeedFlour(position=0, flour_type="rye", grams=30, ingredient_id=rye.id),
            JarFeedFlour(position=1, flour_type="bread", grams=10, ingredient_id=bread.id),
        ]
        session.flush()
        feed(session, jar, 1, flour=80)
        used = supplies.usage(session)
        assert [g for _, g, _ in used[rye.id]] == [60.0]
        assert [g for _, g, _ in used[bread.id]] == [20.0]

    def test_water_goes_to_the_water_that_was_used(self, session, jar, spring):
        feed(session, jar, 1, water=55, water_id=spring.id)
        assert [g for _, g, _ in supplies.usage(session)[spring.id]] == [55.0]

    def test_the_next_feed_expects_the_water_used_last(self, session, jar, spring):
        tap = ingredient_service.create(session, name="Tap, filtered", role="water")
        assert supplies.water_for(session, jar.id).id == spring.id   # the first in the list
        feed(session, jar, 1, water_id=tap.id)
        assert supplies.water_for(session, jar.id).id == tap.id

    def _bake(self, session, flour_g=500.0):
        recipe = recipe_service.create_recipe(
            session, name="Borodinsky", category=RecipeCategory.RYE,
            ingredients=[
                IngredientSpec("whole rye flour", IngredientRole.FLOUR, 100.0),
                IngredientSpec("Water", IngredientRole.WATER, 80.0),
                IngredientSpec("Rye levain", IngredientRole.LEVAIN, 30.0),
                IngredientSpec("Salt", IngredientRole.SALT, 2.0),
            ],
            stages=[],
        )
        return bake_service.start_bake(session, recipe.latest_version, total_flour_g=flour_g)

    def test_a_bake_s_lines_are_matched_by_exact_name_only(self, session, rye, spring):
        bake = self._bake(session)
        lines = {line.name: line for line in supplies.bake_lines(session, bake)}
        assert lines["whole rye flour"].ingredient_id == rye.id   # capitals aside
        assert lines["Water"].ingredient_id is None               # "Spring water" is a guess
        assert "Rye levain" not in lines                          # not a supply

    def test_matched_lines_are_written_down_and_used(self, session, rye, spring):
        bake = self._bake(session)
        assert supplies.match_bake(session, bake) == 1
        used = supplies.usage(session)
        assert [g for _, g, _ in used[rye.id]] == [500.0]
        assert spring.id not in used

    def test_the_baker_s_choice_replaces_the_match(self, session, rye, spring):
        bake = self._bake(session)
        supplies.match_bake(session, bake)
        supplies.set_bake_uses(session, bake, {0: None, 1: spring.id})
        rows = list(session.scalars(select(BakeIngredientUse)))
        assert [(r.ingredient_id, r.grams) for r in rows] == [(spring.id, 400.0)]

    def test_the_step_after_creating_a_bake(self, client, session, rye):
        recipe = recipe_service.create_recipe(
            session, name="Rye", category=RecipeCategory.RYE,
            ingredients=[IngredientSpec("Whole rye flour", IngredientRole.FLOUR, 100.0)],
            stages=[],
        )
        session.commit()
        made = client.post(
            "/bakes/new",
            data={"recipe_id": recipe.id, "version": 1, "total_flour_g": "500"},
            follow_redirects=False,
        )
        assert made.headers["location"].endswith("/supplies")
        page = client.get(made.headers["location"])
        assert "What did you use?" in page.text and "selected" in page.text
        saved = client.post(made.headers["location"], data={"line_0": "0"}, follow_redirects=False)
        assert saved.status_code == 303
        session.expire_all()
        assert session.scalars(select(BakeIngredientUse)).first() is None


class TestRunningLow:
    def _low(self, session, rye, jar):
        supplies.log_event(session, rye, PURCHASE, grams=290, at=days_ago(10), now=days_ago(10))
        for day in range(1, 8):
            feed(session, jar, day, flour=28)   # 14 g a day, 94 g left: under a week

    def _alerts(self, session):
        return list(session.scalars(select(Alert).where(Alert.kind == AlertKind.REORDER)))

    def test_low_by_days_raises_one_alert(self, session, rye, jar):
        self._low(session, rye, jar)
        result = alert_service.reconcile(session, NOW)
        [alert] = self._alerts(session)
        assert alert in result.fired and alert.is_showing_at(NOW)
        assert alert.subject == "Whole rye flour is running low"
        assert alert.url == f"/supplies/{rye.id}"

    def test_low_by_weight(self, session, rye):
        supplies.update_details(session, rye, package_g=1000.0, reorder_min_g=250.0)
        supplies.log_event(session, rye, PURCHASE, grams=200, at=days_ago(1), now=days_ago(1))
        alert_service.reconcile(session, NOW)
        assert len(self._alerts(session)) == 1

    def test_the_scheduler_does_not_nag(self, session, rye, jar):
        self._low(session, rye, jar)
        alert_service.reconcile(session, NOW)
        alert_service.acknowledge(session, self._alerts(session)[0], NOW)
        for minute in range(1, 4):
            alert_service.reconcile(session, NOW + timedelta(minutes=minute))
        assert len(self._alerts(session)) == 1

    def test_a_purchase_clears_it_and_a_new_spell_alerts_again(self, session, rye, jar):
        self._low(session, rye, jar)
        alert_service.reconcile(session, NOW)
        later = NOW + timedelta(hours=1)
        supplies.log_event(session, rye, PURCHASE, grams=3, at=later, now=later)
        assert self._alerts(session)[0].acknowledged_at == later
        # Still under a week's worth: low again, and that is a new spell.
        alert_service.reconcile(session, later + timedelta(minutes=1))
        assert len(self._alerts(session)) == 2

    def test_a_count_clears_it(self, session, rye, jar):
        self._low(session, rye, jar)
        alert_service.reconcile(session, NOW)
        later = NOW + timedelta(hours=1)
        supplies.log_event(session, rye, COUNT, grams=5000, at=later, now=later)
        alert_service.reconcile(session, later + timedelta(minutes=1))
        [alert] = self._alerts(session)
        assert alert.acknowledged_at is not None

    def test_it_is_in_the_banner_and_the_json(self, client, session, rye, jar):
        self._low(session, rye, jar)
        alert_service.reconcile(session, NOW)
        session.commit()
        listed = [a for a in client.get("/api/alerts").json()["alerts"] if a["kind"] == "reorder"]
        assert [a["ingredient_id"] for a in listed] == [rye.id]
        banner = client.get("/partials/alerts").text
        assert "running low" in banner and "Bought more" in banner

    def test_it_is_pushed_with_how_much_is_left(self, session, rye, jar):
        from zoneinfo import ZoneInfo

        from app.services import push

        self._low(session, rye, jar)
        alert_service.reconcile(session, NOW)
        message = push.message_for(
            self._alerts(session)[0], temp_unit="F", tz=ZoneInfo("UTC"), base_url="http://x"
        )
        assert message.title == "Whole rye flour is running low"
        assert "g left" in message.body and message.click == f"http://x/supplies/{rye.id}"


class TestTheMigration:
    """Up and down against a copy of a database with a notebook in it."""

    BEFORE, AFTER = "d91a98137fcd", "5c7e2a9b41d3"

    def _alembic(self, data_dir, *args):
        result = subprocess.run(
            [sys.executable, "-m", "alembic", *args], cwd=PROJECT_ROOT,
            env={**os.environ, "ZAKVASKA_DATA_DIR": str(data_dir)},
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr

    def _sql(self, data_dir, statement, *args):
        with sqlite3.connect(data_dir / "zakvaska.db") as conn:
            return conn.execute(statement, args).fetchall()

    def _insert(self, data_dir, table, **values):
        """A row with every column that must have a value given one."""
        for _, name, kind, notnull, default, _pk in self._sql(
            data_dir, f"PRAGMA table_info({table})"
        ):
            if notnull and default is None and name not in values:
                values[name] = "x" if "CHAR" in kind or "TEXT" in kind else 1
        marks = ", ".join("?" for _ in values)
        self._sql(data_dir, f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})",
                  *values.values())

    def test_up_and_down_in_place(self, tmp_path):
        self._alembic(tmp_path, "upgrade", self.BEFORE)
        stamp = "2026-12-01 10:00:00"
        self._insert(tmp_path, "jar", id=1, name="Homemade rye", created_at=stamp)
        self._insert(tmp_path, "feeding", id=1, jar_id=1, fed_at=stamp, created_at=stamp)
        seeded = self._sql(tmp_path, "SELECT count(*) FROM ingredient")[0][0]
        assert seeded > 0   # the baker's starting list is already there

        self._alembic(tmp_path, "upgrade", self.AFTER)
        columns = {row[1] for row in self._sql(tmp_path, "PRAGMA table_info(ingredient)")}
        assert {"product_name", "barcode", "specs", "lookup_json", "tag_label"} <= columns
        assert self._sql(tmp_path, "SELECT DISTINCT reorder_days FROM ingredient") == [(7,)]
        assert self._sql(tmp_path, "SELECT count(*) FROM ingredient")[0][0] == seeded
        assert self._sql(tmp_path, "SELECT water_ingredient_id FROM feeding") == [(None,)]
        assert self._sql(tmp_path, "SELECT name FROM jar") == [("Homemade rye",)]
        self._sql(tmp_path, "INSERT INTO ingredient_stock_event (ingredient_id, kind, grams, at, "
                  "created_at) VALUES (1, 'purchase', 1000, ?, ?)", stamp, stamp)

        self._alembic(tmp_path, "downgrade", self.BEFORE)
        columns = {row[1] for row in self._sql(tmp_path, "PRAGMA table_info(ingredient)")}
        assert "barcode" not in columns and "name" in columns
        assert self._sql(tmp_path, "SELECT count(*) FROM ingredient")[0][0] == seeded
        assert self._sql(tmp_path, "SELECT count(*) FROM feeding")[0][0] == 1
        tables = {row[0] for row in self._sql(tmp_path, "SELECT name FROM sqlite_master")}
        assert "ingredient_stock_event" not in tables


class TestItIsInTheBackup:
    def test_stock_and_details_survive_an_export_and_a_restore(self, session, rye, jar, tmp_path):
        from datetime import date

        from app.services import backup

        supplies.update_details(session, rye, package_g=1000.0, barcode="036000291452",
                                specs={"grind": "coarse"})
        supplies.log_event(session, rye, PURCHASE, packages=2, price=5.49, store="Co-op",
                           best_by=date(2027, 6, 1), at=days_ago(3), now=NOW)
        feed(session, jar, 1)
        session.commit()
        path = tmp_path / "export.zip"
        backup.write_export(path, session)
        backup.restore(session, path, keep_copy=False)
        session.expire_all()
        back = ingredient_service.by_name(session, "Whole rye flour")
        assert (back.barcode, back.spec) == ("0036000291452", {"grind": "coarse"})
        stock = supplies.stock_of(session, back, NOW)
        assert stock.on_hand_g == 1960.0 and stock.best_by == date(2027, 6, 1)


class TestFlourTappedAtTheStation:
    """A station feed whose flour tag was tapped knows which supply went in."""

    def fed(self, session, jar, components, flour=40.0):
        import json

        return jar_service.log_feeding(
            session, jar, fed_at=days_ago(1), starter_g=20.0, flour_g=flour, water_g=40.0,
            source="scale", scale_log=json.dumps({"components": components}),
        )

    def used(self, session):
        return {k: [round(g, 1) for _, g, _ in v] for k, v in supplies.usage(session).items()}

    def test_the_tapped_supply_takes_all_of_it_whatever_the_jar_usually_has(self, session, rye, jar):
        bread = ingredient_service.create(session, name="Bread flour", role="flour")
        self.fed(session, jar, [
            {"what": "water", "g": 40.0, "role": "water", "ingredient_id": None},
            {"what": "rye", "g": 39.6, "role": "flour", "ingredient_id": bread.id, "verified": "tag"},
        ])
        assert self.used(session) == {bread.id: [40.0]}     # the jar's usual flour is rye

    def test_an_override_charges_what_really_went_in(self, session, rye, jar):
        bread = ingredient_service.create(session, name="Bread flour", role="flour")
        self.fed(session, jar, [
            {"what": "rye", "g": 40.0, "role": "flour", "ingredient_id": bread.id, "verified": "override"},
        ])
        assert self.used(session) == {bread.id: [40.0]}

    def test_a_blend_all_tapped_is_charged_by_what_each_weighed(self, session, rye, jar):
        bread = ingredient_service.create(session, name="Bread flour", role="flour")
        self.fed(session, jar, [
            {"what": "rye", "g": 30.0, "role": "flour", "ingredient_id": rye.id},
            {"what": "bread", "g": 10.0, "role": "flour", "ingredient_id": bread.id},
        ], flour=40.0)
        assert self.used(session) == {rye.id: [30.0], bread.id: [10.0]}

    def test_with_no_flour_tapped_it_is_shared_as_a_typed_feed_is(self, session, rye, jar):
        self.fed(session, jar, [
            {"what": "rye", "g": 40.0, "role": "flour", "ingredient_id": None, "verified": "none"},
        ])
        assert self.used(session) == {rye.id: [40.0]}       # the jar's usual flour

    def test_a_blend_half_tapped_shares_only_the_rest(self, session, rye, jar):
        bread = ingredient_service.create(session, name="Bread flour", role="flour")
        jar.feed_flours = [
            JarFeedFlour(position=0, flour_type="rye", grams=30, ingredient_id=rye.id),
            JarFeedFlour(position=1, flour_type="bread", grams=10, ingredient_id=bread.id),
        ]
        session.flush()
        self.fed(session, jar, [
            {"what": "rye", "g": 31.0, "role": "flour", "ingredient_id": rye.id},
            {"what": "bread", "g": 9.0, "role": "flour", "ingredient_id": None},
        ], flour=40.0)
        assert self.used(session) == {rye.id: [31.0], bread.id: [9.0]}

    def test_an_older_feed_that_only_wrote_the_name_uses_the_split(self, session, rye, jar):
        bread = ingredient_service.create(session, name="Bread flour", role="flour")
        self.fed(session, jar, [
            {"what": "rye", "g": 40.0, "ingredient": "Bread flour", "verified": "tag"},
        ])
        assert self.used(session) == {rye.id: [40.0]} and bread.id not in self.used(session)
