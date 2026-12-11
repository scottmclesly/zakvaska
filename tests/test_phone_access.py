"""Phone access: pairing a phone, and what the network listener then lets it do.

Most of this drives `lan.door(app)`, the exact ASGI object the second
listener serves, as tests/test_node_listener.py does. The last class starts
the real second server, bound to 127.0.0.1. Nothing here listens on the
network, starts `dns-sd`, or asks the network for a name (conftest).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app import lan
from app.main import app
from app.models.device import Device, PairToken
from app.services import devices, settings_store
from tests.test_node_listener import Advert, ask, fetch

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
HOST = "zakvaska.local:8421"
SAME = {"Host": HOST, "Origin": f"http://{HOST}"}


@pytest.fixture
def door(_schema) -> TestClient:
    return TestClient(lan.door(app))


@pytest.fixture(autouse=True)
def _fresh_limiter():
    devices.pairing.reset()
    yield
    devices.pairing.reset()


@pytest.fixture
def phones_on(session):
    settings_store.set_setting(session, lan.PHONE_KEY, "1")
    session.commit()


@pytest.fixture
def cookie(session, phones_on) -> str:
    """A paired phone's cookie."""
    made = devices.redeem(session, devices.new_token(session), "Scott's iPhone")
    session.commit()
    return made


def as_phone(cookie: str, **more) -> dict:
    return {"Host": HOST, "Cookie": f"theme=dark; {devices.COOKIE}={cookie}", **more}


class TestATokenIsGoodOnceForFiveMinutes:
    def test_it_pairs_a_device_and_only_hashes_are_kept(self, session):
        token = devices.new_token(session, NOW)
        cookie = devices.redeem(session, token, "  Scott's   iPhone ", NOW + timedelta(minutes=1))
        session.commit()

        assert cookie and len(cookie) >= 43                      # 32 random bytes
        [device] = devices.all_devices(session)
        assert device.name == "Scott's iPhone"
        stored = session.query(PairToken).one().token_sha256 + device.cookie_sha256
        assert token not in stored and cookie not in stored and len(device.cookie_sha256) == 64
        assert devices.device_for(session, cookie).id == device.id

    def test_single_use(self, session):
        token = devices.new_token(session, NOW)
        assert devices.redeem(session, token, "one", NOW)
        assert devices.redeem(session, token, "two", NOW) is None
        assert len(devices.all_devices(session)) == 1

    def test_it_expires(self, session):
        token = devices.new_token(session, NOW)
        assert devices.token_is_good(session, token, NOW + timedelta(minutes=4, seconds=59))
        assert not devices.token_is_good(session, token, NOW + timedelta(minutes=5))
        assert devices.redeem(session, token, "late", NOW + timedelta(minutes=5)) is None

    @pytest.mark.parametrize("wrong", ["", "x", "a" * 43, "../../settings", None])
    def test_a_wrong_token_pairs_nothing(self, session, wrong):
        devices.new_token(session, NOW)
        assert devices.redeem(session, wrong, "nobody", NOW) is None

    def test_a_revoked_device_is_not_known_again(self, session, cookie):
        [device] = devices.all_devices(session)
        devices.revoke(session, device)
        session.commit()
        assert devices.device_for(session, cookie) is None and devices.all_devices(session) == []

    def test_last_seen_is_noted_but_not_on_every_request(self, session):
        token = devices.new_token(session, NOW)
        cookie = devices.redeem(session, token, "phone", NOW)
        device = devices.device_for(session, cookie, NOW + timedelta(seconds=30))
        assert device.last_seen_at == NOW
        devices.device_for(session, cookie, NOW + timedelta(minutes=3))
        assert device.last_seen_at == NOW + timedelta(minutes=3)


