"""Connecting a node, start to finish, against a node that is not there.

`tests/fake_node.py` is the board, the USB cable, the firmware bundle and
esptool, and a made-up computer with a Keychain. The job runs in line, so
each test reads top to bottom. Nothing here opens a serial port or runs a
system tool, and every network name and password is invented.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import lan
from app.models import Node
from app.services import node_lines, nodes, settings_store, station
from app.services.node_lines import registry
from tests import fake_node
from tests.fake_node import CAFE, HOME, HOME_5G, HOME_PSK, OPEN, PORT, FakeNode


@pytest.fixture
def kit(monkeypatch):
    return fake_node.setup(monkeypatch)


@pytest.fixture
def bench(kit):
    return kit[0]


@pytest.fixture
def tools(kit):
    return kit[1]


@pytest.fixture
def board(bench) -> FakeNode:
    node = bench.plug(FakeNode())
    bench.on_sleep = fake_node.heartbeat(node)
    return node


def sent(node: FakeNode, name: str) -> list[dict]:
    return [cmd for cmd in node.heard if cmd.get("cmd") == name]


def the_row(session) -> Node | None:
    session.expire_all()
    return session.scalars(select(Node)).first()


class TestConnecting:
    def test_one_press_from_usb_to_online(self, session, board, bench, tools):
        nodes.connect()

        job = nodes.job()
        assert (job.running, job.error, job.ask) == (False, None, None)
        assert job.done == "Online at 192.168.50.23."
        (provision,) = sent(board, "provision")
        # The 2.4 GHz network this computer knows, not the stronger 5 GHz
        # one, and its password from the Keychain.
        assert (provision["ssid"], provision["psk"]) == (HOME, HOME_PSK)
        assert provision["server_url"] == "http://bakery-mac.local:8421"
        assert provision["server_id"] == lan.server_id(session)
        assert provision["token"] == board.token and len(board.token) >= 32

        row = the_row(session)
        assert (row.kind, row.mac, row.fw, row.chip) == ("counter-node", board.mac, "0.5.0", "esp32s3")
        assert row.token_sha256 == node_lines.hash_token(board.token)
        assert (row.last_ip, row.server_url) == ("192.168.50.23", "http://bakery-mac.local:8421")
        assert row.paired_at is not None
        assert all(link.closed for link in bench.links)
        assert tools.asked("security") == 1

    def test_hello_comes_before_anything_else(self, board):
        nodes.connect()
        assert [cmd["cmd"] for cmd in board.heard] == ["hello", "scan", "provision"]

    def test_an_open_network_needs_no_password_and_no_keychain(self, board, tools):
        tools.known = [OPEN]

        nodes.connect()

        (provision,) = sent(board, "provision")
        assert (provision["ssid"], provision["psk"]) == (OPEN, "")
        assert tools.asked("security") == 0 and nodes.job().done

    def test_nothing_known_in_range_asks_which_network(self, session, board, tools):
        tools.known = ["Granary Guest"]

        nodes.connect()

        job = nodes.job()
        assert not job.running and job.done is None and job.error is None
        assert "cannot see a network this computer knows" in job.ask
        assert [s.ssid for s in job.networks] == [HOME_5G, HOME, CAFE, OPEN]
        assert job.chosen is None
        assert sent(board, "provision") == [] and the_row(session) is None

        # The form's answer: a network and its password, typed.
        nodes.connect(ssid=CAFE, psk="flat-white-99")

        assert nodes.job().done == "Online at 192.168.50.23."
        assert sent(board, "provision")[0]["ssid"] == CAFE
        assert len(sent(board, "scan")) == 1, "the list on the form is the one already scanned"

    def test_a_keychain_that_says_no_asks_for_the_password(self, session, board, tools):
        tools.keychain = {}

        nodes.connect()

        job = nodes.job()
        assert job.ask == f"Type the password for {HOME}."
        assert job.chosen == HOME and the_row(session) is None

        nodes.connect(ssid=HOME, psk=HOME_PSK)
        assert nodes.job().done and the_row(session).paired

    def test_choosing_by_hand_shows_the_list_with_the_best_picked(self, board):
        nodes.connect(choose=True)

        job = nodes.job()
        assert job.ask == "Choose the network for the board."
        assert job.chosen == HOME and sent(board, "provision") == []

    def test_a_wrong_password_says_so_and_changes_nothing(self, session, board, tools):
        tools.keychain = {HOME: "not-the-password"}

        nodes.connect()

        job = nodes.job()
        assert job.ask == f"That password was not right for {HOME}. Type it again."
        assert job.chosen == HOME and job.done is None
        assert the_row(session) is None and board.token is None
        assert registry.pending(board.mac) is None

    def test_a_network_that_has_gone_asks_for_another(self, board):
        nodes.connect(choose=True)
        board.air = [n for n in board.air if n["ssid"] != HOME]

        nodes.connect(ssid=HOME, psk=HOME_PSK)

        assert "cannot find" in nodes.job().ask and nodes.job().chosen is None

    def test_a_network_that_never_lets_it_on(self, session, board):
        board.slow = {HOME}

        nodes.connect()

        assert "did not let the board on in time" in nodes.job().error
        assert the_row(session) is None

    def test_a_password_of_the_wrong_length_is_not_sent(self, board):
        nodes.connect(choose=True)

        nodes.connect(ssid=HOME, psk="short")

        assert "8 to 63 characters" in nodes.job().ask
        assert sent(board, "provision") == []

    def test_a_board_that_goes_quiet_while_joining(self, session, board, bench):
        board.deaf = {"provision"}

        nodes.connect()

        assert nodes.job().error == "No answer from the board. Nothing was changed on it."
        assert the_row(session) is None and registry.pending(board.mac) is None
        assert all(link.closed for link in bench.links)

    def test_nothing_plugged_in(self, bench):
        nodes.connect()
        assert nodes.job().error.startswith("No board is plugged in")

    def test_no_first_post_is_said_with_the_address_to_check(self, session, board, bench):
        bench.on_sleep = None

        nodes.connect()

        error = nodes.job().error
        assert "has not reached Zakvaska at http://bakery-mac.local:8421" in error
        # It is provisioned all the same: the node has the token.
        assert the_row(session).paired

    def test_with_the_app_answering_this_computer_only(self, session, board, monkeypatch):
        monkeypatch.setattr(lan._state, "server", None)

        nodes.connect(server_url="http://bakery-mac.local:8421")

        assert "cannot reach Zakvaska yet" in nodes.job().done
        assert the_row(session).paired

    def test_one_job_at_a_time(self, board, monkeypatch):
        started = []
        monkeypatch.setattr(nodes, "_spawn", started.append)
        nodes.connect()

        with pytest.raises(nodes.NodeError, match="already busy"):
            nodes.connect()
        assert nodes.job().running


class TestConnectingAgain:
    def test_a_node_that_is_online_only_gets_a_new_token(self, client, session, board, tools):
        nodes.connect()
        first = board.token
        assert board.post(client).status_code == 200

        nodes.connect()

        again = sent(board, "provision")[1]
        assert "ssid" not in again and "psk" not in again
        assert board.token != first and again["token"] == board.token
        assert tools.asked("security") == 1, "no second Keychain prompt"
        assert the_row(session).token_sha256 == node_lines.hash_token(board.token)
        # The old token has stopped working.
        assert board.post(client, token=first).status_code == 401
        assert board.post(client).status_code == 200
        assert session.scalars(select(Node)).all().__len__() == 1

    def test_a_failed_second_go_leaves_the_first_pairing(self, client, session, board, tools):
        nodes.connect()
        first = board.token
        tools.keychain = {HOME: "not-the-password"}

        nodes.connect(ssid=HOME)

        assert "not right" in nodes.job().ask
        assert board.token == first and board.post(client).status_code == 200


class TestANewBoard:
    @pytest.fixture
    def blank(self, bench, tmp_path) -> FakeNode:
        node = bench.plug(FakeNode(blank=True, fw="0.0.0"))
        bench.carry(fake_node.make_bundle(tmp_path, "0.5.1"))
        bench.on_sleep = fake_node.heartbeat(node)
        return node

    def test_it_gets_the_firmware_and_then_the_wifi(self, session, blank, bench):
        nodes.connect()

        assert bench.flashed == [(PORT, "0.5.1")]
        assert nodes.job().done == "Online at 192.168.50.23."
        assert the_row(session).fw == "0.5.1"
        # Asked twice before anything was written to it.
        assert [cmd["cmd"] for cmd in blank.heard[:2]] == ["hello", "hello"]

    def test_a_board_that_says_it_is_another_node_is_never_written_to(self, session, bench, tmp_path):
        other = bench.plug(FakeNode(node="weather-node"))
        bench.carry(fake_node.make_bundle(tmp_path, "0.5.1"))

        nodes.connect()

        assert nodes.job().error == (
            "The board plugged in says it is weather-node, not a node Zakvaska knows."
        )
        assert bench.flashed == [] and sent(other, "provision") == []
        assert the_row(session) is None

    def test_the_box_node_is_connected_as_itself(self, session, bench):
        box = bench.plug(FakeNode(node="box-node"))
        bench.on_sleep = fake_node.heartbeat(box)

        nodes.connect()

        assert nodes.job().done.startswith("Box node online"), nodes.job()
        assert len(sent(box, "provision")) == 1 and bench.flashed == []
        row = session.scalars(select(Node).where(Node.kind == "box-node")).one()
        assert row.mac == box.mac and row.paired
        assert nodes.the_node(session) is None  # it is not the counter node

    def test_an_answer_that_is_not_a_hello_is_not_a_blank_board(self, bench, tmp_path):
        odd = bench.plug(FakeNode())
        odd._hello = lambda cmd: {"ok": False, "error": "unknown"}
        bench.carry(fake_node.make_bundle(tmp_path, "0.5.1"))

        nodes.connect()

        assert "not in a way Zakvaska understands" in nodes.job().error
        assert bench.flashed == []

    def test_the_counter_node_is_found_beside_another_board(self, session, bench, board):
        bench.plug(FakeNode(node="weather-node", mac="aa:bb:cc:dd:ee:02"), "/dev/cu.usbmodem-fake2")

        nodes.connect()

        assert nodes.job().done and the_row(session).mac == board.mac

    def test_two_nodes_plugged_in_are_left_alone(self, session, bench, board):
        box = bench.plug(FakeNode(node="box-node", mac="aa:bb:cc:dd:ee:02"), "/dev/cu.usbmodem-fake2")

        nodes.connect()

        assert "More than one node is plugged in" in nodes.job().error
        assert sent(board, "provision") == [] and sent(box, "provision") == []

    def test_two_silent_boards_are_left_alone(self, bench, blank):
        bench.plug(FakeNode(blank=True), "/dev/cu.usbmodem-fake2")

        nodes.connect()

        assert "More than one board did not answer" in nodes.job().error
        assert bench.flashed == []

    def test_a_box_node_too_old_to_answer_is_not_taken_for_blank(self, bench, blank):
        """The box node is the same chip and firmware from before `hello`
        says nothing to it. What it said as it started is what saves it."""
        blank.boot_name = "box-node"

        nodes.connect()

        assert "box node that does not answer" in nodes.job().error
        assert bench.flashed == []

    def test_an_old_counter_node_that_cannot_answer_is_given_the_firmware(self, bench, blank):
        blank.boot_name = "counter-node"

        nodes.connect()

        assert bench.flashed != []

    def test_a_chip_there_is_no_firmware_for(self, bench, blank):
        bench.chip_ids[PORT] = "esp32c6"

        nodes.connect()

        assert "no counter node firmware for this board's chip (esp32c6)" in nodes.job().error
        assert bench.flashed == []

    def test_a_board_that_will_not_even_say_its_chip(self, bench, blank):
        bench.chip_ids[PORT] = None

        nodes.connect()

        assert nodes.job().error.startswith("No answer from the board.")

    def test_a_flash_that_fails_is_said_plainly(self, bench, blank):
        bench.flash_fails = True

        nodes.connect()

        error = nodes.job().error
        assert error.startswith("The firmware could not be put on the board.")
        assert "fatal" not in error

    def test_not_while_a_feed_is_being_weighed_out(self, bench, blank, monkeypatch):
        monkeypatch.setattr(station, "current", lambda: SimpleNamespace(feeding_id=None))

        nodes.connect()

        assert nodes.job().error == nodes.FEEDING
        assert bench.flashed == []


class TestUpdatingOverUsb:
    @pytest.fixture
    def newer(self, bench, tmp_path):
        return bench.carry(fake_node.make_bundle(tmp_path, "0.5.1"))

    def test_an_older_node_on_the_cable_is_updated(self, session, board, bench, newer):
        nodes.connect()
        registry.reset()  # not heard from over Wi-Fi: the cable is the way

        assert nodes.request_update(session) == "usb"

        assert bench.updated == [(board.mac, "0.5.1")]
        job = nodes.job()
        assert (job.kind, job.done, job.error) == ("update", "Updated to 0.5.1.", None)
        assert the_row(session).fw == "0.5.1"

    def test_one_already_on_the_newest_is_left_alone(self, session, board, bench, newer):
        board.fw = "0.5.1"

        assert nodes.request_update(session) == "usb"

        assert bench.updated == [] and "Already on the newest firmware (0.5.1)" in nodes.job().done

    def test_a_silent_board_is_not_flashed_by_an_update(self, session, bench, newer):
        bench.plug(FakeNode(blank=True))

        nodes.request_update(session)

        assert nodes.job().error.startswith("No answer from the board.")
        assert bench.flashed == [] and bench.updated == []

    def test_a_failure_leaves_it_on_what_it_had(self, session, board, bench, newer):
        bench.flash_fails = True

        nodes.request_update(session)

        assert "still on the firmware it had" in nodes.job().error and board.fw == "0.5.0"

    def test_a_board_that_came_back_on_the_old_firmware(self, session, board, bench, newer, monkeypatch):
        monkeypatch.setattr(bench, "ota_usb", lambda link, bundle, progress: None)
        monkeypatch.setattr(nodes, "_flash", lambda: SimpleNamespace(
            ota_usb=bench.ota_usb, FlashError=fake_node.FlashError,
        ))

        nodes.request_update(session)

        assert "says it is on 0.5.0, not 0.5.1" in nodes.job().error

    def test_not_while_a_feed_is_being_weighed_out(self, session, board, bench, newer, monkeypatch):
        monkeypatch.setattr(station, "current", lambda: SimpleNamespace(feeding_id=None))

        with pytest.raises(nodes.NodeError, match="A feed is being weighed out"):
            nodes.request_update(session)
        assert bench.updated == []


class TestWhereTheNodeIsSent:
    """`server_url` is only the fallback (the node finds the app by mDNS),
    and it is never an address that means the node itself."""

    LOOPBACKS = [
        "http://localhost:8421",
        "http://LOCALHOST:8421",
        "http://127.0.0.1:8421",
        "http://127.0.0.1",
        "http://127.8.9.10:8421",
        "http://127.1:8421",
        "http://0.0.0.0:8421",
        "http://[::1]:8421",
        "http://[::]:8421",
        "http://2130706433:8421",
        "http://0x7f.0.0.1:8421",
        "http://0177.0.0.1:8421",
        "http://app.localhost:8421",
        "http://localhost.:8421",
        "http://127.0.0.1:8421/api",
    ]

    @pytest.mark.parametrize("url", LOOPBACKS)
    def test_this_machine_is_refused_however_it_is_written(self, url):
        with pytest.raises(nodes.NodeError):
            nodes.clean_server_url(url)

    @pytest.mark.parametrize("url", LOOPBACKS)
    def test_and_never_reaches_a_board_whatever_the_form_says(self, client, session, board, url):
        client.post("/settings/node/connect", data={"server_url": url})

        assert sent(board, "provision") == []
        assert nodes.job().error and the_row(session) is None

    @pytest.mark.parametrize("url", LOOPBACKS[:6])
    def test_not_even_if_the_first_check_were_gone(self, session, board, url):
        """The address is checked again as the command is put together."""
        nodes._begin("connect", lambda: nodes._connect(None, None, url))

        assert sent(board, "provision") == []
        assert nodes.job().error and the_row(session) is None

    @pytest.mark.parametrize(
        "url",
        ["https://bakery-mac.local:8421", "ftp://bakery-mac.local", "bakery-mac.local:8421",
         "http://", "http://a b:8421", "http://" + "a" * 120 + ".local"],
    )
    def test_other_things_that_are_not_an_address_for_a_node(self, url):
        with pytest.raises(nodes.NodeError):
            nodes.clean_server_url(url)

    @pytest.mark.parametrize(
        "url,kept",
        [("http://bakery-mac.local:8421", "http://bakery-mac.local:8421"),
         (" http://192.168.50.2:8421/ ", "http://192.168.50.2:8421"),
         ("http://pi4.lan", "http://pi4.lan"),
         ("", None)],
    )
    def test_what_is_taken(self, url, kept):
        assert nodes.clean_server_url(url) == kept

    def test_the_default_is_this_computers_name_on_the_network_port(self, kit):
        assert nodes.server_urls() == ("http://bakery-mac.local:8421", "http://192.168.50.2:8421")

    def test_with_no_name_the_number(self, kit, monkeypatch):
        monkeypatch.setattr(nodes, "local_name", lambda: "")
        assert nodes.server_urls() == ("http://192.168.50.2:8421", None)

    def test_a_name_is_made_safe_to_put_in_an_address(self, kit, tools):
        tools.hostname = "Scott's Mac (2)"
        nodes.reset()
        assert nodes.local_name() == "Scott-s-Mac-2.local"

    def test_with_neither_it_is_asked_for_and_never_guessed(self, kit, monkeypatch, board):
        monkeypatch.setattr(nodes, "local_name", lambda: "")
        monkeypatch.setattr(nodes, "lan_ip", lambda: None)

        assert nodes.server_urls() == (None, None)
        with pytest.raises(nodes.NodeError, match="could not work out this computer's address"):
            nodes.connect()
        assert board.heard == []

    def test_the_main_port_when_the_app_was_started_on_the_network(self, kit, monkeypatch):
        monkeypatch.setattr(lan, "primary_host", lambda: "0.0.0.0")
        assert nodes.server_urls()[0] == "http://bakery-mac.local:8420"


SENTINEL = "s3ntinel-psk-never-seen"


class TestThePasswordIsOnlyPassedThrough:
    """After a run, the password is in the one command that carried it and
    nowhere else: not the job, not the page, not the log, not the database."""

    @pytest.fixture
    def secret(self, board, tools, caplog):
        board.passwords[HOME] = SENTINEL
        tools.keychain = {HOME: SENTINEL}
        caplog.set_level(logging.DEBUG)
        return board

    def nowhere(self, client, session, caplog):
        assert SENTINEL not in repr(nodes.job())
        assert SENTINEL not in repr(vars(nodes))
        assert SENTINEL not in repr(registry.__dict__)
        for url in ("/settings/node", "/settings/node?part=status&have=x", "/settings"):
            assert SENTINEL not in client.get(url).text, url
        assert SENTINEL not in caplog.text
        for record in caplog.records:
            assert SENTINEL not in repr(record.__dict__)
        for table in Node.metadata.sorted_tables:
            for row in session.execute(table.select()):
                assert SENTINEL not in repr(tuple(row)), table.name

    def test_from_the_keychain(self, client, session, secret, caplog):
        nodes.connect()

        assert nodes.job().done and sent(secret, "provision")[0]["psk"] == SENTINEL
        self.nowhere(client, session, caplog)

    def test_typed_into_the_form(self, client, session, secret, tools, caplog):
        tools.keychain = {}
        client.post("/settings/node/connect", data={})
        assert "Type the password" in nodes.job().ask

        response = client.post("/settings/node/connect", data={"ssid": HOME, "psk": SENTINEL},
                               headers={"HX-Request": "true"})

        assert nodes.job().done and SENTINEL not in response.text
        self.nowhere(client, session, caplog)

    def test_when_it_was_the_wrong_one(self, client, session, secret, caplog):
        secret.passwords[HOME] = "the-real-one-is-different"

        nodes.connect()

        assert "not right" in nodes.job().ask
        assert sent(secret, "provision")[0]["psk"] == SENTINEL
        self.nowhere(client, session, caplog)
        # The box it is asked for again in comes back empty.
        card = client.get("/settings/node").text
        assert 'name="psk"' in card and 'value=""' in card

    def test_when_the_network_timed_out(self, client, session, secret, caplog):
        secret.slow = {HOME}

        nodes.connect()

        assert nodes.job().error
        self.nowhere(client, session, caplog)

    def test_when_the_board_never_answered(self, client, session, secret, caplog):
        secret.deaf = {"provision"}

        nodes.connect()

        assert nodes.job().error
        self.nowhere(client, session, caplog)

    def test_when_the_link_itself_blew_up_quoting_the_line(self, client, session, secret, bench, caplog, monkeypatch):
        """A serial layer careless enough to put what it was writing in its
        error. Nothing of that error is shown or logged."""
        real = bench.open_link

        def careless(port):
            link = real(port)
            ask = link.ask

            def explode(cmd, timeout=5.0):
                if cmd.get("cmd") == "provision":
                    raise RuntimeError(f"write failed: {cmd!r}")
                return ask(cmd, timeout)

            link.ask = explode
            return link

        monkeypatch.setattr(nodes, "_serial", lambda: SimpleNamespace(
            ports=bench.ports, open_link=careless,
            NodeTimeout=fake_node.NodeTimeout, PortBusy=fake_node.PortBusy,
        ))

        nodes.connect()

        assert nodes.job().error == "Something went wrong talking to the board. Try again."
        self.nowhere(client, session, caplog)

    def test_the_token_is_not_kept_either(self, client, session, secret, caplog):
        nodes.connect()

        token = secret.token
        assert token not in repr(nodes.job()) and token not in caplog.text
        assert token not in client.get("/settings/node").text
        assert token not in repr([tuple(r) for r in session.execute(Node.__table__.select())])


class TestTheCard:
    def card(self, client) -> str:
        return client.get("/settings/node").text

    def test_the_settings_page_looks_for_no_board_itself(self, client, kit, monkeypatch):
        def never():
            raise AssertionError("the Settings page looked for USB boards")

        monkeypatch.setattr(nodes, "usb_ports", never)

        page = client.get("/settings/connections").text

        assert 'hx-get="/settings/node"' in page and "Counter node" in page
        assert "node_web.js" in page

    def test_nothing_plugged_in(self, client, bench):
        card = self.card(client)

        assert "Nothing plugged in." in card
        assert 'action="/settings/node/connect"' not in card
        # The browser's own port is offered, hidden until a browser can use it.
        assert 'id="node-web" class="stack" hidden' in card

    def test_a_board_on_usb_gets_the_one_button(self, client, board):
        card = self.card(client)

        assert "A board is plugged in." in card
        assert ">Connect</button>" in card
        assert 'name="psk"' not in card and 'id="node-web"' not in card

    def test_online_with_its_address_firmware_and_route(self, client, session, board):
        nodes.connect()

        card = self.card(client)

        assert "Online at 192.168.50.23." in card
        assert "Firmware 0.5.0, sending over Wi-Fi." in card
        assert ">Connect again</button>" in card
        assert "Update firmware" not in card

    def test_an_update_is_offered_when_the_bundle_is_newer(self, client, board, bench, tmp_path):
        nodes.connect()
        bench.carry(fake_node.make_bundle(tmp_path, "0.5.1"))

        assert "Update firmware to 0.5.1" in self.card(client)

        response = client.post("/settings/node/update", headers={"HX-Request": "true"})
        assert "has been asked to fetch firmware 0.5.1" in response.text
        assert registry.get(board.mac).offer.state == node_lines.ASKED

    def test_the_update_button_is_held_during_a_feed(self, client, board, bench, tmp_path, monkeypatch):
        nodes.connect()
        bench.carry(fake_node.make_bundle(tmp_path, "0.5.1"))
        monkeypatch.setattr(station, "current", lambda: SimpleNamespace(feeding_id=None))

        card = self.card(client)
        assert "Not while a feed is being weighed out." in card and "disabled" in card

        client.post("/settings/node/update")
        assert nodes.job().error == nodes.FEEDING
        assert registry.get(board.mac).offer is None

    def test_paired_but_silent(self, client, session, bench):
        fake_node.pair(session, FakeNode())

        card = self.card(client)

        assert "Not heard from over Wi-Fi." in card
        assert "It was last at 192.168.50.23." in card

    def test_a_job_under_way_is_said_in_words(self, client, board, monkeypatch):
        monkeypatch.setattr(nodes, "_spawn", lambda work: None)
        nodes.connect()
        nodes._say("scan")
        nodes._progress(0.42)

        card = self.card(client)

        assert "Connecting." in card and "The board is looking for Wi-Fi networks (42%)" in card
        assert 'hx-trigger="every 1s"' in card
        assert 'action="/settings/node/connect"' not in card

    def test_an_error_in_plain_words(self, client, board):
        board.deaf = {"hello"}
        nodes.connect()

        # No bundle for a silent board here, so it is "no answer".
        assert "Not connected:" in self.card(client)

    def test_the_form_asks_only_when_it_has_to(self, client, board, tools):
        tools.keychain = {}
        nodes.connect()

        card = self.card(client)

        assert f"Type the password for {HOME}." in card
        assert f'<option value="{HOME}" selected>' in card
        assert "(known to this computer)" in card and 'name="psk"' in card
        assert ">Join this network</button>" in card

    def test_the_status_line_brings_a_new_form_only_when_it_changed(self, client, board):
        first = client.get("/settings/node?part=status&have=stale").text
        assert 'id="node-form"' in first and 'hx-swap-oob="true"' in first

        with_key = first.split("have=")[1].split('"')[0]
        again = client.get(f"/settings/node?part=status&have={with_key}").text
        assert 'id="node-status"' in again and 'id="node-form"' not in again

    def test_a_network_name_cannot_break_the_page(self, client, board, tools):
        board.air = [{"ssid": '"><script>x</script>', "rssi": -40, "ch": 1, "secure": True}]
        tools.known = []
        nodes.connect()

        card = self.card(client)

        assert "<script>x</script>" not in card and "&lt;script&gt;" in card

    def test_without_scripting_a_button_comes_back_to_the_page(self, client, board):
        response = client.post("/settings/node/connect", follow_redirects=False)
        assert (response.status_code, response.headers["location"]) == (303, "/settings/connections#node")

    def test_an_install_that_cannot_see_usb_says_so(self, client, kit, monkeypatch):
        def missing():
            raise ImportError("no pyserial here")

        monkeypatch.setattr(nodes, "_serial", missing)

        card = self.card(client)

        assert "This Zakvaska cannot see USB devices." in card
        assert 'id="node-web"' in card

    def test_no_announcement_is_said_on_the_card(self, client, board):
        assert "cannot announce Zakvaska on the network" in self.card(client)


class TestConsent:
    """Connect, with the app answering this computer only: the question
    first, and the listener opened on a yes."""

    @pytest.fixture
    def closed(self, kit, monkeypatch):
        opened = []

        async def fake_open():
            opened.append(1)
            lan._state.server, lan._state.port = SimpleNamespace(should_exit=False), 8421
            return 8421

        monkeypatch.setattr(lan._state, "server", None)
        monkeypatch.setattr(lan._state, "port", None)
        monkeypatch.setattr(lan, "_open", fake_open)
        return opened

    def test_the_first_press_only_asks(self, client, session, closed, board):
        response = client.post("/settings/node/connect", data={"choose": "1"},
                               headers={"HX-Request": "true"})

        assert "Let paired nodes reach Zakvaska over your home network?" in response.text
        assert "Only nodes you have paired are answered" in response.text
        assert "not served on the network" in response.text
        assert "no login" not in response.text
        assert 'name="choose" value="1"' in response.text
        assert board.heard == [] and closed == []
        assert not lan.wanted(session)

    def test_yes_opens_the_listener_and_goes_on(self, client, session, closed, board):
        client.post("/settings/node/connect")

        client.post("/settings/node/connect", data={"allow": "yes"})

        assert closed == [1] and lan.wanted(session)
        assert nodes.job().done == "Online at 192.168.50.23."
        assert sent(board, "provision")[0]["server_url"] == "http://bakery-mac.local:8421"

    def test_not_now_changes_nothing(self, client, session, closed, board):
        client.post("/settings/node/connect")

        response = client.post("/settings/node/connect", data={"allow": "no"},
                               headers={"HX-Request": "true"})

        assert "Let paired nodes" not in response.text and ">Connect</button>" in response.text
        assert board.heard == [] and closed == [] and not lan.wanted(session)

    def test_with_the_listener_up_there_is_no_question(self, client, board):
        client.post("/settings/node/connect")
        assert nodes.job().done and nodes.job().consent is None

    def test_a_listener_that_cannot_start_is_said(self, client, session, closed, board, monkeypatch):
        async def full():
            raise lan.LanError("No free port between 8421 and 8440 to listen on.")

        monkeypatch.setattr(lan, "_open", full)

        client.post("/settings/node/connect", data={"allow": "yes"})

        assert "No free port" in nodes.job().error
        assert board.heard == [] and not lan.wanted(session)

    def test_the_settings_switch_says_what_it_is_for(self, client, session, closed):
        page = client.get("/settings/connections").text

        assert "Let paired nodes reach Zakvaska over this network" in page
        assert "the notebook's pages are not served" in page
        assert "Answering this computer only." in page
        assert "no login" not in page.split('id="network"')[1].split("</section>")[0]

        client.post("/settings/lan", data={"enabled": "1"})
        assert closed == [1] and settings_store.get_setting(session, lan.KEY) == "1"
        assert "Answering paired nodes</strong> on port 8421" in client.get("/settings/connections").text


class TestFromTheBrowser:
    """The Web Serial fallback: the browser holds the cable, the server
    makes the token and is told how it went."""

    HELLO = {"node": "counter-node", "mac": fake_node.MAC, "fw": "0.5.0", "chip": "esp32s3"}

    def test_begin_hands_over_a_token_and_where_to_post(self, client, session, kit):
        answer = client.post("/settings/node/web/begin", json=self.HELLO).json()

        assert answer["server_url"] == "http://bakery-mac.local:8421"
        assert answer["server_id"] == lan.server_id(session)
        assert len(answer["token"]) >= 32
        # Nothing is written down until it worked.
        assert the_row(session) is None

    def test_done_writes_the_node_down(self, client, session, kit):
        token = client.post("/settings/node/web/begin", json=self.HELLO).json()["token"]

        done = client.post("/settings/node/web/done",
                           json={"mac": fake_node.MAC, "ok": True, "ip": "192.168.50.23"})

        assert done.json() == {"ok": True, "paired": True}
        row = the_row(session)
        assert row.token_sha256 == node_lines.hash_token(token)
        assert (row.fw, row.chip, row.last_ip) == ("0.5.0", "esp32s3", "192.168.50.23")

    def test_a_failure_writes_nothing(self, client, session, kit):
        client.post("/settings/node/web/begin", json=self.HELLO)

        done = client.post("/settings/node/web/done", json={"mac": fake_node.MAC, "ok": False})

        assert done.json()["paired"] is False and the_row(session) is None
        assert registry.pending(fake_node.MAC) is None

    def test_done_without_a_begin_pairs_nothing(self, client, session, kit):
        done = client.post("/settings/node/web/done", json={"mac": fake_node.MAC, "ok": True})
        assert done.json()["paired"] is False and the_row(session) is None

    @pytest.mark.parametrize(
        "body",
        [{**HELLO, "node": "box-node"}, {**HELLO, "mac": "nonsense"},
         {**HELLO, "server_url": "http://127.0.0.1:8421"}, {**HELLO, "server_url": "http://localhost"}],
    )
    def test_begin_refuses_what_connect_would(self, client, kit, body):
        assert client.post("/settings/node/web/begin", json=body).status_code == 422

    def test_not_while_the_app_answers_this_computer_only(self, client, kit, monkeypatch):
        monkeypatch.setattr(lan._state, "server", None)
        response = client.post("/settings/node/web/begin", json=self.HELLO)
        assert response.status_code == 422 and "this computer only" in response.json()["detail"]

    def test_the_script_is_plain_and_asks_for_no_firmware(self):
        from app.main import STATIC_DIR

        script = (STATIC_DIR / "js" / "node_web.js").read_text()
        assert "navigator.serial" in script or '"serial" in navigator' in script
        assert "import " not in script and "require(" not in script
        for word in ("ota_begin", "ota_chunk", "write-flash", "forget"):
            assert word not in script
        assert "server_id" in script
