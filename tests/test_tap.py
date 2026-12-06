"""`/tap`: where a phone that taps the counter's tag goes, in order, and how
an unpaired phone asks to be paired from there."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import lan
from app.main import app
from app.models.base import utcnow
from app.models.enums import BakeStatus, JarOrigin, JarState, PhotoOwner
from app.models.ingredient import Ingredient
from app.models.photo import Photo
from app.services import bakes as bake_service
from app.services import devices, jar_ident
from app.services import jars as jar_service
from app.services import tap as tap_service
from tests.test_bake_routes import seed_recipe
from tests.test_phone_access import HOST, SAME, as_phone


@pytest.fixture(autouse=True)
def _fresh():
    jar_ident.reader.reset()
    devices.requests.reset()
    devices.pairing.reset()
    tap_service.link_feed.reset()
    yield
    jar_ident.reader.reset()
    devices.requests.reset()
    devices.pairing.reset()
    tap_service.link_feed.reset()


def a_jar(session, name="Old Rye", **kw):
    fields = {"name": name, "origin": JarOrigin.HOMEMADE, "state": JarState.ACTIVE, **kw}
    jar = jar_service.create_jar(session, **fields)
    session.commit()
    return jar


def a_supply(session, uid="deadbeef"):
    flour = Ingredient(name="Whole rye", nfc_uid=uid)
    session.add(flour)
    session.commit()
    return flour


def a_finished_bake(session, *, hours_ago=2.0, photo=False, status=BakeStatus.DONE):
    recipe = seed_recipe(session)
    bake = bake_service.start_bake(session, recipe.latest_version)
    bake_service.finish_bake(session, bake, utcnow() - timedelta(hours=hours_ago), status=status)
    if photo:
        session.add(Photo(owner_type=PhotoOwner.BAKE, owner_id=bake.id, path="a.jpg", thumb_path="a_t.jpg"))
    session.commit()
    return bake


def tap_tag(session, uid):
    from app.services import node_lines

    node_lines.take_tag(session, {"uid": uid})


class TestTheOrder:
    def test_nothing_known_is_the_home_page(self, session):
        assert tap_service.destination(session, utcnow()) == "/"

    def test_the_jar_next_due(self, session):
        jar = a_jar(session, feed_interval_room_h=12)
        jar_service.log_feeding(session, jar, fed_at=utcnow() - timedelta(hours=20), starter_g=20, flour_g=100, water_g=100)
        a_jar(session, "Resting", state=JarState.FRIDGE)
        session.commit()
        assert tap_service.destination(session, utcnow()) == f"/jars/{jar.id}"

    def test_a_jar_on_the_scale_beats_the_next_due(self, session):
        due = a_jar(session, feed_interval_room_h=12)
        jar_service.log_feeding(session, due, fed_at=utcnow() - timedelta(hours=20), starter_g=20, flour_g=100, water_g=100)
        here = a_jar(session, "Control", nfc_uid="04a1b2c3")
        tap_tag(session, "04a1b2c3")
        assert tap_service.destination(session, utcnow()) == f"/jars/{here.id}"

    def test_a_jar_on_the_scale_beats_a_bake_without_a_photo(self, session):
        here = a_jar(session, "Control", nfc_uid="04a1b2c3")
        tap_tag(session, "04a1b2c3")
        a_finished_bake(session)
        assert tap_service.destination(session, utcnow()) == f"/jars/{here.id}"

    def test_a_bake_without_a_photo_beats_the_next_due(self, session):
        due = a_jar(session, feed_interval_room_h=12)
        jar_service.log_feeding(session, due, fed_at=utcnow() - timedelta(hours=20), starter_g=20, flour_g=100, water_g=100)
        bake = a_finished_bake(session)
        assert tap_service.destination(session, utcnow()) == f"/bakes/{bake.id}#add-photo"

    def test_a_bake_with_a_photo_or_long_done_is_not_asked_for_one(self, session):
        a_finished_bake(session, photo=True)
        a_finished_bake(session, hours_ago=72)
        assert tap_service.destination(session, utcnow()) == "/"

    def test_a_supply_fob_beats_everything(self, session):
        a_finished_bake(session)
        flour = a_supply(session)
        tap_tag(session, "deadbeef")
        assert tap_service.destination(session, utcnow()) == f"/supplies/{flour.id}?scan=1#scan"

    def test_a_fob_read_more_than_thirty_seconds_ago_no_longer_counts(self, session):
        clock = [1000.0]
        reader = jar_ident.TagReader(clock=lambda: clock[0])
        flour = a_supply(session)
        tag, _ = reader.arrived(session, "deadbeef")
        reader.supply_tap(tag)
        clock[0] += 29
        assert reader.recent_supply(tap_service.SUPPLY_S).ingredient_id == flour.id
        clock[0] += 2
        assert reader.recent_supply(tap_service.SUPPLY_S) is None


class TestOnTheNotebooksOwnComputer:
    def test_a_tap_goes_straight_on(self, client, session):
        response = client.get("/tap", follow_redirects=False)
        assert (response.status_code, response.headers["location"]) == (303, "/")

    def test_the_product_page_has_the_scanner_ready(self, client, session):
        flour = a_supply(session)
        page = client.get(f"/supplies/{flour.id}?scan=1").text
        assert 'id="scan"' in page and "Scan the new bag" in page
        assert 'id="scan"' not in client.get(f"/supplies/{flour.id}").text


class TestFromAPhone:
    @pytest.fixture
    def door(self, _schema) -> TestClient:
        return TestClient(lan.door(app))

    @pytest.fixture
    def phones_on(self, session):
        from app.services import settings_store

        settings_store.set_setting(session, lan.PHONE_KEY, "1")
        session.commit()

    def test_a_paired_phone_is_sent_on(self, door, session, phones_on):
        cookie = devices.redeem(session, devices.new_token(session), "Phone")
        session.commit()
        response = door.get("/tap", headers=as_phone(cookie), follow_redirects=False)
        assert (response.status_code, response.headers["location"]) == (303, "/")

    def test_an_unpaired_phone_is_asked_and_reaches_nothing_else(self, door, phones_on):
        page = door.get("/tap", headers={"Host": HOST})
        assert page.status_code == 200 and "Ask to pair" in page.text
        assert "/static/" not in page.text
        for path in ("/", "/jars", "/supplies", "/tap/other", "/settings/devices"):
            assert door.get(path, headers={"Host": HOST}).status_code == 404, path

    def test_with_phone_access_off_nothing_answers(self, door):
        assert door.get("/tap", headers={"Host": HOST}).status_code == 404

    def test_asking_needs_this_listeners_origin(self, door, phones_on):
        response = door.post("/tap/pair", data={"name": "x"}, headers={"Host": HOST}, follow_redirects=False)
        assert response.status_code == 403

    def test_ask_allow_and_carry_on(self, door, client, session, phones_on):
        a_finished_bake(session)
        asked = door.post("/tap/pair", data={"name": "Kitchen phone"}, headers=SAME, follow_redirects=False)
        assert asked.status_code == 303
        waiting = door.get("/tap", headers={"Host": HOST})
        code = devices.requests.waiting()[0][2]
        assert "Waiting for a yes" in waiting.text and code in waiting.text

        # Not paired by asking alone.
        assert door.get("/", headers={"Host": HOST}).status_code == 404

        # At the notebook: the request is shown, with the same code, and allowed.
        settings = client.get("/settings/devices").text
        assert "Kitchen phone" in settings and code in settings
        key = devices.requests.waiting()[0][0]
        assert client.post(f"/settings/devices/asking/{key}/allow", follow_redirects=False).status_code == 303

        paired = door.get("/tap", headers={"Host": HOST}, follow_redirects=False)
        assert (paired.status_code, paired.headers["location"]) == (303, "/tap")
        assert devices.COOKIE in paired.cookies
        on = door.get("/tap", headers={"Host": HOST}, follow_redirects=False)
        assert on.headers["location"].endswith("#add-photo")
        assert [d.name for d in devices.all_devices(session)] == ["Kitchen phone"]

    def test_a_refused_phone_starts_again(self, door, client, phones_on):
        door.post("/tap/pair", data={"name": "x"}, headers=SAME)
        key = devices.requests.waiting()[0][0]
        client.post(f"/settings/devices/asking/{key}/refuse")
        assert "Ask to pair" in door.get("/tap", headers={"Host": HOST}).text

    def test_only_a_few_may_wait(self, phones_on):
        for _ in range(devices.REQUESTS_MAX):
            assert devices.requests.ask("p") is not None
        assert devices.requests.ask("p") is None

    def test_a_request_is_good_for_five_minutes(self):
        clock = [0.0]
        requests = devices.Requests(clock=lambda: clock[0])
        secret, _ = requests.ask("p")
        clock[0] += devices.REQUEST_TTL_S + 1
        assert requests.state(secret) == ("none", None)


class TestTheTagsLink:
    """The link on the ST25DV64, sent to the node (over USB there is no other way)."""

    UP = lan.PhoneStatus(wanted=True, main=False, up=True, port=8422, hostname="zakvaska.local", ip="192.168.1.20")
    OFF = lan.PhoneStatus(wanted=False, main=False, up=False, port=None, hostname=None, ip=None)

    def test_by_number_where_phones_are_let_in(self, session, monkeypatch):
        monkeypatch.setattr(lan, "phone_status", lambda s: self.UP)
        assert tap_service.tag_link(session) == "http://192.168.1.20:8422/tap"

    def test_none_while_no_phone_can_reach_it(self, session, monkeypatch):
        monkeypatch.setattr(lan, "phone_status", lambda s: self.OFF)
        assert tap_service.tag_link(session) is None

    def test_the_line_carries_the_sum_of_the_link(self):
        url = "http://192.168.1.20:8422/tap"
        assert tap_service.taplink_line(url) == f"taplink {url} {sum(url.encode()) & 0xFF:02x}"

    def test_sent_only_to_a_node_with_the_tag_on_change_and_now_and_then(self, session, monkeypatch):
        from app.services import node_lines

        clock = [100.0]
        feed = tap_service.LinkFeed(clock=lambda: clock[0])
        monkeypatch.setattr(tap_service, "link_feed", feed)
        monkeypatch.setattr(lan, "phone_status", lambda s: self.UP)
        assert node_lines.counter_commands(session) == []  # no node has said it has the tag
        node_lines.take_device_line(session, {"type": "i2c", "device": "st25dv64", "state": "present"})
        line = tap_service.taplink_line("http://192.168.1.20:8422/tap")
        assert line in node_lines.counter_commands(session)
        assert line not in node_lines.counter_commands(session)
        clock[0] += tap_service.LINK_EVERY_S
        assert line in node_lines.counter_commands(session)
        # A node that restarted has forgotten it: it goes again at once.
        node_lines.take_device_line(session, {"type": "i2c", "device": "st25dv64", "state": "present"})
        assert line in node_lines.counter_commands(session)
        monkeypatch.setattr(lan, "phone_status", lambda s: self.OFF)
        clock[0] += tap_service.LINK_EVERY_S
        assert not any(c.startswith("taplink") for c in node_lines.counter_commands(session))
        node_lines.take_device_line(session, {"type": "i2c", "device": "st25dv64", "state": "missing"})
        monkeypatch.setattr(lan, "phone_status", lambda s: self.UP)
        assert not any(c.startswith("taplink") for c in node_lines.counter_commands(session))

    def test_the_bridge_passes_it_and_nothing_like_it(self):
        import importlib.util
        import pathlib

        path = pathlib.Path(__file__).parent.parent / "tools" / "counter-bridge" / "bridge.py"
        spec = importlib.util.spec_from_file_location("bridge_for_tap", path)
        bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)
        assert bridge.allowed(tap_service.taplink_line("http://192.168.1.20:8422/tap"))
        for bad in ("taplink http://192.168.1.20:8422/settings 00", "taplink http://x/tap\ntare 00",
                    "taplink ftp://x/tap 00", "taplink http://x/tap"):
            assert not bridge.allowed(bad)
