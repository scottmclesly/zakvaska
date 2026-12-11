"""Nudges (app/services/assistant/nudges.py): one line from the model on a
feed or bake alert, in the push and the panel. The plain push never waits
for it and never goes missing because of it; there is a daily cap and an
off switch; the model is given a short timeout.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.db import get_sessionmaker
from app.models.alert import Alert
from app.models.assistant_chat import AssistantMessage
from app.models.base import utcnow
from app.models.enums import AlertKind, JarOrigin, JarState
from app.services import alerts as alert_service
from app.services import jars as jar_service
from app.services import push, settings_store
from app.services.assistant import chat, nudges, providers

KEY = "sk-test-0123456789-wxyz"
LINE = "Feed it 1:2:2 with warm water now; it will peak around 22:00."


class Model:
    """A scripted provider: answers `line`, or fails, and keeps what it was sent."""

    def __init__(self, line=LINE, *, error=None):
        self.line, self.error = line, error
        self.sent = []

    def __call__(self, url, headers, body, timeout):
        self.sent.append({"url": url, "body": json.loads(body), "timeout": timeout})
        if self.error is not None:
            raise self.error
        return 200, json.dumps({
            "content": [{"type": "text", "text": self.line}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 700, "output_tokens": 30},
        }).encode()


class Phone:
    def __init__(self):
        self.posts = []

    def __call__(self, url, headers, body, timeout):
        self.posts.append(body.decode("utf-8"))


@pytest.fixture
def phone(monkeypatch):
    fake = Phone()
    monkeypatch.setattr(push, "http_post", fake)
    return fake


def set_up(session, *, nudges_on=True, cap=20):
    chat.save_config(
        session, provider="anthropic", model="", base_url="", key=KEY, enabled=True,
        nudges=nudges_on, nudge_cap=cap,
    )
    for key, value in {
        "push_enabled": "1", "push_server": "https://ntfy.example", "push_topic": "zakvaska-t",
    }.items():
        settings_store.set_setting(session, key, value)
    session.commit()


def jars_due_soon(session, count=1):
    """Jars whose feed alert is due a few minutes from now. Answers the
    alerts' ids and the moment just after the last is due."""
    now = utcnow()
    for n in range(count):
        jar = jar_service.create_jar(
            session, name=f"Rye {n}", origin=JarOrigin.HOMEMADE,
            state=JarState.ACTIVE, feed_interval_room_h=12,
        )
        jar_service.log_feeding(
            session, jar, fed_at=now - timedelta(hours=12) + timedelta(minutes=5 + n),
            starter_g=20, flour_g=40, water_g=40,
        )
    session.commit()
    alert_service.reconcile(session, now)
    session.commit()
    rows = session.scalars(
        select(Alert).where(Alert.kind == AlertKind.FEED_DUE).order_by(Alert.due_at)
    ).all()
    assert rows and all(now < a.due_at <= now + nudges.LEAD for a in rows)
    return [a.id for a in rows], now, max(a.due_at for a in rows) + timedelta(minutes=1)


def fire(session, when):
    result = alert_service.reconcile(session, when)
    session.commit()
    nudges.post_fired(session, result.fired, when)
    session.commit()
    push.deliver(session, when)
    session.commit()
    return result


def fresh_alert(alert_id):
    with get_sessionmaker()() as s:
        return s.get(Alert, alert_id)


class TestTheLine:
    def test_it_rides_in_the_push_and_lands_in_the_panel(self, session, phone, monkeypatch):
        model = Model()
        monkeypatch.setattr(providers, "http_post", model)
        set_up(session)
        (alert_id,), now, after = jars_due_soon(session)

        assert nudges.request(session, now) == 1
        assert fresh_alert(alert_id).nudge == LINE
        asked = model.sent[0]
        assert asked["body"]["tools"] == []
        facts = json.loads(asked["body"]["messages"][0]["content"][0]["text"])
        assert facts["jar"]["name"] == "Rye 0"
        assert asked["timeout"] == nudges.TIMEOUT_S

        session.expire_all()
        fire(session, after)
        assert len(phone.posts) == 1
        assert phone.posts[0].endswith("\n" + LINE)
        shown = session.scalars(select(AssistantMessage).where(AssistantMessage.role == "nudge")).all()
        assert len(shown) == 1 and shown[0].text.endswith(LINE)

    def test_each_alert_is_asked_once(self, session, phone, monkeypatch):
        model = Model()
        monkeypatch.setattr(providers, "http_post", model)
        set_up(session)
        _, now, _ = jars_due_soon(session)
        nudges.request(session, now)
        nudges.request(session, now + timedelta(minutes=1))
        assert len(model.sent) == 1

    def test_a_line_that_comes_after_the_alert_fired_goes_to_the_panel(self, session, phone, monkeypatch):
        model = Model()
        monkeypatch.setattr(providers, "http_post", model)
        set_up(session)
        (alert_id,), _now, after = jars_due_soon(session)
        fire(session, after)  # nothing asked yet: it goes plain
        assert LINE not in phone.posts[0]
        nudges.write_line(session, alert_id, now=lambda: after)
        shown = session.scalars(select(AssistantMessage).where(AssistantMessage.role == "nudge")).all()
        assert len(shown) == 1

    def test_a_long_answer_is_one_short_line(self):
        line = nudges.clean_line('"' + "word " * 80 + '"\n\nsecond paragraph')
        assert "\n" not in line and len(line) <= nudges.MAX_LINE and line.endswith("…")


