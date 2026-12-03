"""Phone notifications through ntfy.

Nothing here touches the network: `push.http_post` is the one function that
would, and every test swaps it for a fake that keeps what it was given.
"""

from __future__ import annotations

import base64
import logging
from datetime import timedelta

import pytest

from app.db import get_sessionmaker
from app.models.alert import Alert
from app.models.base import utcnow
from app.models.enums import AlertKind, JarOrigin, JarState
from app.services import alerts as alert_service
from app.services import backup, push, qr, scheduler, settings_store
from app.services import jars as jar_service

TOPIC = "zakvaska-test-topic"
TOKEN = "tk_s3cr3t_token_value"


class FakeTransport:
    """Stands in for the network. Keeps every request; fails on demand."""

    def __init__(self) -> None:
        self.posts: list[dict] = []
        self.error: Exception | None = None

    def __call__(self, url, headers, body, timeout) -> None:
        self.posts.append(
            {"url": url, "headers": dict(headers), "body": body, "timeout": timeout}
        )
        if self.error is not None:
            raise self.error


@pytest.fixture
def transport(monkeypatch) -> FakeTransport:
    fake = FakeTransport()
    monkeypatch.setattr(push, "http_post", fake)
    return fake


def configure(session, **overrides) -> None:
    values = {
        "push_enabled": "1",
        "push_server": "https://ntfy.example",
        "push_topic": TOPIC,
        **overrides,
    }
    for key, value in values.items():
        settings_store.set_setting(session, key, value)
    session.commit()


def overdue_jar(session, name: str = "Old Rye"):
    jar = jar_service.create_jar(
        session, name=name, origin=JarOrigin.HOMEMADE,
        state=JarState.ACTIVE, feed_interval_room_h=12,
    )
    jar_service.log_feeding(
        session, jar, fed_at=utcnow() - timedelta(hours=20),
        starter_g=20, flour_g=40, water_g=40,
    )
    session.commit()
    return jar


def the_alert() -> Alert:
    with get_sessionmaker()() as fresh:
        return fresh.query(Alert).one()


# --- An alert fires -----------------------------------------------------


def test_a_fired_alert_is_posted_once_with_the_right_headers(session, transport):
    configure(session, push_token=TOKEN, push_base_url="http://192.168.1.20:8420")
    jar = overdue_jar(session)

    scheduler.reconcile_now()

    assert len(transport.posts) == 1
    post = transport.posts[0]
    assert post["url"] == f"https://ntfy.example/{TOPIC}"
    assert post["timeout"] == 5
    headers = post["headers"]
    assert headers["Title"] == "Feed Old Rye"
    assert headers["Priority"] == "default"
    assert headers["Tags"] == "spoon"
    assert headers["Click"] == f"http://192.168.1.20:8420/jars/{jar.id}/feed"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert "Old Rye is due a feed" in post["body"].decode("utf-8")
    assert the_alert().pushed_at is not None


def test_no_click_address_without_the_apps_own_address(session, transport):
    configure(session)
    overdue_jar(session)

    scheduler.reconcile_now()

    headers = transport.posts[0]["headers"]
    assert "Click" not in headers
    assert "Authorization" not in headers


def test_reconciling_again_does_not_resend(session, transport):
    configure(session)
    overdue_jar(session)

    for _ in range(4):
        scheduler.reconcile_now()

    assert len(transport.posts) == 1


def test_a_snooze_that_runs_out_sends_it_again(session, transport):
    configure(session)
    overdue_jar(session)
    scheduler.reconcile_now()
    now = utcnow()

    alert = session.query(Alert).one()
    alert_service.snooze(session, alert, now, 30)
    session.commit()

    # Still snoozed: silent.
    assert push.deliver(session, now + timedelta(minutes=10)).sent == 0
    assert len(transport.posts) == 1

    # The snooze has ended: once more, and only once.
    later = now + timedelta(minutes=31)
    assert push.deliver(session, later).sent == 1
    session.commit()
    assert push.deliver(session, later + timedelta(minutes=1)).sent == 0
    assert len(transport.posts) == 2


def test_an_acknowledged_alert_is_never_sent(session, transport):
    configure(session, push_enabled="0")
    overdue_jar(session)
    scheduler.reconcile_now()
    alert = session.query(Alert).one()
    alert_service.acknowledge(session, alert, utcnow())
    configure(session)

    scheduler.reconcile_now()

    assert transport.posts == []


