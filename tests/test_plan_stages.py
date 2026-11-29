"""A recipe's own stages are the plan.

The planner used to lay every recipe out as the same pan loaf — machine mix,
kneading, a greased tin, one bake — and only borrow a duration here and there
from the recipe. A cast-iron boule with ten stages of its own came out as
that pan loaf, and "Start this bake" wrote it down. These hold the fix: the
stages are the plan, the levain is timed by the model, and a levain already
built is somewhere a plan can start from.

The recipe here is the one it went wrong on, stage for stage.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.models.bake import Bake
from app.models.enums import BakeMethod, BakeStatus, IngredientRole, JarOrigin
from app.models.feeding import Feeding
from app.models.jar import Jar
from app.models.recipe import Recipe, RecipeIngredient, RecipeStage, RecipeVersion
from app.services import bakeplan, followalong, timing
from app.services.bakeplan import PlanInputs
from app.services.units import f_to_c

#: name, minutes, °C, notes — "Sourdough bread-flour loaf (rye levain)" v2.
BOULE = (
    ("levain rise to peak", 660, 22.8, "on the counter at 73°F"),
    ("autolyse", 45, None, "flour + 330 g water, no salt yet"),
    ("mix", 15, None, "levain in, then salt + 20 g water"),
    ("bulk ferment", 240, 25.6, "4 sets of stretch-and-folds 30 min apart"),
    ("pre-shape", 20, None, "loose round, bench rest"),
    ("shape", 10, None, "tight boule, seam up"),
    ("final proof", 90, None, "poke springs back slowly"),
    ("bake (covered)", 20, f_to_c(475), "lid on"),
    ("bake (uncovered)", 25, f_to_c(450), "lid off, until deep brown"),
    ("cool", 60, None, "at least an hour before cutting"),
)
NAMES = [row[0] for row in BOULE]


def _at(hour: int, minute: int = 0, day: int = 1) -> datetime:
    return datetime(2026, 6, day, hour, minute, tzinfo=UTC)


NOW = _at(12)


def _recipe(session, stages=BOULE, *, levain=True) -> RecipeVersion:
    recipe = Recipe(name="Boule")
    session.add(recipe)
    session.flush()
    version = RecipeVersion(recipe_id=recipe.id, version=2, batch_flour_g=500.0)
    session.add(version)
    session.flush()
    lines = [("bread flour", IngredientRole.FLOUR, 100.0)]
    if levain:
        lines.append(("levain", IngredientRole.LEVAIN, 20.0))
    for seq, (name, role, pct) in enumerate(lines):
        session.add(
            RecipeIngredient(
                version_id=version.id, seq=seq, name=name, role=role,
                baker_pct=pct,
            )
        )
    for seq, (name, minutes, temp_c, notes) in enumerate(stages):
        session.add(
            RecipeStage(
                version_id=version.id, seq=seq, name=name,
                duration_min=minutes, temp_c=temp_c, notes=notes,
            )
        )
    session.commit()
    session.refresh(version)
    return version


def _jar(session) -> Jar:
    jar = Jar(name="Old Rye", origin=JarOrigin.HOMEMADE)
    session.add(jar)
    session.flush()
    # Fed an hour ago at 1:5:5: still rising, so a plan that builds a levain
    # from it has to wait.
    session.add(
        Feeding(
            jar_id=jar.id, fed_at=NOW - timedelta(hours=1),
            starter_g=10, flour_g=50, water_g=50,
        )
    )
    session.commit()
    return jar


def _inputs(session, version, **kw) -> PlanInputs:
    from dataclasses import replace

    return replace(
        bakeplan.default_inputs(session, version, now=NOW), **kw
    )


def _plan(session, version, inputs=None, jar=None):
    made, _, _ = bakeplan.build(
        session, version=version, jar=jar,
        inputs=inputs or _inputs(session, version), now=NOW, tz=UTC,
    )
    return made


# --- The stages are the plan --------------------------------------------


def test_the_boule_is_planned_as_its_own_ten_stages_in_order(session):
    version = _recipe(session)

    made = _plan(session, version)

    # The build the recipe leaves unsaid, then the recipe and nothing else.
    assert [one.name for one in made.steps] == [
        "Build the levain, and feed the jar", *NAMES
    ]
    # Every stage but the levain keeps the recipe's own duration.
    assert [one.duration_min for one in made.steps[2:]] == [
        float(row[1]) for row in BOULE[1:]
    ]


def test_nothing_of_the_pan_loaf_is_mixed_in(session):
    version = _recipe(session)

    keys = {one.key for one in _plan(session, version).steps}

    assert not keys & {"load", "knead", "program", "bag"}
    assert all("pan" not in one.name for one in _plan(session, version).steps)


def test_lid_on_and_lid_off_stay_two_steps_with_their_own_heat(session):
    version = _recipe(session)

    made = _plan(session, version)
    covered, uncovered = made.step("bake_covered"), made.step("bake_open")

    assert (covered.duration_min, uncovered.duration_min) == (20, 25)
    assert covered.spec.temp_c == pytest.approx(f_to_c(475))
    assert uncovered.spec.temp_c == pytest.approx(f_to_c(450))
    assert made.first_bake is covered


def test_the_stages_say_it_is_a_pot_and_no_bake_time_is_filled_in(session):
    version = _recipe(session)

    inputs = bakeplan.default_inputs(session, version, now=NOW)

    assert inputs.method is BakeMethod.DUTCH_OVEN
    assert inputs.bake_min is None
    assert inputs.program_id is None and inputs.knead_min is None
    # The recipe keeps its levain on the counter, so the form opens there.
    assert inputs.levain_temp_c == pytest.approx(22.8)


def test_a_recipe_with_no_stages_still_gets_the_generic_plan(session):
    version = _recipe(session, stages=())

    keys = [one.key for one in _plan(session, version).steps]

    assert keys == [
        "levain", "levain_rise", "load", "knead", "shape", "final_rise",
        "bake", "cool", "bag",
    ]


def test_a_stage_recipe_with_no_levain_is_given_none(session):
    version = _recipe(
        session, stages=(("mix", 10, None, None), ("bake", 40, 200.0, None)),
        levain=False,
    )

    assert [one.name for one in _plan(session, version).steps] == ["mix", "bake"]


# --- The levain is the planner's ----------------------------------------


def test_the_levain_stage_is_timed_by_the_model_and_says_so(session):
    version = _recipe(session)
    inputs = _inputs(session, version, levain_ratio=5.0, levain_temp_c=26.7)

    rise = _plan(session, version, inputs).step("levain_rise")

    assert rise.duration_min == pytest.approx(
        timing.predict_peak_h(5.0, 26.7) * 60
    )
    assert rise.duration_min != 660
    assert "timing model" in rise.spec.note
    assert "1:5:5" in rise.spec.note
    # ... and what the recipe had, so the two can be told apart.
    assert "11 h" in rise.spec.note
    assert rise.spec.model_min == pytest.approx(rise.duration_min)


def test_changing_the_levain_changes_only_the_levain(session):
    version = _recipe(session)

    def durations(**kw):
        made = _plan(session, version, _inputs(session, version, **kw))
        return {one.name: one.duration_min for one in made.steps}

    base = durations(levain_ratio=2.0, levain_temp_c=22.8)
    looser = durations(levain_ratio=5.0, levain_temp_c=22.8)
    warmer = durations(levain_ratio=2.0, levain_temp_c=28.0)

    assert looser["levain rise to peak"] > base["levain rise to peak"]
    assert warmer["levain rise to peak"] < base["levain rise to peak"]
    for other in (looser, warmer):
        assert {
            name: minutes for name, minutes in other.items()
            if name != "levain rise to peak"
        } == {
            name: minutes for name, minutes in base.items()
            if name != "levain rise to peak"
        }


# --- "My levain is already built" ---------------------------------------


def test_a_levain_already_built_starts_the_plan_when_it_was_built(session):
    version = _recipe(session)
    jar = _jar(session)
    built = NOW - timedelta(minutes=13)

    made = _plan(
        session, version,
        _inputs(session, version, levain_built_at=built), jar=jar,
    )

    # Exactly the ten stages: nothing to wait for, nothing to build.
    assert [one.name for one in made.steps] == NAMES
    assert made.step("wait") is None and made.step("levain") is None
    assert made.start == built
    assert made.steps[0].key == "levain_rise"
    assert made.steps[0].start == built
    assert not made.warnings


def test_without_it_the_same_jar_makes_the_plan_wait_and_build(session):
    version = _recipe(session)
    jar = _jar(session)

    keys = [one.key for one in _plan(session, version, jar=jar).steps]

    assert keys[:3] == ["wait", "levain", "levain_rise"]


def test_a_levain_built_long_ago_says_the_rest_is_behind(session):
    version = _recipe(session)

    made = _plan(
        session, version,
        _inputs(session, version, levain_built_at=NOW - timedelta(hours=20)),
    )

    assert any("Re-plan from now" in one for one in made.warnings)


# --- Written down as a bake ---------------------------------------------


def _start(session, version, inputs, **kw) -> Bake:
    made = _plan(session, version, inputs)
    bake = followalong.start_from_plan(
        session, version=version, plan=made, now=NOW, method=inputs.method,
        total_flour_g=500.0, **kw,
    )
    session.commit()
    return bake


def test_the_planned_bake_carries_the_recipes_stages(session):
    version = _recipe(session)
    inputs = _inputs(session, version, start_at=NOW)

    bake = _start(session, version, inputs)
    logs = list(bake.stage_logs)

    assert [log.name for log in logs] == [
        "Build the levain, and feed the jar", *NAMES
    ]
    assert [log.planned_min for log in logs[2:]] == [row[1] for row in BOULE[1:]]
    # Each step ends where the next begins.
    for before, after in zip(logs, logs[1:]):
        assert before.planned_end == after.planned_start
    # Notes and temperatures come across with the stage.
    by_name = {log.name: log for log in logs}
    assert by_name["autolyse"].notes == "flour + 330 g water, no salt yet"
    assert by_name["bulk ferment"].planned_temp_c == pytest.approx(25.6)
    assert by_name["bake (covered)"].planned_temp_c == pytest.approx(f_to_c(475))
    assert by_name["bake (uncovered)"].planned_temp_c == pytest.approx(f_to_c(450))
    # The whole bake is both halves, at the heat it goes in at.
    assert bake.bake_min == 45
    assert bake.oven_temp_c == pytest.approx(f_to_c(475))
    assert bake.method is BakeMethod.DUTCH_OVEN


def test_folds_and_the_preheat_land_on_the_right_stages(session):
    version = _recipe(session)

    bake = _start(session, version, _inputs(session, version, start_at=NOW))
    by_name = {log.name: log for log in bake.stage_logs}

    assert by_name["bulk ferment"].fold_sets
    assert by_name["bulk ferment"].fold_every_min
    # The pot is preheated for the first bake stage, and only that one.
    assert by_name["bake (covered)"].preheat_lead_min
    assert [
        log.name for log in bake.stage_logs if log.preheat_lead_min is not None
    ] == ["bake (covered)"]
    # The change of stage is the lid reminder, so there is no second one.
    assert all(log.lid_off_after_min is None for log in bake.stage_logs)


def test_an_already_built_levain_is_written_down_as_running(session):
    version = _recipe(session)
    built = NOW - timedelta(minutes=13)
    inputs = _inputs(session, version, levain_built_at=built)

    bake = _start(session, version, inputs, levain_built_at=built)
    logs = list(bake.stage_logs)

    assert [log.name for log in logs] == NAMES
    assert bake.status is BakeStatus.IN_PROGRESS
    assert bake.started_at == built
    assert logs[0].is_running and logs[0].actual_start == built
    assert logs[0].planned_start == built
    # Nothing is due at the moment of building: the first thing to be
    # reminded of is the levain coming ready.
    moments = [
        moment for log in logs for moment in followalong.stage_due_moments(log)
    ]
    assert min(moments) == logs[0].planned_end


# --- Through the page ---------------------------------------------------


def test_the_page_plans_the_boule_as_its_stages(client, session):
    version = _recipe(session)

    page = client.get("/plan", params={"version": version.id})

    assert page.status_code == 200
    order = [page.text.index(f">{name}") for name in NAMES]
    assert order == sorted(order)
    for wrong in ("load the machine", "rough estimate", "greased pan", "Bag it"):
        assert wrong not in page.text
    assert "timing model" in page.text
    assert 'placeholder="from the recipe"' in page.text


def test_start_this_bake_with_a_built_levain_writes_the_ten_stages(
    client, session
):
    version = _recipe(session)

    page = client.get(
        "/plan",
        params={"version": version.id, "built": "1",
                "built_at": "2020-01-01T02:05", "ratio": "5", "temp": "80"},
    )
    assert "Levain built at" in page.text
    assert "Build the levain" not in page.text

    response = client.post(
        "/plan/start",
        data={"version": version.id, "built": "1",
              "built_at": "2020-01-01T02:05", "ratio": "5", "temp": "80",
              "method": "dutch_oven"},
        follow_redirects=False,
    )
    assert response.status_code == 303

    bake = session.query(Bake).one()
    logs = list(bake.stage_logs)
    assert [log.name for log in logs] == NAMES
    assert logs[0].actual_start == datetime(2020, 1, 1, 7, 5, tzinfo=UTC)
    assert logs[0].planned_min == round(
        timing.predict_peak_h(5.0, f_to_c(80)) * 60
    )
    assert [log.planned_min for log in logs[1:]] == [row[1] for row in BOULE[1:]]