class TestThePlainPushStands:
    @pytest.mark.parametrize("error", [
        providers.ProviderError("No answer within 20 seconds.", "network"),
        providers.ProviderError("Anthropic refused the key (401).", "key"),
        RuntimeError("anything at all"),
    ])
    def test_a_failed_or_slow_model_leaves_the_push_as_it_was(self, session, phone, monkeypatch, error):
        monkeypatch.setattr(providers, "http_post", Model(error=error))
        set_up(session)
        (alert_id,), now, after = jars_due_soon(session)
        nudges.request(session, now)
        assert fresh_alert(alert_id).nudge is None
        session.expire_all()
        fire(session, after)
        assert phone.posts == ["Rye 0 is due a feed (" + phone.posts[0].split("(")[1]]
        assert fresh_alert(alert_id).pushed_at is not None

    def test_the_tick_does_not_wait_on_the_model(self, session, phone, monkeypatch):
        """request() only starts the work: with the thread not yet run,
        nothing has been asked and the push still goes."""
        model = Model()
        monkeypatch.setattr(providers, "http_post", model)
        started = []
        monkeypatch.setattr(nudges, "spawn", started.append)
        set_up(session)
        (alert_id,), now, after = jars_due_soon(session)
        assert nudges.request(session, now) == 1
        assert started == [alert_id] and model.sent == []
        session.expire_all()
        fire(session, after)
        assert len(phone.posts) == 1

    def test_the_timeout_reaches_the_request(self, monkeypatch):
        seen = []

        def http_post(url, headers, body, timeout):
            seen.append(timeout)
            raise providers.ProviderError("no answer", "network")

        monkeypatch.setattr(providers, "http_post", http_post)
        provider = providers.make("anthropic", api_key=KEY, model="claude-sonnet-5-5")
        provider.timeout = nudges.TIMEOUT_S
        with pytest.raises(providers.ProviderError):
            provider.ask(system="s", wire=provider.user("x"), tools=[])
        assert seen == [nudges.TIMEOUT_S]
        assert nudges.TIMEOUT_S < providers.TIMEOUT_S


class TestCapAndSwitch:
    def test_the_daily_cap(self, session, phone, monkeypatch):
        model = Model()
        monkeypatch.setattr(providers, "http_post", model)
        set_up(session, cap=2)
        ids, now, after = jars_due_soon(session, count=3)
        assert nudges.request(session, now) == 2
        assert nudges.used_today(session, now) == 2
        assert nudges.request(session, now) == 0
        assert len(model.sent) == 2
        session.expire_all()
        fire(session, after)
        with_line = [p for p in phone.posts if LINE in p]
        assert len(phone.posts) == 3 and len(with_line) == 2

    def test_the_count_starts_again_the_next_day(self, session, monkeypatch):
        set_up(session, cap=1)
        now = utcnow()
        nudges._count(session, now)
        assert nudges.used_today(session, now) == 1
        assert nudges.used_today(session, now + timedelta(days=1)) == 0

    def test_off_asks_nothing(self, session, phone, monkeypatch):
        model = Model()
        monkeypatch.setattr(providers, "http_post", model)
        set_up(session, nudges_on=False)
        _, now, _ = jars_due_soon(session)
        assert nudges.request(session, now) == 0
        assert model.sent == []

    def test_a_panel_switched_off_asks_nothing(self, session, phone, monkeypatch):
        model = Model()
        monkeypatch.setattr(providers, "http_post", model)
        set_up(session)
        chat.save_config(session, provider="anthropic", model="", base_url="", key="", enabled=False)
        session.commit()
        _, now, _ = jars_due_soon(session)
        assert nudges.request(session, now) == 0

    def test_a_supply_running_low_gets_no_line(self, session):
        alert = Alert(kind=AlertKind.REORDER, due_at=utcnow())
        session.add(alert)
        session.commit()
        assert alert not in nudges.wanted(session, utcnow())


class TestTheSettingsCard:
    def test_switch_cap_and_spend(self, client, session):
        client.post("/settings/assistant/panel", data={
            "provider": "anthropic", "key": KEY, "enabled": "1", "nudges_on": "1", "nudge_cap": "7",
        })
        session.expire_all()
        assert nudges.enabled(session) and nudges.cap(session) == 7
        chat.record_usage(
            session, "claude-sonnet-5-5",
            providers.Turn(input_tokens=1_000_000, output_tokens=100_000), utcnow(),
        )
        session.commit()
        page = client.get("/settings/assistant").text
        assert "about $3.00 so far" in page
        assert 'value="7"' in page

    def test_no_price_no_dollars(self, client, session):
        chat.record_usage(session, "my-local-model", providers.Turn(input_tokens=500), utcnow())
        session.commit()
        page = client.get("/settings/assistant").text
        assert "No price known for my-local-model" in page
        assert "so far" not in page

    def test_a_bad_cap_is_refused(self, client):
        response = client.post("/settings/assistant/panel", data={
            "provider": "anthropic", "key": KEY, "nudge_cap": "5000",
        })
        assert response.status_code == 400
        assert "between 1 and 200" in response.text
