"""A bridge is paired like a node: its token, and the four endpoints it opens.

Every token here is made by the app for the test and is gone with it; the
node is `tests/fake_node.py`'s. Nothing touches a serial port or the network.
"""

from __future__ import annotations

import json
import zipfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.main import app
from app.models import Node
from app.services import backup, bridges, node_bridge, node_lines
from tests import fake_node
from tests.fake_node import FakeNode

POSTS = [
    ("/api/sensors/scale", {"type": "tare"}, 201),
    ("/api/sensors/scale/live", {"state": "scanning"}, 200),
    ("/api/sensors/tag", {"present": False}, 200),
    ("/api/nodes/bridge", {"port": "/dev/cu.usbmodem-fake1", "node": "counter-node", "open": True}, 200),
]
HX = {"HX-Request": "true"}


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def bench(monkeypatch):
    node_bridge.ports.clear()
    return fake_node.setup(monkeypatch)[0]


@pytest.fixture
def clock(bench, monkeypatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(bridges.watch, "_clock", clock)
    return clock


@pytest.fixture
def bridge(bench, session) -> str:
    """A paired bridge's token."""
    return bridges.pair(session, "kitchen")[1]


@pytest.fixture
def node(bench, session) -> FakeNode:
    board = FakeNode()
    fake_node.pair(session, board)
    return board


@pytest.fixture
def local(bench):
    """The bridge on this computer: a client whose address is loopback."""
    with TestClient(app, client=("127.0.0.1", 50123)) as c:
        yield c


def auth(token: str) -> dict:
    return {"X-Node-Token": token}


class TestNoTrustForLookingLocal:
    @pytest.mark.parametrize("url,body,ok", POSTS)
    def test_before_anything_is_paired_this_machine_is_let_in(self, local, url, body, ok):
        assert local.post(url, json=body).status_code == ok

    @pytest.mark.parametrize("url,body,ok", POSTS)
    def test_once_a_node_is_paired_this_machine_is_turned_away(self, local, node, url, body, ok):
        assert local.post(url, json=body).status_code == 401

    @pytest.mark.parametrize("url,body,ok", POSTS)
    def test_a_bridge_alone_being_paired_closes_them_too(self, local, bridge, url, body, ok):
        assert local.post(url, json=body).status_code == 401

    def test_a_refused_heartbeat_is_not_taken_for_a_bridge_on_the_port(self, local, node):
        url, body, _ = POSTS[3]
        local.post(url, json=body)
        assert node_bridge.ports.bridge(body["port"]) is None

    def test_a_refused_weight_is_not_written_down(self, local, client, node):
        local.post("/api/sensors/scale", json={"type": "weight", "g": 518.0})
        assert client.get("/api/sensors/scale/latest").json()["latest"] is None


class TestABridgesToken:
    @pytest.mark.parametrize("url,body,ok", POSTS)
    def test_it_is_let_in_on_all_four(self, local, client, node, bridge, url, body, ok):
        assert local.post(url, json=body, headers=auth(bridge)).status_code == ok
        # And from another computer just the same.
        assert client.post(url, json=body, headers=auth(bridge)).status_code == ok

    @pytest.mark.parametrize("url,body,ok", POSTS)
    def test_a_nodes_token_is_not_a_bridges(self, local, node, bridge, url, body, ok):
        headers = {"X-Node-Token": node.token, "X-Node-Mac": node.mac}
        assert local.post(url, json=body, headers=headers).status_code == 401

    @pytest.mark.parametrize("said_from", [None, fake_node.MAC, "bridge:kitchen"])
    def test_a_bridges_token_is_not_a_nodes(self, client, node, bridge, said_from):
        headers = auth(bridge) | ({"X-Node-Mac": said_from} if said_from else {})
        assert client.post("/api/nodes/lines", content="", headers=headers).status_code == 401
        assert client.get("/api/nodes/health", headers=headers).status_code == 401
        assert client.get("/api/nodes/firmware/esp32s3.bin", headers=headers).status_code == 401

    @pytest.mark.parametrize("token", ["", "short", "another-token-0123456789", "x" * 200])
    def test_any_other_token_is_turned_away(self, local, bridge, token):
        assert local.post("/api/sensors/tag", json={"present": False},
                          headers=auth(token)).status_code == 401

    def test_only_the_hash_is_kept(self, session, bridge):
        row = session.scalars(select(Node)).one()

        assert (row.kind, row.mac) == ("bridge", "bridge:kitchen")
        assert row.token_sha256 == node_lines.hash_token(bridge)
        assert bridge not in json.dumps(
            {c.name: str(getattr(row, c.name)) for c in Node.__table__.columns}
        )

    def test_unpairing_revokes_it(self, local, session, node, bridge):
        row = bridges.paired(session)[0]
        assert local.post("/api/sensors/tag", json={"present": False},
                          headers=auth(bridge)).status_code == 200

        bridges.unpair(session, row.id)

        assert local.post("/api/sensors/tag", json={"present": False},
                          headers=auth(bridge)).status_code == 401
        # Kept, as a node that has to be connected again is kept.
        session.expire_all()
        assert session.get(Node, row.id).paired is False

    def test_unpairing_the_last_thing_opens_them_again(self, local, session, bridge):
        bridges.unpair(session, bridges.paired(session)[0].id)
        assert local.post("/api/sensors/tag", json={"present": False}).status_code == 200

    def test_pairing_the_same_name_again_after_unpairing_makes_a_new_token(
        self, local, session, node, bridge
    ):
        bridges.unpair(session, bridges.paired(session)[0].id)
        again = bridges.pair(session, "kitchen")[1]

        assert again != bridge and session.scalars(select(Node).where(Node.kind == "bridge")).one()
        assert local.post("/api/sensors/tag", json={"present": False},
                          headers=auth(bridge)).status_code == 401
        assert local.post("/api/sensors/tag", json={"present": False},
                          headers=auth(again)).status_code == 200

    def test_unpair_is_for_bridges_only(self, client, session, node):
        row = session.scalars(select(Node)).one()

        assert bridges.unpair(session, row.id) is None
        client.post(f"/settings/node/bridges/{row.id}/unpair")

        assert node.post(client).status_code == 200


class TestNames:
    @pytest.mark.parametrize(
        "typed,kept",
        [("", "bridge"), ("  ", "bridge"), ("Kitchen", "kitchen"), ("pi 4", "pi-4"),
         ("my_mac", "my-mac"), ("abcdefghij", "abcdefghij"), ("7", "7")],
    )
    def test_what_is_taken(self, typed, kept):
        assert bridges.clean_name(typed) == kept
        assert len(bridges.key_of(kept)) <= Node.__table__.c.mac.type.length
        # Whatever the name, the key is never read as a Wi-Fi address.
        assert node_lines.clean_mac(bridges.key_of(kept)) is None

    @pytest.mark.parametrize(
        "typed", ["abcdefghijk", "-mac", "mac-", "ten-chars-", "a:b", "aa:bb:cc:dd", "кухня", "a/b", "a'b"]
    )
    def test_what_is_not(self, typed):
        with pytest.raises(bridges.BridgeError):
            bridges.clean_name(typed)

    def test_a_name_in_use_is_refused_and_the_first_bridge_keeps_working(
        self, local, session, bridge
    ):
        with pytest.raises(bridges.BridgeError, match="already a bridge called kitchen"):
            bridges.pair(session, "Kitchen")

        assert local.post("/api/sensors/tag", json={"present": False},
                          headers=auth(bridge)).status_code == 200

    def test_two_bridges_each_with_a_token_of_its_own(self, local, session, bridge):
        other = bridges.pair(session, "pi")[1]

        assert other != bridge
        for token in (bridge, other):
            assert local.post("/api/sensors/tag", json={"present": False},
                              headers=auth(token)).status_code == 200
        assert [bridges.name_of(row) for row in bridges.paired(session)] == ["kitchen", "pi"]


class TestTheCard:
    def card(self, client) -> str:
        return client.get("/settings/node").text

    def token_of(self, session, name: str = "bridge") -> str:
        session.expire_all()
        return session.scalars(select(Node).where(Node.mac == f"bridge:{name}")).one().token_sha256

    def test_pair_a_bridge_is_on_the_card(self, client, bench):
        card = self.card(client)

        assert 'id="node-bridges"' in card and ">Pair a bridge</button>" in card
        assert 'action="/settings/node/bridges"' in card
        assert "Unpair</button>" not in card

    def test_the_token_is_shown_once_with_what_to_do_with_it(self, client, session, bench):
        response = client.post("/settings/node/bridges", data={"name": "Kitchen"}, headers=HX)

        page = response.text
        shown = page.split("<code>")[2].split("</code>")[0]
        assert node_lines.hash_token(shown) == self.token_of(session, "kitchen")
        assert "Bridge kitchen is paired." in page and "shown this once" in page
        assert "./install_agent.sh" in page and "~/.config/zakvaska/bridge-token" in page
        assert "chmod 600" in page
        assert response.headers["cache-control"] == "no-store"

        # Never again: not on the card, not on its status line, not on the page.
        for url in ("/settings/node", "/settings/node?part=status", "/settings"):
            again = client.get(url).text
            assert shown not in again and self.token_of(session, "kitchen") not in again
        assert "kitchen" in self.card(client)

    def test_the_token_is_never_in_a_log(self, client, session, bench, caplog):
        with caplog.at_level("DEBUG"):
            page = client.post("/settings/node/bridges", data={"name": "pi"}, headers=HX).text
        shown = page.split("<code>")[2].split("</code>")[0]

        assert node_lines.hash_token(shown) == self.token_of(session, "pi")
        assert shown not in caplog.text

    def test_without_scripting_it_is_a_page_and_not_a_redirect(self, client, session, bench):
        response = client.post("/settings/node/bridges", data={}, follow_redirects=False)

        assert response.status_code == 200
        assert "<html" in response.text and "Bridge bridge is paired." in response.text
        shown = response.text.split("shown this once")[1].split("<code>")[1].split("</code>")[0]
        assert node_lines.hash_token(shown) == self.token_of(session)

    def test_a_name_that_will_not_do_is_said(self, client, session, bench):
        page = client.post("/settings/node/bridges", data={"name": "a:b"}, headers=HX).text

        assert "Not paired:" in page and "up to ten letters" in page
        assert session.scalars(select(Node)).first() is None

    def test_paired_bridges_are_listed_with_when_they_were_heard(
        self, client, local, session, bridge, clock
    ):
        assert "Not heard from since Zakvaska started." in self.card(client)

        local.post("/api/sensors/tag", json={"present": False}, headers=auth(bridge))
        card = self.card(client)
        assert "<strong>kitchen</strong>" in card
        assert "Heard from just now, at 127.0.0.1." in card

        clock.t += bridges.FRESH_S + 1
        assert "Last heard " in self.card(client)

    def test_unpair_takes_it_off_the_list_and_stops_its_token(self, client, local, session, bridge):
        row = bridges.paired(session)[0]
        assert f'action="/settings/node/bridges/{row.id}/unpair"' in self.card(client)

        card = client.post(f"/settings/node/bridges/{row.id}/unpair", headers=HX).text

        assert "<strong>kitchen</strong>" not in card and "Unpair</button>" not in card
        fake_node.pair(session, FakeNode())
        assert local.post("/api/sensors/tag", json={"present": False},
                          headers=auth(bridge)).status_code == 401

    def test_unpair_without_scripting_comes_back_to_the_page(self, client, session, bridge):
        row = bridges.paired(session)[0]
        response = client.post(f"/settings/node/bridges/{row.id}/unpair", follow_redirects=False)
        assert (response.status_code, response.headers["location"]) == (303, "/settings/connections#node")


class TestTheBridgeThatWasAlreadyRunning:
    """The first node is paired, and the bridge on this computer, which has
    no token, starts being turned away. The card has to say so."""

    NEEDS = "The bridge on this computer needs pairing too."

    def status(self, client) -> str:
        return client.get("/settings/node?part=status").text

    def test_nothing_is_said_while_nothing_is_turned_away(self, client, local, bench, session):
        local.post("/api/sensors/scale/live", json={"g": 412.0, "stable": True})
        assert "needs pairing" not in self.status(client)

        fake_node.pair(session, FakeNode())
        assert "needs pairing" not in self.status(client)

    @pytest.mark.parametrize("url,body,ok", POSTS)
    def test_the_card_says_so_as_soon_as_it_is_turned_away(self, client, local, bench, session, url, body, ok):
        assert local.post(url, json=body).status_code == ok
        fake_node.pair(session, FakeNode())

        assert local.post(url, json=body).status_code == 401

        status = self.status(client)
        assert self.NEEDS in status and 'href="#node-bridges"' in status
        assert self.NEEDS in client.get("/settings/node").text

    def test_it_stays_said_between_the_bridges_once_a_minute_tries(self, client, local, node, clock):
        local.post("/api/nodes/bridge", json=POSTS[3][1])

        clock.t += 119
        assert self.NEEDS in self.status(client)

        clock.t += bridges.RECENT_S
        assert "needs pairing" not in self.status(client)

    def test_pairing_the_bridge_and_its_first_post_clear_it(self, client, local, session, node):
        local.post("/api/sensors/scale/live", json={"g": 412.0, "stable": True})
        token = bridges.pair(session, "this-mac")[1]
        assert self.NEEDS in self.status(client)  # paired here, but not yet holding its token

        assert local.post("/api/sensors/scale/live", json={"g": 412.0, "stable": True},
                          headers=auth(token)).status_code == 200

        assert "needs pairing" not in self.status(client)

    def test_a_bridge_on_another_computer_is_said_by_its_address(self, client, node):
        with TestClient(app, client=("192.168.50.77", 50123)) as elsewhere:
            elsewhere.post("/api/sensors/tag", json={"present": False})

        status = self.status(client)
        assert "A bridge at 192.168.50.77 needs pairing too." in status
        assert self.NEEDS not in status

    def test_this_computers_bridge_is_the_one_said_when_there_are_both(self, client, local, node):
        local.post("/api/sensors/tag", json={"present": False})
        with TestClient(app, client=("192.168.50.77", 50123)) as elsewhere:
            elsewhere.post("/api/sensors/tag", json={"present": False})

        assert self.NEEDS in self.status(client)

    def test_a_bridge_whose_token_was_unpaired_is_said_too(self, client, local, session, node, bridge):
        bridges.unpair(session, bridges.paired(session)[0].id)

        local.post("/api/sensors/tag", json={"present": False}, headers=auth(bridge))

        assert self.NEEDS in self.status(client)

    def test_unpairing_everything_takes_the_notice_away(self, client, local, session, bridge):
        local.post("/api/sensors/tag", json={"present": False})
        assert self.NEEDS in self.status(client)

        bridges.unpair(session, bridges.paired(session)[0].id)

        assert "needs pairing" not in self.status(client)

    def test_only_so_many_senders_are_remembered(self, bench):
        for n in range(bridges.MAX_REFUSED * 3):
            bridges.watch.refused(f"192.168.50.{n}")
        assert len(bridges.watch._refused) == bridges.MAX_REFUSED
        assert bridges.watch.turned_away().ip == f"192.168.50.{bridges.MAX_REFUSED * 3 - 1}"


class TestBackup:
    def test_an_export_carries_the_bridge_but_not_its_hash(self, session, node, bridge, tmp_path):
        path = tmp_path / "export.zip"
        backup.write_export(path, session)

        with zipfile.ZipFile(path) as archive:
            whole = b"".join(archive.read(name) for name in archive.namelist())
            rows = json.loads(archive.read("json/node.json"))
        for token in (bridge, node.token):
            assert token.encode() not in whole
            assert node_lines.hash_token(token).encode() not in whole
        assert sorted((row["kind"], row["mac"], row["token_sha256"]) for row in rows) == [
            ("bridge", "bridge:kitchen", None), ("counter-node", node.mac, None),
        ]

    def test_restoring_here_keeps_the_bridge_paired(self, local, session, node, bridge, tmp_path):
        path = tmp_path / "export.zip"
        backup.write_export(path, session)

        backup.restore(session, path, keep_copy=False)

        assert local.post("/api/sensors/tag", json={"present": False},
                          headers=auth(bridge)).status_code == 200

    def test_restored_elsewhere_the_bridge_has_to_be_paired_again(
        self, local, session, bridge, tmp_path
    ):
        path = tmp_path / "export.zip"
        backup.write_export(path, session)
        session.execute(Node.__table__.delete())
        session.commit()

        backup.restore(session, path, keep_copy=False)

        session.expire_all()
        row = session.scalars(select(Node)).one()
        assert (row.mac, row.paired) == ("bridge:kitchen", False)
        assert bridges.paired(session) == []
        # Nothing is paired there, so the endpoints are open as on a new install.
        assert local.post("/api/sensors/tag", json={"present": False}).status_code == 200