class TestTheDoorForPhones:
    def test_off_by_default_a_cookie_opens_nothing(self, door, session):
        made = devices.redeem(session, devices.new_token(session), "phone")
        session.commit()
        assert not lan.phone_wanted(session)
        for path in ("/", "/jars/new", "/supplies", f"/pair/{'a' * 43}"):
            assert ask(door, "GET", path, headers=as_phone(made))["status"] == 404, path

    def test_without_a_cookie_there_is_no_notebook(self, door, phones_on):
        for path in ("/", "/supplies", "/static/css/app.css", "/health", "/settings"):
            assert ask(door, "GET", path, headers={"Host": HOST})["status"] == 404, path

    def test_a_cookie_nobody_was_given_opens_nothing(self, door, cookie):
        assert ask(door, "GET", "/", headers=as_phone("A" * 43))["status"] == 404
        assert ask(door, "GET", "/", headers=as_phone(cookie[:-1]))["status"] == 404

    def test_a_paired_phone_gets_the_notebook(self, door, cookie):
        for path in ("/", "/recipes", "/bakes", "/supplies", "/station", "/static/css/app.css",
                     "/manifest.webmanifest", "/api/alerts"):
            assert ask(door, "GET", path, headers=as_phone(cookie))["status"] == 200, path

    @pytest.mark.parametrize("path", [
        "/settings", "/settings/connections", "/settings/devices", "/settings/node",
        "/backup", "/backup/export", "/api/nodes", "/api/nodes/bridge", "/docs", "/openapi.json",
        "/mcp",
    ])
    def test_what_stays_on_the_computer_is_forbidden_to_it(self, door, cookie, path):
        answer = ask(door, "GET", path, headers=as_phone(cookie))
        assert answer["status"] == 403, path
        assert b"done at the notebook itself" in answer["body"]

    @pytest.mark.parametrize("path", [
        "/settings/devices/pair", "/settings/devices/access", "/settings/devices/1/revoke",
        "/settings/lan", "/settings/units", "/settings/node/connect", "/settings/node/update",
        "/settings/node/web/begin", "/backup/restore", "/backup/inspect", "/api/nodes/bridge",
        "/demo/load", "/mcp",
    ])
    def test_nor_can_it_change_any_of_it(self, door, cookie, path):
        assert ask(door, "POST", path, headers=as_phone(cookie, **SAME))["status"] == 403, path

    @pytest.mark.parametrize("path", [
        "//settings", "/supplies/../settings", "/supplies/%2e%2e/settings", "/Settings",
        "/supplies;/settings", "/./settings",
    ])
    def test_another_spelling_is_no_way_round(self, door, cookie, path):
        assert ask(door, "GET", path, headers=as_phone(cookie))["status"] in (403, 404), path
        assert ask(door, "GET", path, headers=as_phone(cookie)).get("body", b"").find(b"Settings</h1>") == -1

    def test_a_revoked_phone_is_shut_out_at_once(self, door, session, cookie):
        assert ask(door, "GET", "/", headers=as_phone(cookie))["status"] == 200
        devices.revoke(session, devices.all_devices(session)[0])
        session.commit()
        assert ask(door, "GET", "/", headers=as_phone(cookie))["status"] == 404

    def test_switching_phones_off_shuts_every_phone_out(self, door, session, cookie):
        settings_store.set_setting(session, lan.PHONE_KEY, "0")
        session.commit()
        assert ask(door, "GET", "/", headers=as_phone(cookie))["status"] == 404

    def test_a_node_is_served_as_before(self, door, cookie):
        assert ask(door, "GET", "/api/nodes/health")["status"] == 401

    def test_only_get_head_and_post(self, door, cookie):
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS"):
            assert ask(door, method, "/", headers=as_phone(cookie, **SAME))["status"] == 404


class TestTheOriginCheck:
    def post(self, door, cookie, **headers):
        return ask(door, "POST", "/hints/restore", headers=as_phone(cookie, **headers),
                   body=b"")["status"]

    def test_a_form_this_listener_served_is_let_through(self, door, cookie):
        assert self.post(door, cookie, Origin=f"http://{HOST}") not in (403, 404, 429)

    def test_another_site_s_form_is_refused(self, door, cookie):
        assert self.post(door, cookie, Origin="http://evil.example") == 403
        assert self.post(door, cookie, Origin=f"https://{HOST}") == 403
        assert self.post(door, cookie, Origin="http://zakvaska.local") == 403    # another port
        assert self.post(door, cookie, Origin="null") == 403

    def test_no_origin_falls_back_to_the_referer_and_neither_is_a_refusal(self, door, cookie):
        assert self.post(door, cookie) == 403
        assert self.post(door, cookie, Referer="http://evil.example/x") == 403
        assert self.post(door, cookie, Referer=f"http://{HOST}.evil.example/") == 403
        assert self.post(door, cookie, Referer=f"http://{HOST}/supplies") not in (403, 404)

    def test_reading_needs_no_origin(self, door, cookie):
        assert ask(door, "GET", "/", headers=as_phone(cookie))["status"] == 200


