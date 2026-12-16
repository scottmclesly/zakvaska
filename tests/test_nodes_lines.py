"""A paired node's lines over Wi-Fi: who may post them, and where each goes.

The node is `tests/fake_node.py`'s, posting through the test client. Nothing
here touches a serial port or the network.
"""

from __future__ import annotations

import json
import zipfile
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import Node, ScaleEvent
from app.services import backup, ingredients, jar_ident, node_lines, nodes, scale_live, station
from app.services.node_lines import registry
from tests import fake_node
from tests.fake_node import FakeNode

LINES = "/api/nodes/lines"


@pytest.fixture
def bench(monkeypatch):
    return fake_node.setup(monkeypatch)[0]


@pytest.fixture
def node(bench, session) -> FakeNode:
    board = FakeNode()
    fake_node.pair(session, board)
    return board


def feeding(monkeypatch, taps: list | None = None):
    """A guided feed in progress, as far as anything asking can tell."""
    feed = SimpleNamespace(
        feeding_id=None,
        on_ingredient=lambda ident, name, how: taps is not None and taps.append((name, how)),
    )
    monkeypatch.setattr(station, "current", lambda: feed)
    return feed


class TestWhoMayPost:
    def test_a_paired_node_is_answered(self, client, node):
        response = node.post(client)

        assert response.status_code == 200
        assert response.json() == {"commands": []}

    def test_only_the_hash_of_the_token_is_kept(self, session, node):
        row = session.scalars(select(Node)).one()

        assert row.token_sha256 == node_lines.hash_token(node.token)
        assert node.token not in json.dumps(
            {c.name: str(getattr(row, c.name)) for c in Node.__table__.columns}
        )

    @pytest.mark.parametrize(
        "headers",
        [
            {},
            {"X-Node-Token": "made-up-token-0123456789"},
            {"X-Node-Mac": fake_node.MAC},
            {"X-Node-Token": "another-token-0123456789", "X-Node-Mac": fake_node.MAC},
            {"X-Node-Token": "short", "X-Node-Mac": fake_node.MAC},
            # The right token, said from another address.
            {"X-Node-Token": "made-up-token-0123456789", "X-Node-Mac": "aa:bb:cc:dd:ee:99"},
            {"X-Node-Token": "made-up-token-0123456789", "X-Node-Mac": "not an address"},
        ],
    )
    def test_anything_else_is_401(self, client, node, headers):
        assert client.post(LINES, content="", headers=headers).status_code == 401
        assert client.get("/api/nodes/health", headers=headers).status_code == 401
        assert client.get("/api/nodes/firmware/esp32s3.bin", headers=headers).status_code == 401

    def test_health_says_ok_to_a_paired_node(self, client, node):
        response = client.get("/api/nodes/health", headers=node.headers())
        assert (response.status_code, response.json()) == (200, {"ok": True})

    def test_the_address_may_be_written_in_capitals(self, client, node):
        headers = {**node.headers(), "X-Node-Mac": node.mac.upper()}
        assert client.post(LINES, content="", headers=headers).status_code == 200

    def test_a_node_whose_hash_is_gone_is_not_paired(self, client, session, node):
        session.scalars(select(Node)).one().token_sha256 = None
        session.commit()

        assert node.post(client).status_code == 401
        assert not node_lines.any_paired(session)

    def test_a_token_just_handed_out_pairs_on_first_use(self, client, session, bench):
        """The node can post before the app has heard that provisioning
        worked. That post is let in, and is what writes the node down."""
        board = FakeNode()
        board.token = "fresh-token-0123456789abc"
        registry.expect(board.mac, node_lines.hash_token(board.token), kind="counter-node")

        assert board.post(client).status_code == 200
        row = session.scalars(select(Node)).one()
        assert (row.mac, row.paired, row.fw) == (board.mac, True, "0.5.0")
        assert registry.pending(board.mac) is None

    def test_more_than_a_node_sends_is_refused(self, client, node):
        response = node.post(client, "x" * (node_lines.MAX_BODY + 1))
        assert response.status_code == 413


