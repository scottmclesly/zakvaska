"""Projected against real on the Jars page (services/rise_compare.py)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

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


class TestOnTheJarsPage:
    def a_rise(self, client, session, clock, jar):  # noqa: F811
        TestTheRiseCurve().a_day(client, session, clock, jar, [0.3, 0.36, 0.45, 0.6, 0.6, 0.6, 0.5, 0.4, 0.33, 0.33, 0.33])

    def test_a_jar_the_box_reads_gets_a_row_with_both_lines(self, client, session, clock, jar):  # noqa: F811
        self.a_rise(client, session, clock, jar)
        drawn = rise_compare.compare(session, [jar], now=clock.now, tz=UTC)
        [row] = drawn.rows
        [one] = row.feeds
        assert one.projected and one.runs and one.peak is not None
        assert one.feed.peak.rise_pct == pytest.approx(100, abs=15)
        assert row.usual is None and row.words.startswith("projected ") and "peaked" in row.words
        assert [label for _, label in row.scale] == ["0%", "50%", "100%", "150%"]
        assert len(drawn.sizes) == len(rise_compare.SIZES)
        page = client.get("/").text
        assert "Projected and real" in page and 'class="rc-projected"' in page and 'class="rc-real"' in page
        assert 'class="rc-real-peak"' in page and 'id="home-compare"' in page
        assert "height not predicted yet" in page and "changes no prediction" in page

    def test_the_words_never_run_past_the_row(self, client, session, clock, jar):  # noqa: F811
        self.a_rise(client, session, clock, jar)
        for drawn in rise_compare.compare(session, [jar], now=clock.now, tz=UTC).sizes:
            for row in drawn.rows:
                assert len(row.words) * rise_compare.WORD_W <= drawn.plot.w or " · " not in row.words
        long = [feed(T0 + timedelta(hours=13)), feed()]
        assert rise_compare._row_words(long, None, T0, NY, room=1000).count(" · ") == 2
        assert rise_compare._row_words(long, None, T0, NY, room=400).count(" · ") == 1
        assert rise_compare._row_words(long, None, T0, NY, room=100).count(" · ") == 0

    def test_a_gap_in_the_photographs_is_left_as_a_gap(self, client, session, clock, jar):  # noqa: F811
        self.a_rise(client, session, clock, jar)
        [row] = rise_compare.compare(session, [jar], now=clock.now, tz=UTC).rows
        # Three settling photographs five minutes apart, then one an hour.
        assert len(row.feeds[0].runs) == 1 and row.feeds[0].runs[0].count(" ") == 2

    def test_the_real_line_starts_once_the_jar_has_settled(self, client, session, clock, jar):  # noqa: F811
        from tests.test_box import Drawn, mark, post_frame
        from app.services import jars as jar_service

        _, made = post_frame(client, [Drawn(0.3)])
        mark(client, jar, made.rois[0])
        clock.tick(minutes=1)
        jar_service.log_feeding(session, jar, fed_at=clock.now, starter_g=30.0, flour_g=100.0, water_g=100.0)
        session.commit()
        clock.tick(minutes=1)
        post_frame(client, [Drawn(0.1)], seed=1)
        clock.tick(minutes=5)
        post_frame(client, [Drawn(0.32)], seed=2)
        [row] = rise_compare.compare(session, [jar], now=clock.now, tz=UTC).rows
        assert row.feeds[-1].runs == () and row.words.startswith("projected ") and ", settling" in row.words
        assert "settling" in client.get("/").text

    def test_no_box_no_graph(self, client, session, clock, jar):  # noqa: F811
        assert rise_compare.compare(session, [jar], now=clock.now, tz=UTC) is None
        assert "Projected and real" not in client.get("/").text

    def test_it_changes_no_prediction(self, client, session, clock, jar):  # noqa: F811
        """Comparison only: the plan is the same with the camera's peaks and without."""
        from app.models import RiseReading

        self.a_rise(client, session, clock, jar)
        until = clock.now + timedelta(hours=48)
        before = plan.jar_plan(session, jar, now=clock.now, until=until)
        cycles = [(c.fed_at, c.peak_h) for c in plan.recent_cycles(session, jar, since=T0, until=clock.now)]
        rise_compare.compare(session, [jar], now=clock.now, tz=UTC)
        rise_compare.accuracy(session, [jar], clock.now)
        session.query(RiseReading).delete()
        session.commit()
        after = plan.jar_plan(session, jar, now=clock.now, until=until)
        assert [f.at for f in after.planned] == [f.at for f in before.planned] and after.factor == before.factor
        assert [(c.fed_at, c.peak_h) for c in plan.recent_cycles(session, jar, since=T0, until=clock.now)] == cycles

    def test_how_far_off_is_counted_over_the_feeds_seen_to_peak(self, client, session, clock, jar):  # noqa: F811
        self.a_rise(client, session, clock, jar)
        [found] = rise_compare.accuracy(session, [jar], clock.now)
        assert len(found.feeds) == 1 and found.median_late == found.feeds[0].late and found.usual is None
