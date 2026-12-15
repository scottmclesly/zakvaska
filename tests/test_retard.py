"""Bake next day: a shaped loaf into the fridge overnight, baked at an hour
the baker picks (services/retard.py).

What these pin down, in the order the feature was asked for: when the
button is there and when it is not, the prompt opening on twelve hours, the
warnings outside the recommended window, the final proof rewritten as a
cold retard with the rest of the day after it, the preheat before the
chosen hour and no alert in between, re-planning keeping that hour, and
"Back to tonight".
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.models.alert import Alert
from app.models.bake import Bake, BakeStageLog
from app.models.base import utcnow
from app.models.enums import AlertKind, BakeMethod, BakeStatus, IngredientRole
from app.models.recipe import Recipe, RecipeIngredient, RecipeVersion
from app.services import alerts as alert_service
from app.services import followalong, retard
from app.services.hints import HintBook

TZ = ZoneInfo("America/New_York")
#: 23:00 in New York, the evening this was asked for.
NIGHT = datetime(2026, 12, 15, 4, 0, tzinfo=UTC)


def _version(session, *, rye: bool = False) -> RecipeVersion:
    recipe = Recipe(name="Rye DIY" if rye else "Country loaf")
    session.add(recipe)
    session.flush()
    version = RecipeVersion(recipe_id=recipe.id, version=1, batch_flour_g=500.0)
    session.add(version)
    session.flush()
    flours = (
        [("whole rye flour", 80.0), ("bread flour", 20.0)]
        if rye
        else [("bread flour", 80.0), ("whole rye flour", 20.0)]
    )
    for seq, (name, pct) in enumerate(flours):
        session.add(
            RecipeIngredient(
                version_id=version.id, seq=seq, name=name,
                role=IngredientRole.FLOUR, baker_pct=pct,
            )
        )
    session.flush()
    return version


def _bake(
    session,
    now: datetime,
    *,
    shape: str = "running",
    proof_min_ago: int | None = None,
    rye: bool = False,
    proof: bool = True,
    preheat: int | None = 45,
) -> Bake:
    """A pot bake at the shaping, laid out on the clock around `now`.

    `shape` is "running" (begun five minutes ago), "done", or "bulk" (the
    bulk still going and the shaping not begun). `proof_min_ago` starts the
    final proof that long ago on the counter.
    """
    version = _version(session, rye=rye)
    bake = Bake(
        recipe_version_id=version.id, method=BakeMethod.DUTCH_OVEN,
        status=BakeStatus.IN_PROGRESS, started_at=now - timedelta(hours=6),
    )
    session.add(bake)
    session.flush()

    shape_start = now - timedelta(minutes=5)
    rows = [
        dict(name="Bulk ferment", step_key="bulk", planned_min=300,
             planned_start=shape_start - timedelta(minutes=300),
             actual_start=shape_start - timedelta(minutes=300),
             actual_end=None if shape == "bulk" else shape_start,
             hands_on=False, must_be_home=True),
        dict(name="Shape", step_key="shape", planned_min=15,
             planned_start=shape_start,
             actual_start=None if shape == "bulk" else shape_start,
             actual_end=shape_start + timedelta(minutes=5) if shape == "done" else None,
             hands_on=True, must_be_home=True),
    ]
    at = shape_start + timedelta(minutes=15)
    if proof:
        proof_start = (
            now - timedelta(minutes=proof_min_ago)
            if proof_min_ago is not None
            else None
        )
        if proof_start is not None:
            rows[1]["actual_end"] = proof_start
        rows.append(
            dict(name="Final proof", step_key="final_rise", planned_min=120,
                 planned_start=at, actual_start=proof_start,
                 notes="until it passes the poke test",
                 hands_on=False, must_be_home=True)
        )
        at += timedelta(minutes=120)
    rows += [
        dict(name="Bake", step_key="bake", planned_min=45, planned_start=at,
             planned_temp_c=246.1, preheat_lead_min=preheat,
             hands_on=True, must_be_home=True),
        dict(name="Cool on a rack", step_key="cool", planned_min=120,
             planned_start=at + timedelta(minutes=45),
             hands_on=False, must_be_home=False),
    ]
    for seq, row in enumerate(rows):
        session.add(BakeStageLog(bake_id=bake.id, seq=seq, **row))
    session.flush()
    session.refresh(bake)
    return bake


def _log(bake: Bake, key: str) -> BakeStageLog:
    return next(log for log in bake.stage_logs if log.step_key == key)


# --- When the button is there --------------------------------------------


class TestWhenItIsOffered:
    def test_while_shaping(self, session):
        bake = _bake(session, NIGHT, shape="running")
        found = retard.offer(bake, now=NIGHT)
        assert found is not None
        assert found.proof.step_key == "final_rise"

    def test_just_shaped(self, session):
        bake = _bake(session, NIGHT, shape="done")
        assert retard.offer(bake, now=NIGHT) is not None

    def test_early_in_a_proof_on_the_counter(self, session):
        bake = _bake(session, NIGHT, proof_min_ago=20)
        assert retard.offer(bake, now=NIGHT) is not None

    def test_not_once_the_proof_is_well_along(self, session):
        bake = _bake(session, NIGHT, proof_min_ago=45)
        assert retard.offer(bake, now=NIGHT) is None

    def test_not_before_the_shaping(self, session):
        bake = _bake(session, NIGHT, shape="bulk")
        assert retard.offer(bake, now=NIGHT) is None

    def test_not_for_a_recipe_with_no_final_proof(self, session):
        bake = _bake(session, NIGHT, shape="done", proof=False)
        assert retard.offer(bake, now=NIGHT) is None

    def test_not_for_a_finished_bake(self, session):
        bake = _bake(session, NIGHT, shape="done")
        bake.status = BakeStatus.DONE
        assert retard.offer(bake, now=NIGHT) is None

    def test_not_twice(self, session):
        bake = _bake(session, NIGHT, shape="done")
        retard.bake_next_day(
            session, bake, bake_at=NIGHT + timedelta(hours=12), now=NIGHT, tz=TZ
        )
        assert retard.offer(bake, now=NIGHT) is None


# --- The prompt -------------------------------------------------------------


class TestThePrompt:
    def test_opens_on_twelve_hours_from_now(self, session):
        bake = _bake(session, NIGHT, shape="done")
        found = retard.offer(bake, now=NIGHT + timedelta(seconds=40))
        assert found.default_bake_at == NIGHT + timedelta(hours=12)
        assert retard.judge(found, found.default_bake_at).label == "12 h 0 min"

    def test_counts_from_the_end_of_the_shaping_still_going(self, session):
        bake = _bake(session, NIGHT, shape="running")
        found = retard.offer(bake, now=NIGHT)
        # Shaping began five minutes ago and is planned for fifteen.
        assert found.fridge_from == NIGHT + timedelta(minutes=10)
        assert found.default_bake_at == NIGHT + timedelta(hours=12, minutes=10)

    def test_inside_the_window_says_nothing_more(self, session):
        found = retard.offer(_bake(session, NIGHT, shape="done"), now=NIGHT)
        verdict = retard.judge(found, NIGHT + timedelta(hours=18))
        assert verdict.warning is None and verdict.error is None

    def test_past_the_window_warns(self, session):
        found = retard.offer(_bake(session, NIGHT, shape="done"), now=NIGHT)
        verdict = retard.judge(found, NIGHT + timedelta(hours=27))
        assert verdict.error is None
        assert verdict.warning == (
            "That's 27 h 0 min in the fridge, past the recommended 24 h: "
            "expect an overproofed, very sour loaf."
        )

    def test_under_the_window_warns(self, session):
        found = retard.offer(_bake(session, NIGHT, shape="done"), now=NIGHT)
        verdict = retard.judge(found, NIGHT + timedelta(hours=6, minutes=30))
        assert verdict.error is None
        assert "6 h 30 min" in verdict.warning
        assert "under the recommended 12 h" in verdict.warning

    def test_a_rye_has_a_shorter_window(self, session):
        found = retard.offer(_bake(session, NIGHT, shape="done", rye=True), now=NIGHT)
        assert (found.dough, found.window) == ("rye", (8, 16))
        assert retard.judge(found, NIGHT + timedelta(hours=12)).warning is None
        late = retard.judge(found, NIGHT + timedelta(hours=18))
        assert "past the recommended 16 h" in late.warning

    def test_a_time_before_the_fridge_cannot_be_saved(self, session):
        found = retard.offer(_bake(session, NIGHT, shape="done"), now=NIGHT)
        assert retard.judge(found, NIGHT - timedelta(hours=1)).error
        assert retard.judge(found, NIGHT + timedelta(days=4)).error


# --- What pressing it does ----------------------------------------------------


class TestBakingNextDay:
    def test_the_proof_becomes_a_cold_retard_ending_at_the_chosen_hour(self, session):
        bake = _bake(session, NIGHT, shape="done")
        bake_at = NIGHT + timedelta(hours=12)
        log = retard.bake_next_day(session, bake, bake_at=bake_at, now=NIGHT, tz=TZ)

        assert log.name == "Cold retard (fridge)"
        assert log.step_key == "retard"
        assert log.planned_temp_c == pytest.approx(3.3)
        assert log.hold_until == bake_at
        # Shaped already, so it went in now.
        assert log.actual_start == NIGHT
        assert log.planned_end == bake_at
        assert not log.hands_on and not log.must_be_home
        assert "until it passes the poke test" in log.notes
        assert "Retarded overnight, chosen at 23:00" in log.notes

    def test_the_bake_and_cool_move_after_it(self, session):
        bake = _bake(session, NIGHT, shape="done")
        bake_at = NIGHT + timedelta(hours=12)
        retard.bake_next_day(session, bake, bake_at=bake_at, now=NIGHT, tz=TZ)

        assert _log(bake, "bake").planned_start == bake_at
        assert _log(bake, "cool").planned_start == bake_at + timedelta(minutes=45)
        drawn = followalong.drawn_steps(bake, now=NIGHT)
        assert [one.key for one in drawn] == [
            "bulk", "shape", "retard", "bake", "cool",
        ]

    def test_with_the_shaping_still_going_it_starts_when_that_ends(self, session):
        bake = _bake(session, NIGHT, shape="running")
        bake_at = NIGHT + timedelta(hours=12)
        log = retard.bake_next_day(session, bake, bake_at=bake_at, now=NIGHT, tz=TZ)
        assert log.actual_start is None
        assert log.planned_start == NIGHT + timedelta(minutes=10)
        assert log.planned_end == bake_at
        assert _log(bake, "bake").planned_start == bake_at

    def test_a_proof_begun_on_the_counter_says_so(self, session):
        bake = _bake(session, NIGHT, proof_min_ago=20)
        began = _log(bake, "final_rise").actual_start
        log = retard.bake_next_day(
            session, bake, bake_at=NIGHT + timedelta(hours=12), now=NIGHT, tz=TZ
        )
        assert log.actual_start == began
        assert "20 min on the counter first" in log.notes

    def test_a_warning_is_saved_with_the_step(self, session):
        bake = _bake(session, NIGHT, shape="done")
        log = retard.bake_next_day(
            session, bake, bake_at=NIGHT + timedelta(hours=27), now=NIGHT, tz=TZ
        )
        assert "past the recommended 24 h" in log.notes

    def test_too_late_is_refused(self, session):
        bake = _bake(session, NIGHT, proof_min_ago=60)
        with pytest.raises(retard.NotNow):
            retard.bake_next_day(
                session, bake, bake_at=NIGHT + timedelta(hours=12), now=NIGHT, tz=TZ
            )


class TestTheNightsAlerts:
    def test_the_preheat_comes_before_the_chosen_hour(self, session):
        bake = _bake(session, NIGHT, shape="done")
        bake_at = NIGHT + timedelta(hours=12)
        retard.bake_next_day(session, bake, bake_at=bake_at, now=NIGHT, tz=TZ)
        oven = _log(bake, "bake")
        assert followalong.preheat_moment(oven) == bake_at - timedelta(minutes=45)

    def test_a_bake_step_with_no_heads_up_gets_the_pots(self, session):
        bake = _bake(session, NIGHT, shape="done", preheat=None)
        bake_at = NIGHT + timedelta(hours=12)
        retard.bake_next_day(session, bake, bake_at=bake_at, now=NIGHT, tz=TZ)
        assert followalong.preheat_moment(_log(bake, "bake")) == (
            bake_at - timedelta(minutes=45)
        )

    def test_nothing_rings_in_between(self, session):
        bake = _bake(session, NIGHT, shape="done")
        bake_at = NIGHT + timedelta(hours=12)
        retard.bake_next_day(session, bake, bake_at=bake_at, now=NIGHT, tz=TZ)
        assert followalong.stage_due_moments(_log(bake, "retard")) == ()

        alert_service.reconcile(session, NIGHT)
        session.flush()
        ids = [log.id for log in bake.stage_logs]
        dues = sorted(
            (alert.due_at, alert.kind)
            for alert in session.scalars(
                select(Alert).where(Alert.stage_log_id.in_(ids))
            )
        )
        assert dues[0] == (bake_at - timedelta(minutes=45), AlertKind.PREHEAT_DUE)
        assert (bake_at, AlertKind.STAGE_DUE) in dues
        assert all(due >= bake_at - timedelta(minutes=45) for due, _ in dues)


class TestReplanning:
    def test_keeps_the_chosen_hour(self, session):
        bake = _bake(session, NIGHT, shape="done")
        bake_at = NIGHT + timedelta(hours=12)
        retard.bake_next_day(session, bake, bake_at=bake_at, now=NIGHT, tz=TZ)

        followalong.replan(session, bake, now=NIGHT + timedelta(hours=3, seconds=17))
        assert _log(bake, "retard").planned_end >= bake_at
        assert _log(bake, "bake").planned_start == bake_at

    def test_keeps_it_when_the_shaping_overran(self, session):
        bake = _bake(session, NIGHT, shape="running")
        bake_at = NIGHT + timedelta(hours=12)
        retard.bake_next_day(session, bake, bake_at=bake_at, now=NIGHT, tz=TZ)

        later = NIGHT + timedelta(minutes=40)
        followalong.replan(session, bake, now=later)
        held = _log(bake, "retard")
        assert held.planned_start == later
        assert held.planned_end == bake_at
        assert _log(bake, "bake").planned_start == bake_at


class TestBackToTonight:
    def test_puts_the_proof_back_and_replans_from_now(self, session):
        bake = _bake(session, NIGHT, shape="done", preheat=None)
        retard.bake_next_day(
            session, bake, bake_at=NIGHT + timedelta(hours=12), now=NIGHT, tz=TZ
        )
        later = NIGHT + timedelta(minutes=10)
        log = retard.back_to_tonight(session, bake, now=later)

        assert log.name == "Final proof"
        assert log.step_key == "final_rise"
        assert log.planned_min == 120
        assert log.planned_temp_c is None
        assert log.must_be_home and not log.hands_on
        assert log.notes == "until it passes the poke test"
        assert log.hold_until is None and log.retarded_from is None
        # On the counter since it went in the fridge: two hours from then.
        assert _log(bake, "bake").planned_start == NIGHT + timedelta(minutes=120)
        # The heads-up it was given goes with it.
        assert _log(bake, "bake").preheat_lead_min is None
        assert retard.retarded(bake) is None
        assert retard.offer(bake, now=later) is not None

    def test_nothing_to_take_back(self, session):
        bake = _bake(session, NIGHT, shape="done")
        with pytest.raises(retard.NotNow):
            retard.back_to_tonight(session, bake, now=NIGHT)

    def test_what_it_was_is_kept_on_the_step(self, session):
        bake = _bake(session, NIGHT, shape="done")
        log = retard.bake_next_day(
            session, bake, bake_at=NIGHT + timedelta(hours=12), now=NIGHT, tz=TZ
        )
        kept = json.loads(log.retarded_from)
        assert kept["name"] == "Final proof"
        assert kept["planned_min"] == 120


class TestHints:
    def test_the_fridge_step_has_its_own_tips(self, session):
        bake = _bake(session, NIGHT, shape="done")
        log = retard.bake_next_day(
            session, bake, bake_at=NIGHT + timedelta(hours=12), now=NIGHT, tz=TZ
        )
        ids = {hint.id for hint in HintBook(session).step(log, bake)}
        assert "retard-cover-it" in ids
        assert "retard-straight-to-oven" in ids
        assert "proof-poke-test" not in ids

    def test_a_rye_is_told_to_look_for_cracks(self, session):
        bake = _bake(session, NIGHT, shape="done", rye=True)
        log = retard.bake_next_day(
            session, bake, bake_at=NIGHT + timedelta(hours=12), now=NIGHT, tz=TZ
        )
        ids = {hint.id for hint in HintBook(session).step(log, bake)}
        assert "rye-retard-finish-on-counter" in ids
        assert "retard-straight-to-oven" not in ids


# --- On the page ----------------------------------------------------------------


def _page_bake(session, **kwargs) -> int:
    bake = _bake(session, utcnow(), **kwargs)
    session.commit()
    bake_id = bake.id
    session.rollback()
    session.expire_all()
    return bake_id


class TestOnThePage:
    def test_the_button_shows_at_the_shaping(self, client, session):
        bake_id = _page_bake(session, shape="running")
        page = client.get(f"/bakes/{bake_id}").text
        assert f'href="/bakes/{bake_id}/next-day"' in page
        assert "Bake next day" in page

    def test_not_during_the_bulk(self, client, session):
        bake_id = _page_bake(session, shape="bulk")
        page = client.get(f"/bakes/{bake_id}").text
        assert f'/bakes/{bake_id}/next-day"' not in page

    def test_the_prompt_opens_on_twelve_hours(self, client, session):
        bake_id = _page_bake(session, shape="done")
        page = client.get(f"/bakes/{bake_id}/next-day").text
        assert "When do you want to bake?" in page
        expected = (utcnow() + timedelta(hours=12)).astimezone(TZ)
        assert f'value="{expected:%Y-%m-%dT%H:%M}"' in page
        assert "In the fridge for <strong>12 h 0 min</strong>" in page

    def test_the_readout_warns_as_the_hour_changes(self, client, session):
        bake_id = _page_bake(session, shape="done")
        late = (utcnow() + timedelta(hours=27, minutes=1)).astimezone(TZ)
        part = client.get(
            f"/bakes/{bake_id}/next-day/check",
            params={"bake_at": f"{late:%Y-%m-%dT%H:%M}"},
        ).text
        assert "past the recommended 24 h" in part

    def test_save_and_take_back(self, client, session):
        bake_id = _page_bake(session, shape="done")
        bake_at = (utcnow() + timedelta(hours=14)).astimezone(TZ)
        response = client.post(
            f"/bakes/{bake_id}/next-day",
            data={"bake_at": f"{bake_at:%Y-%m-%dT%H:%M}"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        page = client.get(f"/bakes/{bake_id}").text
        assert "Cold retard (fridge)" in page
        assert "Back to tonight" in page
        assert f'/bakes/{bake_id}/next-day"' not in page

        response = client.post(
            f"/bakes/{bake_id}/next-day/undo", follow_redirects=False
        )
        assert response.status_code == 303
        session.expire_all()
        logs = session.scalars(
            select(BakeStageLog).where(BakeStageLog.bake_id == bake_id)
        ).all()
        assert "Final proof" in [log.name for log in logs]
        assert all(log.retarded_from is None for log in logs)

    def test_an_hour_before_the_fridge_is_sent_back(self, client, session):
        bake_id = _page_bake(session, shape="done")
        early = (utcnow() - timedelta(hours=1)).astimezone(TZ)
        response = client.post(
            f"/bakes/{bake_id}/next-day",
            data={"bake_at": f"{early:%Y-%m-%dT%H:%M}"},
            follow_redirects=False,
        )
        assert response.status_code == 422
        assert "before the dough would go in the fridge" in response.text