class TestTheOlderEndpoints:
    """`/api/sensors/*` and the bridge's heartbeat: open until anything is
    paired, then a paired bridge's token and nothing else. A node being
    paired is what closes them; what opens them again is in
    `tests/test_bridges.py`."""

    POSTS = [
        ("/api/sensors/scale", {"type": "tare"}, 201),
        ("/api/sensors/scale/live", {"state": "scanning"}, 200),
        ("/api/sensors/tag", {"present": False}, 200),
        ("/api/nodes/bridge", {"port": None, "node": "counter-node", "open": False}, 200),
    ]

    @pytest.mark.parametrize("url,body,ok", POSTS)
    def test_with_no_node_paired_they_are_as_they_were(self, client, bench, url, body, ok):
        assert client.post(url, json=body).status_code == ok

    @pytest.mark.parametrize("url,body,ok", POSTS)
    def test_once_paired_a_stranger_is_turned_away(self, client, node, url, body, ok):
        assert client.post(url, json=body).status_code == 401
        wrong = {"X-Node-Token": "another-token-0123456789"}
        assert client.post(url, json=body, headers=wrong).status_code == 401

    @pytest.mark.parametrize("url,body,ok", POSTS)
    def test_a_nodes_own_token_is_not_a_bridges(self, client, node, url, body, ok):
        """A node posts its lines to `/api/nodes/lines`. Its token there is
        tied to its address; here nothing would tie it to anything."""
        headers = {"X-Node-Token": node.token, "X-Node-Mac": node.mac}
        assert client.post(url, json=body, headers=headers).status_code == 401

    @pytest.mark.parametrize("url,body,ok", POSTS)
    @pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
    def test_this_machine_is_trusted_no_more_than_any_other(self, node, url, body, ok, host):
        with TestClient(app, client=(host, 50123)) as local:
            assert local.post(url, json=body).status_code == 401

    @pytest.mark.parametrize("url,body,ok", POSTS)
    @pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
    def test_this_machine_with_nothing_paired_is_as_it_was(self, bench, url, body, ok, host):
        with TestClient(app, client=(host, 50123)) as local:
            assert local.post(url, json=body).status_code == ok

    def test_reading_the_latest_weight_is_not_a_post(self, client, node):
        assert client.get("/api/sensors/scale/latest").status_code == 200

    @pytest.mark.parametrize(
        "host,local",
        [("127.0.0.1", True), ("127.8.8.8", True), ("::1", True), ("localhost", True),
         ("192.168.50.9", False), ("testclient", False), ("", False), (None, False)],
    )
    def test_what_counts_as_this_machine(self, host, local):
        from app import lan

        assert lan.is_loopback(host) is local