class TestPairingThroughTheDoor:
    def token(self, session) -> str:
        made = devices.new_token(session)
        session.commit()
        return made

    def test_the_page_asks_a_name_and_spends_nothing(self, door, session, phones_on):
        token = self.token(session)
        for _ in range(2):      # a camera's preview, then the person
            page = ask(door, "GET", f"/pair/{token}", headers={"Host": HOST})
            assert page["status"] == 200 and b"Pair this phone" in page["body"]
        assert b"/static/" not in page["body"]       # it is served nothing else yet
        assert devices.token_is_good(session, token)

    def test_posting_it_sets_the_cookie_and_pairs(self, session, phones_on):
        token = self.token(session)
        # Not entered as a context: the door serves with the lifespan off.
        phone = TestClient(lan.door(app), base_url=f"http://{HOST}")
        answer = phone.post(f"/pair/{token}", data={"name": "Scott's iPhone"},
                            headers={"Origin": f"http://{HOST}"}, follow_redirects=False)
        assert answer.status_code == 303 and answer.headers["location"] == "/"
        set_cookie = answer.headers["set-cookie"]
        assert set_cookie.startswith(f"{devices.COOKIE}=")
        assert "HttpOnly" in set_cookie and "SameSite=lax" in set_cookie and "Path=/" in set_cookie
        assert int(re.search(r"Max-Age=(\d+)", set_cookie).group(1)) >= 360 * 24 * 3600
        assert "Secure" not in set_cookie            # plain HTTP: a Secure cookie would never come back
        value = re.match(rf"{devices.COOKIE}=([^;]+)", set_cookie).group(1)
        assert devices.device_for(session, value).name == "Scott's iPhone"

    def test_a_second_phone_cannot_use_the_same_code(self, door, session, phones_on):
        token = self.token(session)
        assert ask(door, "POST", f"/pair/{token}", headers=SAME, body=b"name=one")["status"] == 303
        again = ask(door, "POST", f"/pair/{token}", headers=SAME, body=b"name=two")
        assert again["status"] == 410 and b"no longer good" in again["body"]
        assert len(devices.all_devices(session)) == 1

    def test_a_wrong_or_stale_code_is_said_plainly(self, door, session, phones_on):
        assert ask(door, "GET", f"/pair/{'x' * 43}", headers={"Host": HOST})["status"] == 410
        assert ask(door, "GET", "/pair/short", headers={"Host": HOST})["status"] == 404
        assert ask(door, "GET", "/pair", headers={"Host": HOST})["status"] == 404

    def test_the_post_must_come_from_the_pairing_page(self, door, session, phones_on):
        token = self.token(session)
        refused = ask(door, "POST", f"/pair/{token}", body=b"name=x",
                      headers={"Host": HOST, "Origin": "http://evil.example"})
        assert refused["status"] == 403 and devices.token_is_good(session, token)

    def test_guessing_is_slowed_down(self, door, phones_on):
        statuses = [
            ask(door, "GET", f"/pair/{'g' * 42}{n % 10}", headers={"Host": HOST})["status"]
            for n in range(devices.ATTEMPTS + 3)
        ]
        assert statuses[:devices.ATTEMPTS] == [410] * devices.ATTEMPTS
        assert statuses[devices.ATTEMPTS:] == [429] * 3

    def test_with_phones_off_there_is_no_pairing_page(self, door, session):
        token = self.token(session)
        assert ask(door, "GET", f"/pair/{token}", headers={"Host": HOST})["status"] == 404


