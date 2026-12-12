"""The assistant's corrections (edit_* in app/services/assistant/tools.py):
each changes what the page's own form changes, with the form's checks; the
panel can take each back; a recipe edit is a new version; nothing goes."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.models.bake import Bake, BakeStageLog
from app.models.base import utcnow
from app.models.enums import BakeStatus, JarState
from app.models.feeding import Feeding
from app.models.jar import Jar
from app.models.observation import Observation
from app.models.recipe import RecipeVersion
from app.services import demo
from app.services import jars as jar_service
from app.services import recipes as recipe_service
from app.services.assistant import tools, undo
from app.services.assistant.tools import ToolError

from tests.test_assistant_tools import borodinsky, call, jar_named


@pytest.fixture
def notebook(session):
    assert demo.load(session, utcnow())
    session.commit()
    return session


def edit(session, name, **args):
    """Run an edit as the panel does: snapshot, call, record, so it can be
    undone."""
    snapshot = undo.before(session, name, args)
    answer = tools.call(name, args, session=session)
    return answer, undo.record(session, name, snapshot, answer)


def take_back(session, action):
    done = undo.undo(session, action, utcnow())
    session.commit()
    session.expire_all()
    return done


def a_feed(session, jar_name="Rye (demo)") -> Feeding:
    jar = jar_named(session, jar_name)
    return session.scalars(
        select(Feeding).where(Feeding.jar_id == jar.id).order_by(Feeding.fed_at.desc())
    ).first()


class TestEditFeeding:
    def test_flour_and_amounts_change_and_undo_puts_them_back(self, notebook, client):
        feed = a_feed(notebook)
        was = (feed.flour_type, feed.flour_g, feed.starter_g, feed.source, feed.fed_at)
        answer, action = edit(notebook, "edit_feeding", feeding_id=feed.id,
                              flour_type="light rye", flour="55 g")
        assert answer["changed"]["flour_type"] == {"from": was[0], "to": "light rye"}
        assert answer["changed"]["flour"]["to"] == "55 g"
        notebook.expire_all()
        feed = notebook.get(Feeding, feed.id)
        assert (feed.flour_type, feed.flour_g) == ("light rye", 55.0)
        assert feed.starter_g == was[2] and feed.fed_at == was[4]
        # How it was first written stays; who changed it is said.
        assert feed.source == was[3] and feed.edited_by == "assistant"
        assert "edited by assistant" in client.get(f"/jars/{feed.jar_id}").text
        assert action["kind"] == "row"
        take_back(notebook, action)
        feed = notebook.get(Feeding, feed.id)
        assert (feed.flour_type, feed.flour_g, feed.edited_by) == (was[0], was[1], None)

    def test_the_form_checks_hold(self, notebook):
        feed = a_feed(notebook)
        with pytest.raises(ToolError):
            tools.call("edit_feeding", {"feeding_id": feed.id, "flour": "a handful"}, session=notebook)
        with pytest.raises(ToolError, match="future"):
            tools.call("edit_feeding", {"feeding_id": feed.id,
                       "fed_at": (utcnow() + timedelta(days=1)).isoformat()}, session=notebook)
        with pytest.raises(ToolError, match="no feeding"):
            tools.call("edit_feeding", {"feeding_id": 99999, "notes": "x"}, session=notebook)
        with pytest.raises(ToolError, match="Say what to change"):
            tools.call("edit_feeding", {"feeding_id": feed.id}, session=notebook)

    def test_undo_refuses_after_a_later_change(self, notebook):
        feed = a_feed(notebook)
        _answer, action = edit(notebook, "edit_feeding", feeding_id=feed.id, notes="first")
        tools.call("edit_feeding", {"feeding_id": feed.id, "notes": "second"}, session=notebook)
        with pytest.raises(undo.UndoError, match="changed again"):
            undo.undo(notebook, action, utcnow())

    def test_nothing_is_deleted(self, notebook):
        count = notebook.scalar(select(func.count(Feeding.id)))
        feed = a_feed(notebook)
        edit(notebook, "edit_feeding", feeding_id=feed.id, water="45 g")
        assert notebook.scalar(select(func.count(Feeding.id))) == count


class TestEditNote:
    def test_text_and_peak(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        seen = jar_service.log_observation(notebook, jar, observed_at=utcnow(), notes="bubbly")
        notebook.commit()
        answer, action = edit(notebook, "edit_note", observation_id=seen.id, text="very bubbly", peaked=True)
        assert answer["changed"] == {"text": {"from": "bubbly", "to": "very bubbly"},
                                     "peaked": {"from": False, "to": True}}
        notebook.expire_all()
        seen = notebook.get(Observation, seen.id)
        assert seen.notes == "very bubbly" and seen.peaked and seen.edited_by == "assistant"
        take_back(notebook, action)
        seen = notebook.get(Observation, seen.id)
        assert seen.notes == "bubbly" and not seen.peaked and seen.edited_by is None


def a_running_bake(notebook):
    jar = jar_named(notebook, "Rye (demo)")
    made = call(notebook, "plan_bake", version_id=borodinsky(notebook).id, jar_id=jar.id,
                start_at=(utcnow() + timedelta(hours=2)).isoformat())
    bake_id = made["bake_id"]
    call(notebook, "start_step", bake_id=bake_id, at=(utcnow() - timedelta(hours=1)).isoformat())
    done = call(notebook, "finish_step", bake_id=bake_id)
    return bake_id, done["step"]["step_id"]


class TestEditStep:
    def test_times_and_notes_and_undo(self, notebook):
        bake_id, step_id = a_running_bake(notebook)
        row = notebook.get(BakeStageLog, step_id)
        start_was, end_was = row.actual_start, row.actual_end
        earlier = (utcnow() - timedelta(hours=3)).isoformat()
        answer, action = edit(notebook, "edit_step", bake_id=bake_id, step_id=step_id,
                              started_at=earlier, notes="started late")
        assert set(answer["changed"]) == {"started", "notes"}
        notebook.expire_all()
        row = notebook.get(BakeStageLog, step_id)
        assert row.actual_start < start_was and row.notes == "started late"
        assert row.source == "assistant"
        take_back(notebook, action)
        row = notebook.get(BakeStageLog, step_id)
        assert row.actual_start == start_was and row.actual_end == end_was

    def test_a_finish_before_its_start_is_refused(self, notebook):
        bake_id, step_id = a_running_bake(notebook)
        with pytest.raises(ToolError, match="before it started"):
            tools.call("edit_step", {"bake_id": bake_id, "step_id": step_id,
                       "finished_at": (utcnow() - timedelta(hours=5)).isoformat()}, session=notebook)


class TestEditBakeResult:
    def test_like_the_form_and_undo_takes_a_new_result_away(self, notebook, client):
        bake_id, _ = a_running_bake(notebook)
        answer, action = edit(notebook, "edit_bake_result", bake_id=bake_id, rating=4, crumb="open")
        assert answer["result"]["rating"] == 4
        notebook.expire_all()
        bake = notebook.get(Bake, bake_id)
        assert bake.result.crumb == "open" and bake.status.is_finished  # as the form does
        take_back(notebook, action)
        bake = notebook.get(Bake, bake_id)
        assert bake.result is None and bake.status is BakeStatus.IN_PROGRESS

    def test_only_given_fields_change_and_rating_is_checked(self, notebook, client):
        bake_id, _ = a_running_bake(notebook)
        client.post(f"/bakes/{bake_id}/result", data={"rating": "3", "crust": "thick", "taste": "sour"})
        notebook.expire_all()
        _answer, action = edit(notebook, "edit_bake_result", bake_id=bake_id, taste="very sour")
        notebook.expire_all()
        result = notebook.get(Bake, bake_id).result
        assert (result.rating, result.crust, result.taste) == (3, "thick", "very sour")
        take_back(notebook, action)
        assert notebook.get(Bake, bake_id).result.taste == "sour"
        with pytest.raises(ToolError, match="1 to 5"):
            tools.call("edit_bake_result", {"bake_id": bake_id, "rating": 9}, session=notebook)


class TestEditJar:
    def test_the_same_change_as_the_edit_page(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        answer, action = edit(notebook, "edit_jar", jar_id=jar.id, flour_type="light rye",
                              state="fridge", feeds_per_day=1)
        assert set(answer["changed"]) == {"flour_type", "state", "feeds_per_day"}
        notebook.expire_all()
        jar = notebook.get(Jar, jar.id)
        assert jar.flour_type == "light rye" and jar.state is JarState.FRIDGE and jar.feeds_per_day == 1
        assert any(c.note == "Changed by assistant" and c.to_state is JarState.FRIDGE
                   for c in jar.state_changes)
        take_back(notebook, action)
        jar = notebook.get(Jar, jar.id)
        assert jar.state is JarState.ACTIVE and jar.flour_type != "light rye"

    def test_the_forms_refusals(self, notebook):
        jar = jar_named(notebook, "Rye (demo)")
        with pytest.raises(ToolError, match="needs a name"):
            tools.call("edit_jar", {"jar_id": jar.id, "name": ""}, session=notebook)
        with pytest.raises(ToolError):
            tools.call("edit_jar", {"jar_id": jar.id, "cap_color": "blue-ish"}, session=notebook)
        with pytest.raises(ToolError):
            tools.call("edit_jar", {"jar_id": jar.id, "feeds_per_day": 3}, session=notebook)


class TestEditRecipe:
    def test_a_new_version_and_the_old_one_kept(self, notebook):
        version = borodinsky(notebook)
        recipe_id, old_number = version.recipe_id, version.version
        old_lines = [(i.name, i.baker_pct) for i in version.ingredients]
        answer, action = edit(notebook, "edit_recipe", recipe_id=recipe_id, notes="less coriander")
        assert answer["new_version"] == old_number + 1 and action is None
        notebook.expire_all()
        recipe = recipe_service.get_recipe(notebook, recipe_id)
        assert recipe.latest_version.notes == "less coriander"
        assert [(i.name, i.baker_pct) for i in recipe.latest_version.ingredients] == old_lines
        old = notebook.scalars(select(RecipeVersion).where(
            RecipeVersion.recipe_id == recipe_id, RecipeVersion.version == old_number)).one()
        assert [(i.name, i.baker_pct) for i in old.ingredients] == old_lines

    def test_ingredients_replace_the_list_with_the_forms_checks(self, notebook):
        recipe_id = borodinsky(notebook).recipe_id
        answer = call(notebook, "edit_recipe", recipe_id=recipe_id, ingredients=[
            {"name": "Rye flour", "role": "flour", "pct": 100},
            {"name": "Water", "role": "water", "pct": 80},
            {"name": "Salt", "role": "salt", "pct": 2},
        ])
        notebook.expire_all()
        latest = recipe_service.get_recipe(notebook, recipe_id).latest_version
        assert latest.version == answer["new_version"]
        assert [(i.name, i.baker_pct) for i in latest.ingredients] == [
            ("Rye flour", 100.0), ("Water", 80.0), ("Salt", 2.0)]
        with pytest.raises(ToolError, match="Percentage"):
            tools.call("edit_recipe", {"recipe_id": recipe_id,
                       "ingredients": [{"name": "Rye", "role": "flour"}]}, session=notebook)


class TestThePanelLine:
    def test_a_correction_reads_from_and_to(self, notebook):
        from app.services.assistant import chat

        feed = a_feed(notebook)
        answer = tools.call("edit_feeding", {"feeding_id": feed.id, "flour_type": "light rye"},
                            session=notebook)
        label = chat.action_label(notebook, "edit_feeding", {}, answer)
        assert label.startswith(f"Changed feed {feed.id} (Rye (demo)): flour type ")
        assert label.endswith("→ light rye")