class TestEachLine:
    def test_a_weight_and_a_tare_are_written_down(self, client, session, node):
        response = node.post(
            client,
            '{"type":"weight","g":518.0,"stable":true,"ts":123456}',
            '{"type":"tare","ts":123460}',
        )

        assert response.status_code == 200
        weight, tare = session.scalars(select(ScaleEvent).order_by(ScaleEvent.id)).all()
        assert (weight.kind, weight.grams, weight.stable, weight.device_ts_ms) == (
            "weight", 518.0, True, 123456,
        )
        assert weight.device == "counter-node"
        assert (tare.kind, tare.grams) == ("tare", None)

    def test_a_live_reading_goes_to_the_hub_and_is_not_kept(self, client, session, node):
        node.post(client, '{"type":"live","g":412.5,"stable":false,"ts":1}')

        live = scale_live.hub.live()
        assert (live.link, live.g) == (scale_live.LIVE, 412.5)
        assert session.scalars(select(ScaleEvent)).all() == []

    def test_commands_come_back_from_the_queue_the_bridge_drains(self, client, node):
        node.post(client, '{"type":"live","g":10.0,"stable":true}')
        scale_live.hub.send("tare")

        assert "tare" in node.post(client).json()["commands"]
        assert node.post(client).json()["commands"] == []

    def test_the_scale_link_state_reaches_the_hub(self, client, node):
        node.post(client, '{"type":"status","state":"connecting"}')
        assert scale_live.hub.live().link == scale_live.CONNECTING

    def test_a_heartbeat_alone_says_the_node_is_there(self, client, node):
        assert scale_live.hub.live().link == scale_live.OFFLINE
        node.post(client)
        assert scale_live.hub.live().link == scale_live.ASLEEP

    def test_a_tag_arrives_and_leaves(self, client, node):
        node.post(client, '{"type":"tag","uid":"04A1B2C3","ts":5}')
        assert [t.uid for t in jar_ident.reader.all()] == ["04a1b2c3"]

        node.post(client, '{"type":"tag_gone","uid":"04a1b2c3"}')
        assert jar_ident.reader.all() == []

        node.post(client, '{"type":"tag","uid":"04a1b2c3"}', '{"type":"nfc","state":"absent"}')
        assert jar_ident.reader.all() == []

    def test_what_the_node_says_of_its_tag_reader_is_remembered_and_shown(self, client, node):
        """A reader come unplugged and a tag that is not there look the same
        from the app unless it keeps the reader's own word."""
        node.post(client)
        assert "nothing said yet" in client.get("/settings/node?part=status&have=x").text

        node.post(client, '{"type":"nfc","state":"absent","ts":3}')
        assert node_lines.registry.get(node.mac).reader == "absent"
        assert "not answering the node" in client.get("/settings/node?part=status&have=x").text
        assert "Unplug the counter node" in client.get("/settings/node?part=status&have=x").text
        assert client.get("/api/station/state").json()["reader_down"] is True

        node.post(client, '{"type":"nfc","state":"ready","fw":"1.6","ts":4}')
        assert "no tag held to it" in client.get("/settings/node?part=status&have=x").text
        assert client.get("/api/station/state").json()["reader_down"] is False

        node.post(client, '{"type":"tag","uid":"04a1b2c3","ts":5}')
        live = node_lines.registry.get(node.mac)
        assert live.reader == "ready" and live.tag_at is not None
        assert "a tag was last on it" in client.get("/settings/node?part=status&have=x").text

    def test_a_reader_that_needed_help_is_shown_and_logged_as_a_warning(self, client, node, caplog):
        """docs/feed-flow.md, A6: a jar on the scale and no tag read, the
        reader set up again, and a tag read straight after: it HAD gone deaf.
        The log keeps it, as a warning, once per change and not every minute."""
        health = '"up_s":144000,"rounds":530000,"reinits":%d,"nudges":%d,"cures":%d,"stalls":0,"lost":0'
        with caplog.at_level("INFO", logger="zakvaska.nodes"):
            node.post(client, '{"type":"nfc","state":"ready",%s,"ts":1}' % (health % (13, 0, 0)))
            node.post(client, '{"type":"nfc","state":"ready",%s,"ts":2}' % (health % (14, 0, 0)))
            node.post(client, '{"type":"nfc","state":"ready",%s,"ts":3}' % (health % (15, 1, 1)))
            node.post(client, '{"type":"nfc","state":"deaf",%s,"ts":4}' % (health % (15, 1, 1)))
            assert "stopped hearing tags" in client.get("/settings/node?part=status&have=x").text
        records = [r for r in caplog.records if r.name == "zakvaska.nodes"]
        assert len(records) == 3
        assert [r.levelname for r in records] == ["INFO", "WARNING", "WARNING"]
        assert "ready (node up 40.0 h" in records[1].getMessage() and "cures 1" in records[1].getMessage()

    def test_an_ack_is_passed_to_whoever_is_listening(self, client, node):
        heard = []
        scale_live.hub.on_ack(lambda op, ok: heard.append((op, ok)))

        node.post(client, '{"type":"ack","op":"4444","ok":true}', '{"type":"ack","op":"4440","ok":false}')

        assert heard == [("4444", True), ("4440", False)]

    def test_a_food_chosen_on_the_scale_is_a_tap(self, client, session, node, monkeypatch):
        ingredients.create(session, name="Whole rye", role="flour")
        session.commit()
        taps: list = []
        feeding(monkeypatch, taps)

        node.post(client, '{"type":"food","name":"whole rye"}')

        assert taps == [("Whole rye", "scale")]

    def test_what_the_node_says_of_itself_is_kept_live(self, client, node):
        node.post(
            client,
            '{"type":"status","state":"wifi_up","ip":"192.168.50.23"}',
            '{"type":"status","state":"route","route":"usb"}',
        )

        live = registry.get(node.mac)
        assert (live.state, live.route) == ("wifi_up", "usb")
        # Its next post arrived over Wi-Fi, whatever it said before.
        node.post(client)
        assert registry.get(node.mac).route == "wifi"

    def test_live_state_from_the_headers_and_the_request(self, client, session, node):
        node.fw, node.slot, node.pending = "0.5.1", "ota_1", True
        node.post(client)

        live = registry.online(node.mac)
        assert (live.fw, live.chip, live.slot, live.pending) == ("0.5.1", "esp32s3", "ota_1", True)
        assert live.ip == "testclient" and live.posts == 1
        session.expire_all()
        row = session.scalars(select(Node)).one()
        assert (row.fw, row.last_ip) == ("0.5.1", "testclient")

    def test_lines_that_make_no_sense_are_stepped_over(self, client, session, node):
        response = node.post(
            client,
            "ESP-ROM:esp32s3-20210327",
            '{"type":"weight","g":"heavy"}',
            '{"type":"live","g":99999999}',
            '{"type":"tag","uid":"zz"}',
            '{"type":"mystery","x":1}',
            '{"re":"hello","ok":true}',
            '{"type":"wei',
            "[1,2,3]",
            '{"type":"weight","g":7.0}',
        )

        assert response.status_code == 200
        assert [e.grams for e in session.scalars(select(ScaleEvent))] == [7.0]