class TestSettingsDevices:
    @pytest.fixture
    def loopback(self, monkeypatch):
        monkeypatch.setattr(lan, "EVERY_ADDRESS", "127.0.0.1")
        monkeypatch.setattr(lan, "NETWORK_PORT", 0)
        monkeypatch.setattr(lan, "PORT_TRIES", 1)
        advert = Advert()
        monkeypatch.setattr(lan, "spawn_advert", advert)
        monkeypatch.setattr(lan, "advert_command", lambda port, ident: ["sign", str(port), ident])
        monkeypatch.setattr(lan, "hostname_command",
                            lambda name, port, ip: ["name", name, str(port), ip])
        return advert

    def test_off_by_default_and_nothing_is_listening(self, client, session):
        status = lan.phone_status(session)
        assert (status.wanted, status.up, status.port, status.hostname) == (False, False, None, None)
        assert lan.network_port() is None
        page = client.get("/settings/devices").text
        assert "Use it from your phone" in page and "checked" not in page
        assert "Pair a phone" not in page
        assert client.post("/settings/devices/pair").status_code == 409

    def test_switching_it_on_starts_the_listener_and_names_the_machine(self, client, session, loopback):
        client.post("/settings/devices/access", data={"enabled": "on"})
        status = lan.phone_status(session)
        assert status.up and status.port and status.hostname == "zakvaska.local"
        assert ["name", "zakvaska", str(status.port), "192.168.50.2"] in loopback.commands
        base = f"http://127.0.0.1:{status.port}"
        assert fetch(base + "/") == 404                       # no cookie, no notebook
        assert fetch(base + "/api/nodes/health") == 401       # nodes as ever

        page = client.post("/settings/devices/pair").text
        assert page.count('class="qr"') == 2 and "Try this one" in page
        assert f"http://zakvaska.local:{status.port}" in page
        token_hash = session.query(PairToken).one().token_sha256
        assert token_hash not in page

        client.post("/settings/devices/access", data={})
        assert not lan.phone_status(session).up and lan.network_port() is None
        with pytest.raises(OSError):
            fetch(base + "/")

    def test_a_real_phone_s_round_trip(self, client, session, loopback):
        client.post("/settings/devices/access", data={"enabled": "on"})
        port = lan.phone_status(session).port
        token = devices.new_token(session)
        session.commit()
        phone = TestClient(lan.door(app), base_url=f"http://127.0.0.1:{port}")
        phone.post(f"/pair/{token}", data={"name": "Pixel"},
                   headers={"Origin": f"http://127.0.0.1:{port}"}, follow_redirects=False)
        cookie = phone.cookies.get(devices.COOKIE)
        held = {"Cookie": f"{devices.COOKIE}={cookie}"}
        base = f"http://127.0.0.1:{port}"
        assert fetch(base + "/", held) == 200
        assert fetch(base + "/supplies", held) == 200
        assert fetch(base + "/settings", held) == 403
        assert fetch(base + "/backup/export", held) == 403
        assert "Pixel" in client.get("/settings/devices").text

    def test_a_taken_name_steps_aside_and_the_code_says_the_name_in_use(self, client, session, loopback, monkeypatch):
        monkeypatch.setattr(lan, "name_taken", lambda name, ip: name in ("zakvaska", "zakvaska-2"))
        client.post("/settings/devices/access", data={"enabled": "on"})
        status = lan.phone_status(session)
        assert status.hostname == "zakvaska-3.local"
        assert f"http://zakvaska-3.local:{status.port}" in client.post("/settings/devices/pair").text

    def test_the_name_follows_a_new_address(self, client, session, loopback, monkeypatch):
        client.post("/settings/devices/access", data={"enabled": "on"})
        before = len(loopback.commands)
        lan.tick()
        assert len(loopback.commands) == before               # nothing changed: nothing restarted
        monkeypatch.setattr(lan, "lan_ip", lambda: "192.168.50.9")
        lan.tick()
        assert loopback.commands[-1][-1] == "192.168.50.9"

    def test_nodes_keep_the_listener_when_phones_are_switched_off(self, client, session, loopback):
        lan.switch(session, True)
        client.post("/settings/devices/access", data={"enabled": "on"})
        port = lan.network_port()
        client.post("/settings/devices/access", data={})
        assert lan.network_port() == port and fetch(f"http://127.0.0.1:{port}/api/nodes/health") == 401
        assert lan.phone_status(session).hostname is None       # the name goes with the phones

    def test_and_phones_keep_it_when_the_nodes_are_switched_off(self, client, session, loopback):
        client.post("/settings/devices/access", data={"enabled": "on"})
        lan.switch(session, True)
        lan.switch(session, False)
        assert lan.phone_status(session).up and lan.network_port() is not None

    def test_it_starts_by_itself_while_the_setting_is_on(self, session, loopback):
        settings_store.set_setting(session, lan.PHONE_KEY, "1")
        session.commit()
        with TestClient(app):
            assert lan.phone_status(session).up
        assert lan.network_port() is None

    def test_revoking_from_the_list(self, client, session, cookie):
        [device] = devices.all_devices(session)
        assert "Scott&#39;s iPhone" in client.get("/settings/devices").text
        client.post(f"/settings/devices/{device.id}/revoke")
        session.expire_all()
        assert session.get(Device, device.id).cookie_sha256 is None
        assert "No phone is paired" in client.get("/settings/devices").text

    def test_where_the_app_already_answers_the_network_pairing_is_not_used(self, client, session, monkeypatch):
        monkeypatch.setattr(lan, "primary_host", lambda: "0.0.0.0")
        page = client.get("/settings/devices").text
        assert "pairing is not used" in page and "Pair a phone" not in page
        client.post("/settings/devices/access", data={"enabled": "on"})
        assert not lan.phone_wanted(session)
        assert client.get(f"/pair/{'a' * 43}").status_code == 404