def test_switched_off_sends_nothing(session, transport):
    configure(session, push_enabled="0")
    overdue_jar(session)

    scheduler.reconcile_now()

    assert transport.posts == []
    assert the_alert().fired_at is not None
    assert the_alert().pushed_at is None


def test_off_is_the_default(session, transport):
    overdue_jar(session)

    scheduler.reconcile_now()

    assert not push.config(session).enabled
    assert transport.posts == []


# --- When it does not go -------------------------------------------------


def test_a_failure_is_recorded_and_does_not_raise(session, transport):
    configure(session)
    overdue_jar(session)
    transport.error = push.PushError("could not reach the server (down)")

    result = scheduler.reconcile_now()

    # The alert still fired: the phone is not allowed to get in the way.
    assert len(result.fired) == 1
    alert = the_alert()
    assert alert.pushed_at is None
    assert "could not reach the server" in alert.push_error
    assert push.last_failure(session).error == alert.push_error


def test_any_other_error_from_the_transport_is_contained(session, transport):
    configure(session)
    overdue_jar(session)
    transport.error = RuntimeError("something nobody planned for")

    result = scheduler.reconcile_now()

    assert len(result.fired) == 1
    assert "RuntimeError" in the_alert().push_error


def test_a_failed_push_is_tried_again_and_the_error_cleared(session, transport):
    configure(session)
    overdue_jar(session)
    transport.error = push.PushError("no answer within 5 seconds")
    scheduler.reconcile_now()

    transport.error = None
    scheduler.reconcile_now()
    scheduler.reconcile_now()

    assert len(transport.posts) == 2  # the failure, then the one that went
    alert = the_alert()
    assert alert.pushed_at is not None
    assert alert.push_error is None
    assert push.last_failure(session) is None


def test_the_first_failure_ends_the_pass(session, transport):
    configure(session)
    overdue_jar(session, "Old Rye")
    overdue_jar(session, "Control")
    transport.error = push.PushError("down")

    scheduler.reconcile_now()

    # Two alerts are showing; a dead server is only waited on once a tick.
    assert len(transport.posts) == 1


def test_a_real_refused_connection_becomes_a_push_error():
    cfg = push.PushConfig(
        enabled=True, server="http://127.0.0.1:9", topic=TOPIC, token="", base_url=""
    )
    with pytest.raises(push.PushError):
        push.send(cfg, push.Message(title="t", body="b"))


# --- What a notification says -------------------------------------------


def test_a_name_outside_ascii_survives_the_header(session, transport):
    configure(session)
    overdue_jar(session, "Закваска")

    scheduler.reconcile_now()

    title = transport.posts[0]["headers"]["Title"]
    title.encode("latin-1")  # what the wire can carry
    assert title.startswith("=?UTF-8?B?") and title.endswith("?=")
    assert base64.b64decode(title[10:-2]).decode("utf-8") == "Feed Закваска"


def test_bake_alerts_are_high_priority_and_feeds_are_not(session):
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("America/New_York")
    jar = overdue_jar(session)
    feed = Alert(jar_id=jar.id, kind=AlertKind.FEED_DUE, due_at=utcnow())
    feed.jar = jar
    assert push.message_for(feed, temp_unit="F", tz=tz).priority == "default"

    for kind in AlertKind:
        if not kind.is_about_a_bake:
            continue
        step = Alert(kind=kind, due_at=utcnow())
        message = push.message_for(step, temp_unit="F", tz=tz)
        assert message.priority == "high", kind
        assert message.tags, kind


def test_a_line_break_cannot_get_into_a_header():
    assert "\n" not in push._header("Feed\r\nX-Injected: yes")


# --- The token stays put -------------------------------------------------


def test_the_token_is_never_logged(session, transport, caplog):
    configure(session, push_token=TOKEN)
    overdue_jar(session)
    zakvaska = logging.getLogger("zakvaska")
    zakvaska.addHandler(caplog.handler)
    try:
        with caplog.at_level(logging.DEBUG, logger="zakvaska"):
            scheduler.reconcile_now()
            transport.error = push.PushError("the server refused it (403)")
            overdue_jar(session, "Control")
            scheduler.reconcile_now()
            transport.error = RuntimeError(f"boom with {TOKEN}")
            scheduler.reconcile_now()
    finally:
        zakvaska.removeHandler(caplog.handler)

    assert caplog.records, "the push should have logged something"
    assert TOKEN not in caplog.text


