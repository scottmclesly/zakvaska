"""The assistant's tools (app/services/assistant/tools.py), against the demo
notebook: every one answers, the writes land the rows the pages write, and
nothing an assistant can do deletes anything."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models.alert import Alert
from app.models.bake import Bake, BakeStageLog
from app.models.base import utcnow
from app.models.enums import BakeStatus
from app.models.feeding import Feeding
from app.models.jar import Jar
from app.models.observation import Observation
from app.services import alerts as alert_service
from app.services import demo, settings_store
from app.services import recipes as recipe_service
from app.services.assistant import tools
from app.services.assistant.tools import ToolError


@pytest.fixture
def notebook(session):
    """The demo notebook, loaded the way the button does."""
    assert demo.load(session, utcnow())
    session.commit()
    return session


def call(session, name, **args):
    answer = tools.call(name, args, session=session)
    json.dumps(answer)  # plain JSON, every time
    return answer


def jar_named(session, name: str) -> Jar:
    return session.scalars(select(Jar).where(Jar.name == name)).one()


def borodinsky(session):
    recipe = next(r for r in recipe_service.list_recipes(session) if r.name == "Borodinsky (demo)")
    return recipe.latest_version


def a_levain_bake(session) -> int:
    """A bake whose plan begins with a levain rising, from the library."""
    jar = jar_named(session, "Rye (demo)")
    for version in recipe_service.plannable_versions(session):
        made = call(session, "plan_bake", version_id=version.id, jar_id=jar.id)
        bake = session.get(Bake, made["bake_id"])
        if any(log.step_key == "levain_rise" for log in bake.stage_logs):
            return bake.id
    raise AssertionError("no recipe in the library plans a levain rise")


class TestTheRegistry:
    def test_every_tool_is_described_for_an_assistant(self):
        assert len(tools.REGISTRY) >= 19
        for name, one in tools.REGISTRY.items():
            assert one.name == name
            assert len(one.description) > 40, name
            schema = one.input_schema
            assert schema["type"] == "object" and schema["additionalProperties"] is False
            assert set(one.required) <= set(schema["properties"]), name
            for prop in schema["properties"].values():
                assert "type" in prop, name

    def test_start_here_is_first(self):
        assert next(iter(tools.REGISTRY)) == "whats_happening"

    def test_nothing_deletes(self):
        for name in tools.REGISTRY:
            for word in ("delete", "remove", "archive", "clear", "undo", "drop"):
                assert word not in name, name

    def test_reads_and_writes_are_said(self):
        writes = {name for name, one in tools.REGISTRY.items() if not one.read_only}
        assert writes == {
            "log_feeding", "start_step", "finish_step", "answer_peak", "replan_bake",
            "add_note", "plan_bake", "snooze_alert", "dismiss_alert",
            "edit_feeding", "edit_note", "edit_step", "edit_bake_result", "edit_jar",
            "edit_recipe",
        }

    def test_a_wrong_call_is_said_plainly(self, notebook):
        with pytest.raises(ToolError, match="no tool called"):
            tools.call("format_disk", {}, session=notebook)
        with pytest.raises(ToolError, match="no argument called colour"):
            tools.call("list_jars", {"colour": "red"}, session=notebook)
        with pytest.raises(ToolError, match="needs jar_id"):
            tools.call("get_jar", {}, session=notebook)
        with pytest.raises(ToolError, match="no jar 999"):
            tools.call("get_jar", {"jar_id": 999}, session=notebook)


class TestReading:
    def test_whats_happening(self, notebook):
        now = call(notebook, "whats_happening")
        assert now["time_zone"] == "America/New_York"
        assert now["units"] == {"temperature": "°F", "weight": "grams", "liquids": "gallons, quarts, cups"}
        assert {jar["name"] for jar in now["jars"]} == {"Rye (demo)", "Soviet rye (demo)"}
        for jar in now["jars"]:
            assert jar["life"] in ("active", "hungry", "overdue", "resting")
            assert jar["next_feed_due"]

    def test_every_read_tool_answers(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        version = borodinsky(notebook)
        bake = notebook.scalars(select(Bake)).first()
        call(notebook, "list_jars")
        detail = call(notebook, "get_jar", jar_id=jar.id, events=3)
        assert len(detail["timeline"]) == 3
        assert detail["timeline"][0]["kind"] in ("feeding", "observation", "state_change")
        assert call(notebook, "list_bakes")["bakes"]
        full = call(notebook, "get_bake", bake_id=bake.id)
        assert full["steps"] and full["result"]["rating"]
        recipes = call(notebook, "list_recipes")["recipes"]
        assert any(r["dough"] == "rye" for r in recipes)
        call(notebook, "plan_timing", version_id=version.id, jar_id=jar.id)
        call(notebook, "box_readings")
        call(notebook, "hints_for_step", bake_id=bake.id)

    def test_a_read_leaves_nothing_behind(self, notebook):
        before = notebook.scalar(select(Bake.id).order_by(Bake.id.desc()))
        call(notebook, "plan_timing", version_id=borodinsky(notebook).id)
        assert notebook.scalar(select(Bake.id).order_by(Bake.id.desc())) == before

    def test_a_recipe_in_baker_s_percentages_and_grams(self, notebook):
        version = borodinsky(notebook)
        answer = call(notebook, "get_recipe", recipe_id=version.recipe_id, flour="500 g")
        assert answer["dough"] == "rye"
        flour = next(one for one in answer["ingredients"] if one["role"] == "flour")
        assert flour["grams"] == pytest.approx(flour["baker_pct"] * 5)
        assert answer["batch"]["total_flour"] == "500 g"
        assert answer["stages"]

    def test_amounts_come_back_in_the_unit_on_display(self, notebook):
        settings_store.set_setting(notebook, "weight_unit", "us_weight")
        settings_store.set_setting(notebook, "temp_unit", "C")
        notebook.commit()
        version = borodinsky(notebook)
        answer = call(notebook, "get_recipe", recipe_id=version.recipe_id, flour="1 lb")
        assert answer["batch"]["total_flour"] == "1 lb"
        assert all("oz" in one["amount"] or "lb" in one["amount"] for one in answer["ingredients"])
        assert call(notebook, "whats_happening")["units"]["temperature"] == "°C"

    def test_a_rye_bake_never_gets_wheat_s_tips(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        made = call(notebook, "plan_bake", version_id=borodinsky(notebook).id, jar_id=jar.id)
        bake = notebook.get(Bake, made["bake_id"])
        from app.services.hints import BY_ID

        for log in bake.stage_logs:
            answer = call(notebook, "hints_for_step", bake_id=bake.id, step_id=log.id)
            assert answer["dough"] == "rye"
            for hint in answer["hints"]:
                doughs = BY_ID[hint["hint_id"]].doughs
                assert not doughs or "rye" in doughs, hint["hint_id"]


class TestFeeding:
    def test_it_writes_the_row_the_fed_it_form_writes(self, notebook, client):
        jar = jar_named(notebook, "Rye (demo)")
        page = client.post(
            f"/jars/{jar.id}/feed",
            data={"starter_g": "20", "flour_g": "40", "water_g": "40"},
            follow_redirects=False,
        )
        assert page.status_code == 303
        answer = call(notebook, "log_feeding", jar_id=jar.id, starter="20", flour="40 g", water="40")
        assert answer["logged"] and answer["source"] == "assistant"
        notebook.expire_all()
        by_page, by_tool = notebook.scalars(
            select(Feeding).where(Feeding.jar_id == jar.id).order_by(Feeding.id.desc()).limit(2)
        ).all()[::-1]
        for column in ("starter_g", "flour_g", "water_g", "flour_type", "water_ingredient_id",
                       "water_temp_c", "ambient_temp_c", "notes"):
            assert getattr(by_page, column) == getattr(by_tool, column), column
        assert by_page.source == "manual" and by_tool.source == "assistant"

    def test_feeding_settles_the_jar_s_alert(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        alert_service.reconcile(notebook, utcnow() + timedelta(hours=4))
        notebook.commit()
        assert notebook.scalars(select(Alert).where(Alert.jar_id == jar.id, Alert.acknowledged_at.is_(None))).all()
        call(notebook, "log_feeding", jar_id=jar.id, starter="20", flour="40", water="40")
        notebook.expire_all()
        fired = notebook.scalars(
            select(Alert).where(Alert.jar_id == jar.id, Alert.fired_at.is_not(None))
        ).all()
        assert fired and all(one.acknowledged_at is not None for one in fired)

    def test_written_out_amounts_and_display_units(self, notebook):
        settings_store.set_setting(notebook, "weight_unit", "us_weight")
        notebook.commit()
        jar = jar_named(notebook, "Rye (demo)")
        answer = call(notebook, "log_feeding", jar_id=jar.id, starter="1", flour="50 g",
                      water="1/4 cup", water_temp=78, room_temp=72)
        feeding = notebook.get(Feeding, answer["feeding_id"])
        assert feeding.starter_g == pytest.approx(28.35, abs=0.01)  # a bare 1 is an ounce
        assert feeding.flour_g == 50
        assert feeding.water_g == pytest.approx(59, abs=1)
        assert feeding.water_temp_c == pytest.approx(25.56, abs=0.01)  # °F by default
        assert answer["starter"] == "1 oz"

    def test_the_same_request_twice_is_one_feeding(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        first = call(notebook, "log_feeding", jar_id=jar.id, starter="20", flour="40",
                     water="40", request_id="abc")
        again = call(notebook, "log_feeding", jar_id=jar.id, starter="20", flour="40",
                     water="40", request_id="abc")
        assert first["logged"] and not again["logged"] and again["already_logged"]
        assert first["feeding_id"] == again["feeding_id"]

    @pytest.mark.parametrize("args, said", [
        ({"starter": "a handful"}, "starter"),
        ({"starter": "-5"}, "negative"),
        ({"fed_at": "2099-01-01T08:00"}, "future"),
        ({"fed_at": "next tuesday"}, "not a time"),
        ({"schedule": "sometimes"}, "keep or shift"),
    ])
    def test_what_it_will_not_write(self, notebook, args, said):
        jar = jar_named(notebook, "Rye (demo)")
        base = {"jar_id": jar.id, "starter": "20", "flour": "40", "water": "40"}
        count = notebook.scalar(select(Feeding.id).order_by(Feeding.id.desc()))
        with pytest.raises(ToolError, match=said):
            tools.call("log_feeding", {**base, **args}, session=notebook)
        assert notebook.scalar(select(Feeding.id).order_by(Feeding.id.desc())) == count

    def test_the_timeline_says_who_wrote_it(self, notebook, client):
        jar = jar_named(notebook, "Rye (demo)")
        call(notebook, "log_feeding", jar_id=jar.id, starter="20", flour="40", water="40")
        call(notebook, "add_note", jar_id=jar.id, text="Domed and glossy", peaked=True)
        page = client.get(f"/jars/{jar.id}").text
        assert page.count("by assistant") == 2


class TestABake:
    def test_plan_bake_writes_the_plan_the_planner_writes(self, notebook, client):
        jar = jar_named(notebook, "Rye (demo)")
        version = borodinsky(notebook)
        made = call(notebook, "plan_bake", version_id=version.id, jar_id=jar.id)
        page = client.post("/plan/start", data={"version": version.id, "jar": jar.id},
                           follow_redirects=False)
        assert page.status_code == 303
        notebook.expire_all()
        by_tool = notebook.get(Bake, made["bake_id"])
        by_page = notebook.get(Bake, int(page.headers["location"].rsplit("/", 1)[1]))
        shape = lambda bake: [(log.name, log.step_key, log.planned_min, log.hands_on)  # noqa: E731
                              for log in bake.stage_logs]
        assert shape(by_tool) == shape(by_page)
        assert by_tool.status == by_page.status

    def test_start_and_finish_a_step(self, notebook, client):
        jar = jar_named(notebook, "Rye (demo)")
        made = call(notebook, "plan_bake", version_id=borodinsky(notebook).id, jar_id=jar.id,
                    start_at=(utcnow() + timedelta(hours=2)).isoformat())
        bake_id = made["bake_id"]
        assert made["bake_state"]["status"] == "planned"
        started = call(notebook, "start_step", bake_id=bake_id)
        assert started["step_started"] and started["bake_state"]["status"] == "in_progress"
        again = call(notebook, "start_step", bake_id=bake_id, step_id=started["step"]["step_id"])
        assert again["already_running"]
        done = call(notebook, "finish_step", bake_id=bake_id)
        assert done["step_finished"] and done["step"]["state"] == "done"
        log = notebook.get(BakeStageLog, done["step"]["step_id"])
        assert log.source == "assistant"
        assert "by assistant" in client.get(f"/bakes/{bake_id}").text
        # A tap on the page is the page's say-so, and clears the mark.
        client.post(f"/bakes/{bake_id}/stages/{log.id}/clear")
        client.post(f"/bakes/{bake_id}/stages/{log.id}/start")
        notebook.expire_all()
        assert notebook.get(BakeStageLog, log.id).source is None

    def test_a_finished_step_is_not_started_again(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        bake_id = call(notebook, "plan_bake", version_id=borodinsky(notebook).id, jar_id=jar.id)["bake_id"]
        step = call(notebook, "finish_step", bake_id=bake_id,
                    step_id=notebook.get(Bake, bake_id).stage_logs[0].id)["step"]
        with pytest.raises(ToolError, match="already done"):
            tools.call("start_step", {"bake_id": bake_id, "step_id": step["step_id"]}, session=notebook)

    def test_the_levain_peak_is_asked_and_kept(self, notebook):
        bake_id = a_levain_bake(notebook)
        with pytest.raises(ToolError, match="no finished levain rise"):
            tools.call("answer_peak", {"bake_id": bake_id, "at_peak": True}, session=notebook)
        rise = next(log for log in notebook.get(Bake, bake_id).stage_logs
                    if log.step_key == "levain_rise")
        call(notebook, "start_step", bake_id=bake_id, step_id=rise.id)
        done = call(notebook, "finish_step", bake_id=bake_id)
        assert done["step"]["step_id"] == rise.id
        assert done["ask_was_levain_at_peak"] is True
        answer = call(notebook, "answer_peak", bake_id=bake_id, at_peak=True)
        assert answer["step"]["at_peak"] is True and answer["step"]["by_assistant"]

    def test_replan_moves_what_is_left(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        bake_id = call(notebook, "plan_bake", version_id=borodinsky(notebook).id, jar_id=jar.id,
                       start_at=(utcnow() - timedelta(hours=3)).isoformat())["bake_id"]
        answer = call(notebook, "replan_bake", bake_id=bake_id)
        assert answer["moved"] > 0
        assert answer["bake_state"]["now"]["behind_min"] == 0

    def test_a_note_on_a_step_is_added_after_what_is_there(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        bake_id = call(notebook, "plan_bake", version_id=borodinsky(notebook).id, jar_id=jar.id)["bake_id"]
        first = notebook.get(Bake, bake_id).stage_logs[0]
        brief = first.notes
        answer = call(notebook, "add_note", bake_id=bake_id, step_id=first.id, text="Smells of malt")
        assert answer["step"]["notes"] == (f"{brief}\nSmells of malt" if brief else "Smells of malt")

    def test_a_note_goes_on_one_thing(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        with pytest.raises(ToolError, match="one of them"):
            tools.call("add_note", {"text": "x"}, session=notebook)
        with pytest.raises(ToolError, match="one of them"):
            tools.call("add_note", {"text": "x", "jar_id": jar.id, "bake_id": 1}, session=notebook)
        seen = call(notebook, "add_note", jar_id=jar.id, text="smells of yoghurt")
        observation = notebook.get(Observation, seen["observation_id"])
        assert observation.source == "assistant" and not observation.peaked

    def test_a_finished_bake_has_nothing_to_replan(self, notebook):
        bake = notebook.scalars(select(Bake).where(Bake.status == BakeStatus.DONE)).first()
        with pytest.raises(ToolError, match="nothing left to move"):
            tools.call("replan_bake", {"bake_id": bake.id}, session=notebook)


class TestAlerts:
    def _fired(self, session):
        later = utcnow() + timedelta(hours=4)
        alert_service.reconcile(session, later)
        session.commit()
        return alert_service.showing(session, later)[0]

    def test_snooze(self, notebook):
        alert = self._fired(notebook)
        answer = call(notebook, "snooze_alert", alert_id=alert.id, minutes=30)
        assert answer["snoozed"]
        notebook.expire_all()
        assert notebook.get(Alert, alert.id).snoozed_until is not None
        with pytest.raises(ToolError, match="between 1 and"):
            tools.call("snooze_alert", {"alert_id": alert.id, "minutes": 5000}, session=notebook)

    def test_dismiss(self, notebook):
        alert = self._fired(notebook)
        assert call(notebook, "dismiss_alert", alert_id=alert.id)["dismissed"]
        notebook.expire_all()
        assert notebook.get(Alert, alert.id).acknowledged_at is not None