class TestPairingsStayOnThisMachine:
    def test_an_export_carries_no_device_and_a_restore_keeps_them(self, session, cookie, tmp_path):
        from app.services import backup

        path = tmp_path / "export.zip"
        manifest = backup.write_export(path, session)
        assert manifest.tables["device"] == 0 and manifest.tables["pair_token"] == 0
        backup.restore(session, path, keep_copy=False)
        assert devices.device_for(session, cookie) is not None


class TestWhatAPhoneIsOffered:
    """A paired phone is never served Settings, so no page sends it there:
    the header's fourth place is Supplies, with the camera to scan by."""

    def page(self, door, cookie, path):
        answer = ask(door, "GET", path, headers=as_phone(cookie))
        assert answer["status"] == 200, path
        return answer["body"].decode()

    def test_the_header_leads_to_supplies_not_settings(self, door, cookie):
        for path in ("/", "/recipes", "/bakes", "/supplies"):
            page = self.page(door, cookie, path)
            assert '<span>Supplies</span>' in page and 'href="/supplies"' in page, path
            assert 'href="/settings' not in page, path

    def test_supplies_has_no_tab_it_cannot_open(self, door, cookie):
        page = self.page(door, cookie, "/supplies")
        assert "<h1>Supplies</h1>" in page and 'href="/equipment"' in page
        for closed in ("/settings/devices", "/settings/connections", "/backup"):
            assert f'href="{closed}"' not in page

    def test_scanning_with_the_camera_is_the_first_thing_on_it(self, door, cookie):
        page = self.page(door, cookie, "/supplies")
        assert "Scan a barcode" in page and 'capture="environment"' in page
        assert page.index("Scan a barcode") < page.index('name="code"')
        assert "autofocus" not in page          # no keyboard over the camera button

    def test_a_photo_sent_from_the_phone_is_read(self, door, session, cookie):
        from pathlib import Path

        picture = (Path(__file__).parent / "fixtures" / "barcode-upc-a.jpg").read_bytes()
        boundary = "zk"
        body = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="b.jpg"\r\n'
            "Content-Type: image/jpeg\r\n\r\n"
        ).encode() + picture + f"\r\n--{boundary}--\r\n".encode()
        answer = ask(door, "POST", "/supplies/scan", body=body, headers=as_phone(
            cookie, **SAME, **{"Content-Type": f"multipart/form-data; boundary={boundary}",
                               "Content-Length": str(len(body))}))
        assert answer["status"] == 200
        assert b'value="0039978003867"' in answer["body"] and b"New supply" in answer["body"]

    def test_the_refusal_points_at_what_a_phone_can_do(self, door, cookie):
        answer = ask(door, "GET", "/settings", headers=as_phone(cookie))
        assert answer["status"] == 403 and b"href='/supplies'" in answer["body"]

    def test_at_the_notebook_itself_settings_is_where_it_was(self, client):
        page = client.get("/").text
        assert 'href="/settings"' in page and "<span>Settings</span>" in page
        assert 'aria-current="page">Supplies' in client.get("/supplies").text