class TestAnUpdateKeepsTheReadersBuild:
    """A C6 with the I2C PN532 board runs its own build. An update must
    never send it the UART build, which cannot see that reader."""

    @pytest.fixture
    def c6(self, bench, session, tmp_path):
        bench.carry(fake_node.make_bundle(tmp_path, "0.6.1", chip="esp32c6"))
        bench.carry(fake_node.make_bundle(tmp_path, "0.6.1", chip="esp32c6_i2c"))
        board = FakeNode(chip="esp32c6", fw="0.6.0")
        fake_node.pair(session, board)
        return board

    def test_an_i2c_reader_gets_the_i2c_build(self, client, session, c6):
        c6.post(client, '{"type":"nfc","state":"ready","transport":"i2c"}')
        assert nodes.request_update(session) == "wifi"
        assert c6.post(client).json()["ota"]["url"] == "/api/nodes/firmware/esp32c6_i2c.bin"

    def test_a_uart_reader_gets_the_plain_build(self, client, session, c6):
        c6.post(client, '{"type":"nfc","state":"ready","transport":"uart"}')
        nodes.request_update(session)
        assert c6.post(client).json()["ota"]["url"] == "/api/nodes/firmware/esp32c6.bin"

    def test_nothing_is_sent_before_the_node_says_which(self, client, session, c6):
        c6.post(client)
        with pytest.raises(nodes.NodeError, match="which tag reader"):
            nodes.request_update(session)
        assert nodes.panel(session).newer is None

    def test_the_variant_is_served(self, client, session, c6):
        c6.post(client, '{"type":"nfc","state":"absent","transport":"i2c"}')
        assert nodes.panel(session).newer == "0.6.1"


class TestAnUpdateOverWifi:
    @pytest.fixture
    def newer(self, bench, tmp_path):
        return bench.carry(fake_node.make_bundle(tmp_path, "0.5.1"))

    def test_nothing_is_offered_until_someone_asks(self, client, node, newer):
        assert "ota" not in node.post(client).json()

    def test_asked_for_it_rides_on_the_answer_until_the_node_starts(
        self, client, session, node, newer
    ):
        node.post(client)
        assert nodes.request_update(session) == "wifi"

        offered = node.post(client).json()["ota"]
        assert offered == {
            "url": "/api/nodes/firmware/esp32s3.bin", "version": "0.5.1",
            "size": newer.app_size, "sha256": newer.app_sha256,
        }
        # Still there if that answer was lost on the way...
        assert "ota" in node.post(client).json()
        # ...and gone once the node says it has begun.
        assert "ota" not in node.post(client, '{"type":"status","state":"ota_start"}').json()
        assert registry.get(node.mac).offer.state == node_lines.STARTED

    def test_it_is_done_when_the_node_reports_the_new_version(self, client, session, node, newer):
        node.post(client)
        nodes.request_update(session)
        node.post(client, '{"type":"status","state":"ota_start"}')

        node.fw = "0.5.1"
        assert "ota" not in node.post(client).json()
        assert registry.get(node.mac).offer.state == node_lines.DONE
        assert nodes.panel(session).newer is None

    @pytest.mark.parametrize(
        "line,error",
        [('{"type":"status","state":"ota_failed","error":"sha256"}', "sha256"),
         ('{"type":"status","state":"rollback"}', "rollback")],
    )
    def test_it_stops_when_the_node_says_it_failed(self, client, session, node, newer, line, error):
        node.post(client)
        nodes.request_update(session)

        assert "ota" not in node.post(client, line).json()
        offer = registry.get(node.mac).offer
        assert (offer.state, offer.error) == (node_lines.FAILED, error)
        assert "ota" not in node.post(client).json()

    def test_it_is_given_up_on_after_a_long_silence(self, client, session, node, newer, monkeypatch):
        node.post(client)
        nodes.request_update(session)
        node.post(client, '{"type":"status","state":"ota_start"}')
        monkeypatch.setattr(node_lines, "OTA_GIVE_UP_S", -1.0)

        node.post(client)
        assert registry.get(node.mac).offer.error == "no word"

    def test_the_node_fetches_the_image_with_its_token(self, client, node, newer):
        response = client.get("/api/nodes/firmware/esp32s3.bin", headers=node.headers())

        assert response.status_code == 200
        assert response.content == newer.app_path.read_bytes()
        assert response.headers["x-firmware-version"] == "0.5.1"

    def test_no_bundle_for_that_chip_is_a_404(self, client, node, newer):
        assert client.get("/api/nodes/firmware/esp32c5.bin", headers=node.headers()).status_code == 404
        assert client.get("/api/nodes/firmware/..%2Fsecret.bin", headers=node.headers()).status_code == 404

    def test_already_on_the_newest_is_said_not_done(self, client, session, node, newer):
        node.fw = "0.5.1"
        node.post(client)

        with pytest.raises(nodes.NodeError, match="already on the newest"):
            nodes.request_update(session)

    def test_a_node_nobody_can_reach_cannot_be_updated(self, session, node, newer):
        with pytest.raises(nodes.NodeError, match="not on Wi-Fi and not plugged in"):
            nodes.request_update(session)