def test_the_token_is_never_in_the_page(client, session):
    configure(session, push_token=TOKEN)

    page = client.get("/settings/devices")

    assert page.status_code == 200
    assert "Phone notifications" in page.text
    assert TOKEN not in page.text
    assert "Leave blank to keep it" in page.text


def test_the_token_is_not_in_an_export_and_survives_a_restore(session, tmp_path):
    configure(session, push_token=TOKEN)
    archive = tmp_path / "export.zip"

    backup.write_export(archive, session)

    assert TOKEN.encode() not in archive.read_bytes()
    import zipfile

    with zipfile.ZipFile(archive) as opened:
        for name in opened.namelist():
            assert TOKEN.encode() not in opened.read(name), name

    backup.restore(session, archive, keep_copy=False)
    session.expire_all()
    assert push.config(session).token == TOKEN
    assert push.config(session).topic == TOPIC


# --- The settings page ---------------------------------------------------


def test_the_page_offers_a_random_topic_without_saving_it(client, session):
    page = client.get("/settings/devices")

    assert 'value="zakvaska-' in page.text
    assert "keep it secret" in page.text
    assert settings_store.get_setting(session, "push_topic") == ""
    # No topic saved, so nothing to scan or test yet.
    assert 'class="qr"' not in page.text
    assert "Send test" not in page.text


def test_suggested_topics_are_long_and_all_different():
    topics = {push.suggest_topic() for _ in range(50)}

    assert len(topics) == 50
    for topic in topics:
        assert len(topic) == len("zakvaska-") + 22
        assert push.clean_topic(topic) == topic


