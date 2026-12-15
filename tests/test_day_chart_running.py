""""The day" keeps a step under way on the picture (Scott, 2026-12-15).

Bake 16 went into the fridge at 23:19 to be baked at 12:18 next day, and
the chart drew the retard as a tick at 23:19 with nothing after it until
the score: a step that had vanished. A step under way is solid to now and
outlined from now to when it is meant to end; past that end it is solid to
now and marked overdue. A two-minute score is still a mark, and the
preheat is named, so its box is not taken for a step.
"""

from __future__ import annotations

from datetime import timedelta

from app.services import followalong, retard
from app.services import ribbon as ribbon_service
from app.templates_env import templates

from tests.test_retard import NIGHT, TZ, _bake, _log


def _retarded(session):
    bake = _bake(session, NIGHT, shape="done")
    bake_at = NIGHT + timedelta(hours=13)
    retard.bake_next_day(session, bake, bake_at=bake_at, now=NIGHT, tz=TZ)
    session.flush()
    session.refresh(bake)
    return bake, bake_at


def _timeline(bake, now):
    steps = followalong.drawn_steps(bake, now=now)
    first, last = ribbon_service.timeline_window(
        min(one.start for one in steps), max(one.reach for one in steps), now
    )
    span = followalong.preheat_span(bake)
    log = followalong.preheat_log(bake)
    return steps, ribbon_service.timeline(
        steps, start=first, end=last, now=now, tz=TZ,
        preheat=ribbon_service.PreheatMark(
            start=span[0], end=span[1], lead_min=log.preheat_lead_min
        ) if span and log else None,
    )


def _svg(timeline) -> str:
    return templates.env.get_template("partials/bake_timeline.html").render(
        timeline=timeline
    )


class TestAStepUnderWayKeepsItsSpan:
    def test_a_retard_runs_to_its_held_end(self, session):
        bake, bake_at = _retarded(session)
        now = NIGHT + timedelta(minutes=30)

        drawn = {one.key: one for one in followalong.drawn_steps(bake, now=now)}

        cold = drawn["retard"]
        assert cold.state == followalong.RUNNING
        assert cold.end == now
        assert cold.until == bake_at
        assert cold.to_come == bake_at
        assert cold.reach == bake_at
        assert not cold.is_overdue

    def test_the_bar_is_solid_to_now_and_outlined_to_the_end(self, session):
        bake, bake_at = _retarded(session)
        now = NIGHT + timedelta(minutes=30)

        _, timeline = _timeline(bake, now)

        bar = next(one for one in timeline.bars if one.key == "retard")
        assert bar.x2 == timeline.now_x
        assert bar.x_until is not None and bar.x_until > bar.x2 + 100
        assert bar.rest_width > 100
        svg = _svg(timeline)
        assert 'class="step-rest"' in svg
        assert "until" in svg and "under way since" in svg
        # Long enough now to carry its own name.
        assert "is-over-rest" in svg

    def test_a_step_with_a_length_runs_its_length_from_when_it_began(
        self, session
    ):
        bake = _bake(session, NIGHT, shape="running")
        shape = _log(bake, "shape")

        drawn = {one.key: one for one in followalong.drawn_steps(bake, now=NIGHT)}

        assert drawn["shape"].until == shape.actual_start + timedelta(minutes=15)

    def test_past_its_end_it_is_overdue_and_has_no_outline(self, session):
        bake, bake_at = _retarded(session)
        now = bake_at + timedelta(minutes=40)

        steps, timeline = _timeline(bake, now)

        cold = next(one for one in steps if one.key == "retard")
        assert cold.is_overdue
        assert cold.to_come is None
        assert cold.end == now
        bar = next(one for one in timeline.bars if one.key == "retard")
        assert bar.overdue and bar.rest_width == 0
        svg = _svg(timeline)
        assert "is-overdue" in svg
        assert "overdue: meant to end" in svg
        assert 'class="step-rest"' not in svg

    def test_steps_not_begun_and_done_have_no_outline(self, session):
        bake, _ = _retarded(session)

        drawn = followalong.drawn_steps(bake, now=NIGHT + timedelta(minutes=30))

        assert all(
            one.until is None for one in drawn if one.state != followalong.RUNNING
        )


class TestShortStepsAndThePreheat:
    def test_a_two_minute_step_is_still_a_mark(self, session):
        bake, _ = _retarded(session)
        bake.stage_logs[-2].planned_min = 2  # the bake, now a two-minute step
        _, timeline = _timeline(bake, NIGHT + timedelta(minutes=30))

        short = timeline.bars[-2]
        assert short.width == ribbon_service.MOMENT_W

    def test_a_narrow_preheat_is_still_named(self, session):
        bake, _ = _retarded(session)

        _, timeline = _timeline(bake, NIGHT + timedelta(minutes=30))

        assert timeline.preheat is not None and timeline.preheat.width < 70
        svg = _svg(timeline)
        assert ">preheat</text>" in svg
