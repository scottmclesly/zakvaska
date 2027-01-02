"""A bake begun with "Bake this" gets its day drawn too (1.47.0).

It has steps and their lengths and no hours. Once it is under way it is
laid on the clock, once, from this moment: what happened keeps its real
times, the step in hand its real start, the rest is chained after it. And a
bake met half-way through must not be greeted with alerts for hours gone by.
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.models.alert import Alert
from app.models.bake import BakeStageLog
from app.models.base import utcnow
from app.models.enums import BakeStatus
from app.services import alerts as alert_service
from app.services import bakes as bake_service
from app.services import followalong
from tests.test_bake_routes import seed_recipe, start


def _logs(session, bake_id: int) -> list[BakeStageLog]:
    session.rollback()
    session.expire_all()
    return list(
        session.scalars(
            select(BakeStageLog)
            .where(BakeStageLog.bake_id == bake_id)
            .order_by(BakeStageLog.seq)
        )
    )


def _half_way(session):
    """A bake as bake 22 stood: begun hours ago, never planned, one step
    done with a note on it and the second well past its length."""
    recipe = seed_recipe(session)
    began = utcnow().replace(microsecond=0) - timedelta(hours=9)
    bake = bake_service.start_bake(
        session, recipe.latest_version,
        started_at=began, status=BakeStatus.IN_PROGRESS,
    )
    scald, sponge = bake.stage_logs[0], bake.stage_logs[1]
    bake_service.start_stage(session, bake, scald, began)
    bake_service.end_stage(session, bake, scald, began + timedelta(hours=4))
    bake_service.annotate_stage(session, scald, "Smelled of malt.")
    bake_service.start_stage(session, bake, sponge, began + timedelta(hours=4))
    session.commit()
    return bake, began


class TestThePage:
    def test_a_bake_not_begun_has_no_day_yet(self, client, session):
        bake_id = start(client, seed_recipe(session))

        page = client.get(f"/bakes/{bake_id}")

        assert "The day" not in page.text
        assert "Right now" not in page.text
        assert all(log.planned_start is None for log in _logs(session, bake_id))

    def test_the_first_tap_draws_the_day(self, client, session):
        bake_id = start(client, seed_recipe(session))
        first = _logs(session, bake_id)[0]

        client.post(f"/bakes/{bake_id}/stages/{first.id}/start")
        page = client.get(f"/bakes/{bake_id}")

        assert "The day" in page.text
        assert "Right now" in page.text
        assert f"/bakes/{bake_id}/replan" in page.text

    def test_the_steps_are_chained_from_the_one_in_hand(self, client, session):
        bake_id = start(client, seed_recipe(session))
        first = _logs(session, bake_id)[0]

        client.post(f"/bakes/{bake_id}/stages/{first.id}/start")

        logs = _logs(session, bake_id)
        assert logs[0].planned_start == logs[0].actual_start
        for before, after in zip(logs, logs[1:]):
            assert after.planned_start == before.planned_end

    def test_begun_as_it_is_made_it_is_laid_out_at_once(self, client, session):
        bake_id = start(client, seed_recipe(session), start_now="1")

        logs = _logs(session, bake_id)
        assert all(log.planned_start is not None for log in logs)
        assert "The day" in client.get(f"/bakes/{bake_id}").text

    def test_finishing_a_step_chains_the_rest_from_then(self, client, session):
        bake_id = start(client, seed_recipe(session))
        first = _logs(session, bake_id)[0]

        client.post(f"/bakes/{bake_id}/stages/{first.id}/end")

        logs = _logs(session, bake_id)
        assert logs[0].planned_start is None
        assert logs[1].planned_start is not None
        assert logs[1].planned_start >= logs[0].actual_end

    def test_every_step_done_still_draws_what_happened(self, client, session):
        recipe = seed_recipe(session)
        at = utcnow() - timedelta(hours=3)
        bake = bake_service.start_bake(
            session, recipe.latest_version,
            started_at=at, status=BakeStatus.IN_PROGRESS,
        )
        for log in bake.stage_logs:
            bake_service.start_stage(session, bake, log, at)
            at += timedelta(minutes=20)
            bake_service.end_stage(session, bake, log, at)
        session.commit()

        page = client.get(f"/bakes/{bake.id}")

        assert page.status_code == 200
        assert "The day" in page.text


class TestABakeAlreadyHalfWay:
    def test_the_page_draws_it_before_any_tick(self, client, session):
        bake, _ = _half_way(session)

        page = client.get(f"/bakes/{bake.id}")

        assert "The day" in page.text
        assert "Right now" in page.text

    def test_the_tick_lays_it_out(self, session):
        bake, began = _half_way(session)
        now = utcnow()

        alert_service.reconcile(session, now)
        session.commit()

        scald, sponge, dough, proof, oven = _logs(session, bake.id)
        assert scald.planned_start is None
        assert sponge.planned_start == began + timedelta(hours=4)
        # The sponge is an hour past its four: the rest starts from now.
        assert dough.planned_start == now
        assert proof.planned_start == now + timedelta(minutes=30)
        assert oven.planned_start == now + timedelta(minutes=150)

    def test_the_scheduler_keeps_what_the_tick_laid_out(self, session):
        """The scheduler commits a pass only when it changed something, and
        a pass that fired no alert used to roll the hours back."""
        from app.services import scheduler

        bake, _ = _half_way(session)

        result = scheduler.reconcile_now()

        assert result.laid_out == 1
        assert result.changed
        assert _logs(session, bake.id)[2].planned_start is not None

    def test_nothing_recorded_is_changed(self, session):
        bake, began = _half_way(session)

        alert_service.reconcile(session, utcnow())
        session.commit()

        scald, sponge, *rest = _logs(session, bake.id)
        assert scald.actual_start == began
        assert scald.actual_end == began + timedelta(hours=4)
        assert scald.notes == "Smelled of malt."
        assert sponge.actual_start == began + timedelta(hours=4)
        assert sponge.actual_end is None
        assert [log.planned_min for log in (scald, sponge, *rest)] == [
            240, 240, 30, 120, 60
        ]
        assert all(log.actual_start is None for log in rest)
        bake = bake_service.get_bake(session, bake.id)
        assert bake.started_at == began
        assert bake.status is BakeStatus.IN_PROGRESS

    def test_it_sends_no_alerts_for_hours_gone_by(self, session):
        bake, _ = _half_way(session)
        now = utcnow()

        first = alert_service.reconcile(session, now)
        second = alert_service.reconcile(session, now + timedelta(minutes=1))
        session.commit()

        assert not [a for a in first.fired + second.fired if a.stage_log_id]
        ids = [log.id for log in _logs(session, bake.id)]
        fired = session.scalars(
            select(Alert).where(
                Alert.stage_log_id.in_(ids), Alert.fired_at.is_not(None)
            )
        ).all()
        assert fired == []

    def test_it_is_laid_out_once(self, session):
        bake, _ = _half_way(session)
        now = utcnow()
        alert_service.reconcile(session, now)
        session.commit()
        before = [log.planned_start for log in _logs(session, bake.id)]

        alert_service.reconcile(session, now + timedelta(minutes=10))
        session.commit()

        assert [log.planned_start for log in _logs(session, bake.id)] == before

    def test_a_planned_bake_is_never_laid_out_again(self, session):
        bake, _ = _half_way(session)
        now = utcnow()
        followalong.lay_out(session, bake, now=now)

        assert followalong.lay_out(
            session, bake, now=now + timedelta(hours=1)
        ) is False

    def test_a_finished_bake_is_left_alone(self, session):
        bake, _ = _half_way(session)
        bake_service.finish_bake(session, bake, utcnow())

        assert followalong.lay_out(session, bake, now=utcnow()) is False
        assert not followalong.has_plan(bake)