def test_saving_round_trips_and_shows_the_qr_and_links(client, session):
    response = client.post(
        "/settings/push",
        data={
            "enabled": "1",
            "server": "https://ntfy.example/",
            "topic": TOPIC,
            "token": TOKEN,
            "base_url": "http://192.168.1.20:8420/",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    cfg = push.config(session)
    assert cfg.enabled
    assert cfg.server == "https://ntfy.example"
    assert cfg.topic == TOPIC
    assert cfg.token == TOKEN
    assert cfg.base_url == "http://192.168.1.20:8420"

    page = client.get("/settings/devices").text
    assert 'class="qr"' in page
    # The bare name is what the ntfy app asks for, so it is shown on its own.
    assert f"<code>{TOPIC}</code>" in page
    # Not the public server, so the app has to be told which.
    assert "Use another server" in page
    assert f"ntfy://ntfy.example/{TOPIC}" in page
    assert f"https://ntfy.example/{TOPIC}" in page
    assert "Send test" in page


def test_a_blank_token_keeps_the_saved_one_and_the_box_removes_it(client, session):
    configure(session, push_token=TOKEN)
    form = {"enabled": "1", "server": "https://ntfy.example", "topic": TOPIC}

    client.post("/settings/push", data={**form, "token": ""})
    session.expire_all()
    assert push.config(session).token == TOKEN

    client.post("/settings/push", data={**form, "token": "", "clear_token": "1"})
    session.expire_all()
    assert push.config(session).token == ""


@pytest.mark.parametrize(
    "field, value",
    [
        ("server", "ftp://ntfy.example"),
        ("server", "not an address"),
        ("topic", "has spaces"),
        ("topic", "x" * 65),
        ("token", "two words"),
        ("base_url", "192.168.1.20:8420"),
    ],
)
def test_nonsense_is_refused_and_nothing_is_saved(client, session, field, value):
    form = {"enabled": "1", "server": "https://ntfy.example", "topic": TOPIC}

    response = client.post("/settings/push", data={**form, field: value})

    assert response.status_code == 400
    assert not push.config(session).enabled
    assert push.config(session).topic == ""


def test_it_cannot_be_switched_on_without_a_topic(client, session):
    response = client.post(
        "/settings/push", data={"enabled": "1", "server": "", "topic": ""}
    )

    assert response.status_code == 400
    assert "need a topic" in response.text
    assert not push.config(session).enabled


def test_an_http_server_gets_the_insecure_flag_in_the_app_link(session):
    configure(session, push_server="http://192.168.1.5:8080")

    assert push.config(session).app_link == (
        f"ntfy://192.168.1.5:8080/{TOPIC}?secure=false"
    )


def test_send_test_posts_and_says_so_inline(client, session, transport):
    configure(session, push_enabled="0", push_token=TOKEN)

    response = client.post("/settings/push/test", headers={"HX-Request": "true"})

    assert response.status_code == 200
    assert "Sent." in response.text
    assert "<html" not in response.text  # just the line, for the page to swap in
    assert len(transport.posts) == 1
    assert transport.posts[0]["url"] == f"https://ntfy.example/{TOPIC}"
    assert TOKEN not in response.text


def test_send_test_shows_the_error_inline(client, session, transport):
    configure(session)
    transport.error = push.PushError("the server answered 404 Not Found")

    fragment = client.post("/settings/push/test", headers={"HX-Request": "true"})
    page = client.post("/settings/push/test")

    for response in (fragment, page):
        assert response.status_code == 200
        assert "Test failed: the server answered 404 Not Found" in response.text
    assert "Phone notifications" in page.text


def test_the_last_failure_is_shown_in_settings(client, session, transport):
    configure(session)
    overdue_jar(session)
    transport.error = push.PushError("no answer within 5 seconds")
    scheduler.reconcile_now()

    page = client.get("/settings/devices").text

    assert "Last push failed" in page
    assert "no answer within 5 seconds" in page


# --- The QR code ---------------------------------------------------------


def test_a_qr_code_has_the_shape_the_standard_gives_it():
    link = f"ntfy://ntfy.sh/{push.suggest_topic()}"

    grid = qr.matrix(link)

    version = qr.version_for(len(link))
    assert version == 4
    assert len(grid) == 17 + 4 * version
    assert all(len(row) == len(grid) for row in grid)
    # The three finders: a dark 3x3 middle inside a light ring inside a dark one.
    for cx, cy in ((3, 3), (len(grid) - 4, 3), (3, len(grid) - 4)):
        assert grid[cy][cx] and not grid[cy][cx + 2] and grid[cy][cx + 3]
    # The one module that is dark in every symbol.
    assert grid[len(grid) - 8][8]


def test_a_known_symbol_is_drawn_bit_for_bit():
    # "a" at version 1-M, mask 0, as decoded by an independent reader
    # (zxing-cpp) while this was written. Guards the tables and the
    # arithmetic against a slip.
    rows = ["".join("#" if dark else "." for dark in row) for row in qr.matrix("a", mask=0)]

    assert rows[0] == "#######." + rows[0][8:13] + ".#######"
    assert qr._codewords(b"a", 1) == [
        0x40, 0x16, 0x10, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11, 0xEC, 0x11, 0xEC,
        0x11, 0xEC, 0x11, 0xEC, 0xFC, 0xA0, 0x27, 0xA2, 0x62, 0x6B, 0x32, 0x3B,
        0x6F, 0x1C,
    ]


def test_too_long_for_a_qr_is_no_qr_and_the_page_still_opens(client, session):
    assert qr.matrix("x" * 214) is None
    assert qr.matrix("x" * 213) is not None

    configure(session, push_server="https://" + "a" * 200 + ".example")
    page = client.get("/settings/devices")

    assert page.status_code == 200
    assert 'class="qr"' not in page.text
    assert "Send test" in page.text


def test_the_qr_holds_the_https_address_not_the_app_link(client, session):
    # An iPhone's camera reads an ntfy:// QR as "No data".
    configure(session)
    cfg = push.config(session)
    path, _ = qr.svg_path(qr.matrix(cfg.publish_url))

    page = client.get("/settings/devices").text

    assert cfg.publish_url.startswith("https://")
    assert f'd="{path}"' in page


def test_the_public_server_needs_no_server_step(client, session):
    configure(session, push_server=push.DEFAULT_SERVER)

    assert "Use another server" not in client.get("/settings/devices").text


def test_connections_is_a_tab_of_its_own(client):
    general = client.get("/settings").text
    connections = client.get("/settings/connections").text
    assert 'href="/settings/connections"' in general
    for moved in ("Nodes on your network", "Counter node"):
        assert moved in connections and moved not in general
    assert "Feeding rhythm" in general and "Feeding rhythm" not in connections


def test_phone_notifications_are_on_the_devices_tab(client):
    devices = client.get("/settings/devices").text
    assert 'id="phone"' in devices and "Phone notifications" in devices
    for elsewhere in ("/settings", "/settings/connections"):
        assert "Phone notifications</h2>" not in client.get(elsewhere).text


def test_saving_phone_notifications_comes_back_to_devices(client):
    answer = client.post(
        "/settings/push", data={"topic": "zk-test-topic"}, follow_redirects=False
    )
    assert answer.status_code == 303
    assert answer.headers["location"] == "/settings/devices#phone"
