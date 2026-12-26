"""Kitchen timers, and the clock they are marked on."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.models.alert import Alert
from app.models.base import utcnow
from app.models.enums import AlertKind
from app.models.timer import Timer
from app.services import alerts, kitchen_clock, push, scheduler, timers
from app.services.assistant import nudges

NY = ZoneInfo("America/New_York")


def clock_card(client) -> str:
    return client.get("/").text.split('kitchen-clock"')[1].split("</section>")[0]


class TestATimer:
    def test_it_rings_once_through_the_alerts(self, session, frozen_now):
        timers.start(session, minutes=10, label="  Boil  the malt ", now=frozen_now)
        session.commit()

        assert not alerts.reconcile(session, frozen_now + timedelta(minutes=9)).fired
        end = frozen_now + timedelta(minutes=10)
        (rung,) = alerts.reconcile(session, end).fired
        assert rung.kind is AlertKind.TIMER_DUE and rung.subject == "Boil the malt"
        assert rung.url == "/" and rung.due_at == end
        assert not alerts.reconcile(session, end + timedelta(minutes=1)).fired
        assert alerts.showing(session, end) == [rung]

    def test_several_run_at_once(self, session, frozen_now):
        for minutes in (30, 5, 10):
            timers.start(session, minutes=minutes, now=frozen_now)
        assert [one.minutes for one in timers.running(session)] == [5, 10, 30]
        assert len(alerts.reconcile(session, frozen_now + timedelta(minutes=12)).fired) == 2

    def test_stopped_early_it_never_rings(self, session, frozen_now):
        one = timers.start(session, minutes=5, now=frozen_now)
        timers.stop(session, one, frozen_now)
        assert not alerts.reconcile(session, frozen_now + timedelta(minutes=6)).fired
        assert session.get(Timer, one.id) is not None  # kept, not deleted

    def test_answering_the_alert_takes_it_off_the_clock(self, session, frozen_now):
        timers.start(session, minutes=5, now=frozen_now)
        end = frozen_now + timedelta(minutes=5)
        (rung,) = alerts.reconcile(session, end).fired
        alerts.acknowledge(session, rung, end)
        assert timers.running(session) == []

    def test_done_on_the_clock_clears_the_banner(self, session, frozen_now):
        one = timers.start(session, minutes=5, now=frozen_now)
        end = frozen_now + timedelta(minutes=5)
        alerts.reconcile(session, end)
        timers.stop(session, one, end)
        assert alerts.showing(session, end) == []

    def test_more_time_counts_down_again_and_rings_again(self, session, frozen_now):
        one = timers.start(session, minutes=5, now=frozen_now)
        end = frozen_now + timedelta(minutes=5)
        (rung,) = alerts.reconcile(session, end).fired
        rung.pushed_at = end
        alerts.snooze(session, rung, end, 5)
        again = end + timedelta(minutes=5)
        assert one.ends_at == again and alerts.showing(session, end) == []
        alerts.reconcile(session, again)
        assert alerts.showing(session, again) == [rung] and push.wants_push(rung, again)
        assert len(session.scalars(select(Alert)).all()) == 1

    def test_the_phone_is_told_and_no_model_is_asked(self, session, frozen_now):
        timers.start(session, minutes=5, label="Scald", now=frozen_now)
        end = frozen_now + timedelta(minutes=5)
        (rung,) = alerts.reconcile(session, end).fired
        said = push.message_for(rung, temp_unit="F", tz=NY, base_url="http://box:8420")
        assert said.title == "Time's up: Scald" and said.priority == "high"
        assert said.click == "http://box:8420/"
        assert nudges.wanted(session, end) == []

    @pytest.mark.parametrize("minutes", [0, -1, timers.MAX_MIN + 1])
    def test_a_length_that_is_not_one_is_refused(self, session, frozen_now, minutes):
        with pytest.raises(ValueError):
            timers.start(session, minutes=minutes, now=frozen_now)


class TestTheTickIsOnTime:
    @pytest.fixture
    def job(self, monkeypatch):
        moved = []
        job = SimpleNamespace(
            next_run_time=utcnow() + timedelta(seconds=50),
            modify=lambda next_run_time: moved.append(next_run_time),
        )
        monkeypatch.setattr(scheduler, "_scheduler", SimpleNamespace(get_job=lambda _id: job))
        yield moved
        monkeypatch.setattr(scheduler, "_scheduler", None)

    def test_the_next_tick_is_brought_forward_to_the_end(self, session, job):
        now = utcnow()
        one = Timer(label="Tea", minutes=1, ends_at=now + timedelta(seconds=20))
        session.add(one)
        session.commit()
        ends = one.ends_at
        scheduler.wake_for_timers(session, now)
        assert job == [ends]

    def test_a_timer_further_off_leaves_it_alone(self, session, job):
        timers.start(session, minutes=5, now=utcnow())
        session.commit()
        scheduler.wake_for_timers(session, utcnow())
        assert job == []


class TestOnThePage:
    def test_set_one_and_stop_it(self, client, session):
        answer = client.post("/timers", data={"label": "Soak", "preset": "15"}, follow_redirects=False)
        assert answer.status_code == 303 and answer.headers["location"] == "/"
        card = clock_card(client)
        assert "Soak" in card and "data-countdown" in card and "clock-mark is-timer" in card

        one = timers.running(session)[0]
        client.post(f"/timers/{one.id}/stop")
        assert "Soak" not in clock_card(client)

    def test_hours_and_minutes_of_its_own(self, client, session):
        client.post("/timers", data={"hours": "1", "minutes": "20"})
        assert timers.running(session)[0].minutes == 80

    @pytest.mark.parametrize("data", [{}, {"minutes": "soon"}, {"hours": "999"}, {"minutes": "-5"}])
    def test_nonsense_is_a_400(self, client, session, data):
        assert client.post("/timers", data=data).status_code == 400
        assert timers.running(session) == []

    def test_stopping_one_that_is_not_there(self, client):
        assert client.post("/timers/99/stop").status_code == 404

    def test_the_banner_says_a_timer_is_done(self, client, session):
        session.add(Timer(label="Tea", minutes=1, ends_at=utcnow() - timedelta(seconds=5)))
        session.commit()
        alerts.reconcile(session, utcnow())
        session.commit()
        banner = client.get("/partials/alerts").text
        assert "timer done" in " ".join(banner.split()) and "Tea" in banner
        assert "feeding" not in banner and "/jars/None" not in banner
        assert "5 min more" in banner
        assert client.get("/api/alerts").json()["alerts"][0]["kind"] == "timer_due"
        assert "time's up" in clock_card(client).replace("&#39;", "'")


class TestTheDial:
    def jar(self, name, due, id=1):
        return SimpleNamespace(
            jar=SimpleNamespace(id=id, name=name, cap_color="#aa0000"),
            status=SimpleNamespace(next_due_at=due),
        )

    def test_a_mark_sits_where_the_hour_hand_will_point(self, session, frozen_now):
        # Noon UTC is eight in the morning in New York.
        read = kitchen_clock.read(
            session, now=frozen_now, tz=NY, cards=[self.jar("Rye", frozen_now + timedelta(hours=2, minutes=30))]
        )
        assert (read.hour_deg, read.minute_deg) == (240, 0)
        assert [mark.deg for mark in read.marks] == [315]  # half past ten
        assert read.lines == () and read.next_feed.what == "Rye"

    def test_beyond_twelve_hours_is_not_on_it(self, session, frozen_now):
        read = kitchen_clock.read(
            session, now=frozen_now, tz=NY, cards=[self.jar("Rye", frozen_now + timedelta(hours=12))]
        )
        assert read.marks == () and read.next_feed is not None

    def test_things_due_together_step_inward(self, session, frozen_now):
        due = frozen_now + timedelta(hours=1)
        read = kitchen_clock.read(
            session, now=frozen_now, tz=NY, cards=[self.jar(name, due) for name in "ABC"]
        )
        assert [mark.ring for mark in read.marks] == [0, 1, 2]

    def test_a_late_jar_is_marked_at_its_next_planned_feed(self, session, frozen_now):
        missed = frozen_now - timedelta(days=2)
        planned = SimpleNamespace(planned=[  # as plan.jar_plan has it: the missed one first
            SimpleNamespace(at=missed), SimpleNamespace(at=frozen_now + timedelta(hours=3)),
            SimpleNamespace(at=frozen_now + timedelta(hours=11)),
        ])
        read = kitchen_clock.read(
            session, now=frozen_now, tz=NY, plans={1: planned},
            cards=[self.jar("Rye", missed)],
        )
        assert read.late_feeds == ("Rye",)
        assert [mark.due.at for mark in read.marks] == [frozen_now + timedelta(hours=3)]

    def test_two_bakes_at_once_each_have_a_mark_and_a_line(self, session, frozen_now):
        def bake(id, name, step, start):
            step = SimpleNamespace(name=step, planned_start=start)
            view = SimpleNamespace(
                is_done=False, running=None, due_now=None, next_up=step, is_behind=id == 2, behind_min=75
            )
            return {"bake": SimpleNamespace(id=id, recipe=SimpleNamespace(name=name)), "view": view}

        read = kitchen_clock.read(session, now=frozen_now, tz=NY, underway=[
            bake(1, "Borodinsky", "Scald", frozen_now + timedelta(hours=5)),
            bake(2, "Kvass", "Strain", frozen_now + timedelta(hours=1)),
        ])
        assert [(due.context, due.verb, due.what) for due in read.lines] == [
            ("Kvass", "Next", "Strain"), ("Borodinsky", "Next", "Scald")
        ]
        assert read.lines[0].note == "about 1h 15m behind the plan"
        assert [mark.due.kind for mark in read.marks] == ["bake", "bake"]
        assert read.active.url == "/bakes/2"  # a press on the clock: the one due next

    def test_a_feed_or_a_timer_is_not_a_task_to_go_to(self, session, frozen_now):
        timers.start(session, minutes=5, now=frozen_now)
        session.commit()
        read = kitchen_clock.read(
            session, now=frozen_now, tz=NY, cards=[self.jar("Rye", frozen_now + timedelta(hours=2))]
        )
        assert read.lines and read.active is None