class TestNotDuringAFeed:
    @pytest.fixture
    def newer(self, bench, tmp_path):
        return bench.carry(fake_node.make_bundle(tmp_path, "0.5.1"))

    def test_asking_is_refused_in_plain_words(self, client, session, node, newer, monkeypatch):
        node.post(client)
        feeding(monkeypatch)

        with pytest.raises(nodes.NodeError, match="A feed is being weighed out"):
            nodes.request_update(session)
        assert registry.get(node.mac).offer is None

    def test_an_update_already_asked_for_waits_for_the_feed(
        self, client, session, node, newer, monkeypatch
    ):
        node.post(client)
        nodes.request_update(session)
        feeding(monkeypatch)

        assert "ota" not in node.post(client).json()
        assert client.get(
            "/api/nodes/firmware/esp32s3.bin", headers=node.headers()
        ).status_code == 409

        monkeypatch.setattr(station, "current", lambda: None)
        assert "ota" in node.post(client).json()

    def test_a_feed_that_was_saved_is_not_in_progress(self, monkeypatch):
        monkeypatch.setattr(station, "current", lambda: SimpleNamespace(feeding_id=7))
        assert not node_lines.feeding_in_progress()


class TestBackup:
    def test_an_export_carries_the_node_but_not_its_hash(self, session, node, tmp_path):
        hashed = node_lines.hash_token(node.token)
        path = tmp_path / "export.zip"
        backup.write_export(path, session)

        with zipfile.ZipFile(path) as archive:
            whole = b"".join(archive.read(name) for name in archive.namelist())
            rows = json.loads(archive.read("json/node.json"))
        assert hashed.encode() not in whole
        assert node.token.encode() not in whole
        assert [(row["mac"], row["token_sha256"]) for row in rows] == [(node.mac, None)]

    def test_restoring_here_keeps_the_pairing(self, client, session, node, tmp_path):
        path = tmp_path / "export.zip"
        backup.write_export(path, session)

        backup.restore(session, path, keep_copy=False)

        session.expire_all()
        assert session.scalars(select(Node)).one().token_sha256 == node_lines.hash_token(node.token)
        assert node.post(client).status_code == 200

    def test_a_node_the_export_never_knew_stays_paired(self, client, session, bench, tmp_path):
        path = tmp_path / "export.zip"
        backup.write_export(path, session)
        board = FakeNode()
        fake_node.pair(session, board)

        backup.restore(session, path, keep_copy=False)

        assert board.post(client).status_code == 200

    def test_restored_elsewhere_the_node_has_to_be_connected_again(
        self, client, session, node, tmp_path
    ):
        path = tmp_path / "export.zip"
        backup.write_export(path, session)
        session.execute(Node.__table__.delete())
        session.commit()

        backup.restore(session, path, keep_copy=False)

        session.expire_all()
        row = session.scalars(select(Node)).one()
        assert (row.mac, row.paired) == (node.mac, False)
        assert node.post(client).status_code == 401
