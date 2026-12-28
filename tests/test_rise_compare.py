"""Projected against real on the Jars page (services/rise_compare.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.models import Feeding

from app.services import box, plan, rise_compare
from app.services.box import RisePoint
from app.services.rise_compare import Feed, Peak
from tests.test_box import T0, TestTheRiseCurve, _fresh_box, clock, jar  # noqa: F401 - fixtures

NY = ZoneInfo("America/New_York")


def points(*values, every=30, start=T0):
    return [RisePoint(start + timedelta(minutes=every * i), v, 1.0) for i, v in enumerate(values)]


def feed(peak_at=None, pct=80.0, *, projected=T0 + timedelta(hours=8), ends=None, pts=(), settling=False):
    return Feed(
        fed_at=T0, ends_at=ends, projected_at=projected, peak_h=8.0, points=tuple(pts),
        peak=Peak(peak_at, pct) if peak_at else None, settling=settling,
    )


class TestWhereTheCameraSawItPeak:
    def test_a_rise_that_came_down_has_a_peak(self):
        peak = rise_compare.real_peak(points(0, 10, 30, 55, 70, 72, 71, 60, 50, 40))
        assert peak.rise_pct == pytest.approx(71, abs=2) and T0 + timedelta(hours=2) <= peak.at <= T0 + timedelta(hours=3)

    def test_still_climbing_has_none(self):
        assert rise_compare.real_peak(points(0, 10, 30, 55, 70, 80)) is None

    def test_a_dome_that_only_sags_has_not_turned(self):
        """Old Rye, 26 Dec 2026: 58% and still 50% two days on."""
        assert rise_compare.real_peak(points(0, 20, 40, *[58] * 4, 55, 52, 51, *[50] * 6)) is None
        assert rise_compare.real_peak(points(0, 20, 40, *[58] * 4, 55, 52, 49, *[45] * 6)) is not None

    def test_one_misread_photograph_is_not_the_peak(self):
        peak = rise_compare.real_peak(points(0, 10, 30, 50, 140, 52, 50, 40, 30, 30))
        assert peak.rise_pct < 60

    def test_seen_only_on_its_way_down_is_no_peak(self):
        assert rise_compare.real_peak(points(60, 55, 40, 30, 20, 20)) is None

    def test_first_seen_after_it_was_due_is_no_peak(self):
        late = points(0, 10, 30, 37, 30, 20, 18, 18, start=T0 + timedelta(hours=25))
        assert rise_compare.real_peak(late) is not None
        assert rise_compare.real_peak(late, due=T0 + timedelta(hours=8)) is None


class TestTheUsualPeak:
    def test_it_is_the_middle_one_of_three_or_more(self):
        seen = [feed(T0, pct) for pct in (109.0, 74.0, 63.0, 50.0)]
        assert rise_compare.usual_peak(seen) == pytest.approx(68.5)

    def test_fewer_than_three_and_the_height_is_not_predicted(self):
        assert rise_compare.usual_peak([feed(T0, 89.0), feed(T0, 20.0), feed()]) is None


class TestTheDifferenceInWords:
    now = T0 + timedelta(hours=14)   # T0 is 07:00 in New York

    def said(self, one, now=None):
        return rise_compare.words(one, now or self.now, NY)

    def test_peaked_later(self):
        assert self.said(feed(T0 + timedelta(hours=8, minutes=50))) == "projected 15:00, peaked 15:50, 50 min later"

    def test_peaked_hours_later_and_earlier_and_on_time(self):
        assert self.said(feed(T0 + timedelta(hours=13, minutes=25))).endswith("peaked 20:25, 5 h 25 min later")
        assert self.said(feed(T0 + timedelta(hours=7))).endswith("peaked 14:00, 1 h earlier")
        assert self.said(feed(T0 + timedelta(hours=8, minutes=6))).endswith("on time")

    def test_another_day_says_which(self):
        assert self.said(feed(T0 + timedelta(hours=9)), now=T0 + timedelta(days=2)) == \
            "projected Tue 15:00, peaked Tue 16:00, 1 h later"

    def test_still_rising_says_how_far(self):
        now = T0 + timedelta(hours=3)
        rising = feed(pts=points(0, 20, 50, 90, 118, every=40))
        assert self.said(rising, now=now) == "projected 15:00, still rising, 118% now"

    def test_just_fed_is_settling_and_never_a_percentage(self):
        assert self.said(feed(settling=True)) == "projected 15:00, settling"

    def test_fed_again_before_it_was_due(self):
        assert self.said(feed(ends=T0 + timedelta(hours=5))) == "projected 15:00, fed again before that"

    def test_a_finished_rise_with_no_peak_claims_none(self):
        done = feed(ends=T0 + timedelta(hours=40), pts=points(0, 20, 40, 58, 58, 55))
        assert self.said(done) == "projected 15:00, no clear peak seen"


class TestTheLine:
    def test_one_misread_is_not_a_spike_but_the_newest_reading_stands(self):
        assert rise_compare._calm([10, 12, 90, 14, 16], ended=False) == [10, 12, 14, 16, 16]
        assert rise_compare._calm([10, 12, 14, 16, 30], ended=False)[-1] == 30

    def test_the_jar_lifted_out_for_its_next_feed_is_not_a_spike(self):
        """Wheat DIY, 28 Dec 2026: its last photograph before the feed read 90%."""
        assert rise_compare._calm([14, 14, 14, 90], ended=True) == [14, 14, 14, 14]


class TestOnTheOneGraph:
    """The camera's rise is on the feeding ribbon itself: one card, one time
    axis, the prediction and what happened read against each other."""

    def a_rise(self, client, session, clock, jar):  # noqa: F811
        TestTheRiseCurve().a_day(client, session, clock, jar, [0.3, 0.36, 0.45, 0.6, 0.6, 0.6, 0.5, 0.4, 0.33, 0.33, 0.33])

    def drawn(self, session, clock, jar):  # noqa: F811
        return rise_compare.ribbon(session, [jar], now=clock.now, tz=UTC)[0]

    def test_the_ribbon_carries_the_cameras_line_its_peak_and_the_words(self, client, session, clock, jar):  # noqa: F811
        self.a_rise(client, session, clock, jar)
        drawn = self.drawn(session, clock, jar)
        [row] = drawn.rows
        assert row.seen and len(row.seen_peaks) == 1 and drawn.has_seen
        assert "peaked" in row.said and row.seen_peaks[0].mark.title.startswith(f"{jar.name}: projected ")
        assert drawn.back_h == pytest.approx(rise_compare.BACK_H)
        page = client.get("/").text
        assert page.count("ribbon-card") == 1 and "Projected and real" not in page   # one card
        assert "Rise projection" in page
        assert 'class="ribbon-seen-line"' in page and 'class="ribbon-seen-peak"' in page
        assert 'class="ribbon-said"' in page and "seen by the box" in page and "changes no prediction" in page
        assert "last 24 hours, next " in page
        assert 'class="ribbon-seen-line"' in client.get(f"/jars/{jar.id}").text

    def test_a_jar_just_fed_shows_the_whole_rise_before(self, client, session, clock, jar):  # noqa: F811
        from app.services import jars as jar_service

        self.a_rise(client, session, clock, jar)     # fed about ten hours ago
        clock.tick(hours=30)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        clock.tick(minutes=20)
        drawn = self.drawn(session, clock, jar)
        first = session.scalars(select(Feeding.fed_at).order_by(Feeding.fed_at)).first()
        assert drawn.start < first and 40 < drawn.back_h < rise_compare.BACK_MOST_H
        assert len(drawn.rows[0].seen_peaks) == 1     # that rise's peak is in view
        clock.tick(hours=40)                          # too long ago: back to a day
        assert self.drawn(session, clock, jar).back_h == pytest.approx(rise_compare.BACK_H)

    def test_the_peak_sits_on_the_predictions_own_scale(self, client, session, clock, jar):  # noqa: F811
        """Under three peaks seen, 100% is the top of the curve."""
        self.a_rise(client, session, clock, jar)
        [row] = self.drawn(session, clock, jar).rows
        peak = row.seen_peaks[0]
        assert (row.bottom - peak.y) / (row.bottom - row.top) == pytest.approx(peak.mark.rise_pct / 100, abs=0.01)

    def test_what_is_ahead_is_as_far_as_it_was(self, client, session, clock, jar):  # noqa: F811
        plain = plan.build_ribbon(session, [jar], now=clock.now, tz=UTC)[0]
        self.a_rise(client, session, clock, jar)
        assert self.drawn(session, clock, jar).ahead_h == pytest.approx(plain.ahead_h)

    def test_the_words_beside_the_name_are_the_longest_that_fit(self, client, session, clock, jar):  # noqa: F811
        self.a_rise(client, session, clock, jar)
        sizes = self.drawn(session, clock, jar).sizes
        said = [one.rows[0].said for one in sizes]
        assert all(said) and len(said[-1]) >= len(said[0])
        for one in sizes[1:]:
            from app.services import ribbon as ribbon_service
            row = one.rows[0]
            assert len(row.said) * ribbon_service.SAID_CHAR_W <= one.plot.w - len(jar.name) * ribbon_service.NAME_CHAR_W - 10
        long = [feed(T0 + timedelta(hours=13)), feed()]
        options = rise_compare.said(long, None, T0, NY)
        assert options[0].count(" · ") == 2 and options[-1] == "not seen by the box"
        assert rise_compare.said([feed(T0 + timedelta(hours=13))], 60.0, T0, NY)[-1] == "peaked 5 h later"

    def test_a_gap_in_the_photographs_is_left_as_a_gap(self, client, session, clock, jar):  # noqa: F811
        self.a_rise(client, session, clock, jar)
        [row] = self.drawn(session, clock, jar).rows
        # Three settling photographs five minutes apart, then one an hour:
        # only the three are joined up.
        assert len(row.seen) == 1 and row.seen[0].count(" ") == 2

    def test_the_real_line_starts_once_the_jar_has_settled(self, client, session, clock, jar):  # noqa: F811
        from app.services import jars as jar_service
        from tests.test_box import Drawn, mark, post_frame

        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=1)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        clock.tick(minutes=1)
        post_frame(client, [Drawn(0.1)], seed=1)
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.32)], seed=2)
        [row] = self.drawn(session, clock, jar).rows
        assert row.seen == () and "settling" in row.said and "%" not in row.said

    def test_no_box_and_the_ribbon_is_as_it_was(self, client, session, clock, jar):  # noqa: F811
        from app.services import jars as jar_service

        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        drawn = self.drawn(session, clock, jar)
        plain = plan.build_ribbon(session, [jar], now=clock.now, tz=UTC)[0]
        assert drawn == plain and not drawn.has_seen
        page = client.get("/").text
        assert "seen by the box" not in page and "next 48 hours" in page

    def test_it_changes_no_prediction(self, client, session, clock, jar):  # noqa: F811
        """Comparison only: the plan and every predicted curve are the same
        with the camera's rise on the ribbon and without it."""
        self.a_rise(client, session, clock, jar)
        with_seen, plans = rise_compare.ribbon(session, [jar], now=clock.now, tz=UTC)
        plain, plain_plans = plan.build_ribbon(session, [jar], now=clock.now, tz=UTC, look_back_h=rise_compare.BACK_H)
        assert plans[jar.id] == plain_plans[jar.id]
        [row], [bare] = with_seen.rows, plain.rows
        assert row.curves == bare.curves and row.projections == bare.projections and row.planned == bare.planned
        assert row.seen and not bare.seen

    def test_how_far_off_is_counted_over_the_feeds_seen_to_peak(self, client, session, clock, jar):  # noqa: F811
        self.a_rise(client, session, clock, jar)
        [found] = rise_compare.accuracy(session, [jar], clock.now)
        assert len(found.feeds) == 1 and found.median_late == found.feeds[0].late and found.usual is None
