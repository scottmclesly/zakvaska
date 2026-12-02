"""The network listener: for paired nodes, and for nothing else.

The first half drives `lan.door(app)`, the exact ASGI object the second
listener serves, and asks it for the notebook's pages and API: every one
must be a 404 before the app is reached. The second half is the listener
itself: when it is up, what it says of itself, and that it is announced.

One test starts the real second server, bound to 127.0.0.1 on a port the
system picks. Nothing here listens on the network or starts `dns-sd`.
"""

from __future__ import annotations

import asyncio
import json
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient

from app import lan
from app.main import app
from app.services import settings_store
from tests import fake_node
from tests.fake_node import FakeNode


@pytest.fixture
def door(_schema) -> TestClient:
    """The network's view of the app. Not entered as a context: the
    listener serves with the lifespan off, and so does this."""
    return TestClient(lan.door(app), raise_server_exceptions=True)


@pytest.fixture
def node(monkeypatch, session) -> FakeNode:
    fake_node.setup(monkeypatch)
    board = FakeNode()
    fake_node.pair(session, board)
    return board


CLOSED_GETS = [
    "/",
    "/jars",
    "/jars/1",
    "/jars/new",
    "/recipes",
    "/bakes",
    "/plan",
    "/settings",
    "/settings/node",
    "/equipment",
    "/backup",
    "/backup/export",
    "/box",
    "/station",
    "/station/stream",
    "/ingredients",
    "/about",
    "/health",
    "/static/css/app.css",
    "/static/js/app.js",
    "/sw.js",
    "/manifest.webmanifest",
    "/favicon.ico",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/api/sensors/scale",
    "/api/sensors/scale/live",
    "/api/sensors/scale/latest",
    "/api/sensors/tag",
    "/api/sensors/box",
    "/api/station/state",
    "/api/nodes/bridge",
    "/api/nodes",
    "/api/nodes/",
    "/api/nodes/lines",          # a GET: the lines are posted
    "/api/nodes/firmware",
    "/api/nodes/firmware/",
    "/api/nodes/firmware/esp32s3",
    "/api/nodes/firmware/esp32s3.bin/",
    "/api/nodes/firmware/a/b.bin",
    "/api/nodes/firmware/..bin",
    "/api/nodes/firmware/ESP32S3.bin",
    # Other spellings of an allowed path, and ways round to another.
    "/api/nodes/health/",
    "/api/nodes/health/x",
    "/API/nodes/health",
    "/Api/Nodes/Lines",
    "//api/nodes/health",
    "/api//nodes/health",
    "/api/nodes/./health",
    "/api/nodes/lines/../health",
    "//api/nodes/lines/../../settings",
    "/api/nodes/health/../../../settings",
    "/api/nodes/health%2F..%2F..%2Fsettings",
    "/api/nodes/%68ealth",
    "/api/nodes/health%00",
    "/api/nodes/health;x=1",
    "/settings?next=/api/nodes/health",
]

CLOSED_OTHERS = [
    ("POST", "/"),
    ("POST", "/settings/lan"),
    ("POST", "/settings/units"),
    ("POST", "/settings/node/connect"),
    ("POST", "/settings/node/web/begin"),
    ("POST", "/jars"),
    ("POST", "/backup/restore"),
    ("POST", "/api/sensors/scale"),
    ("POST", "/api/sensors/scale/live"),
    ("POST", "/api/sensors/tag"),
    ("POST", "/api/sensors/box"),
    ("POST", "/api/sensors/box/image"),
    ("POST", "/api/nodes/bridge"),
    ("POST", "/api/nodes/health"),
    ("POST", "/api/nodes/firmware/esp32s3.bin"),
    ("PUT", "/api/nodes/lines"),
    ("DELETE", "/api/nodes/lines"),
    ("PATCH", "/api/nodes/lines"),
    ("HEAD", "/api/nodes/health"),
    ("OPTIONS", "/api/nodes/lines"),
    ("HEAD", "/"),
    ("post", "/api/nodes/lines"),
]


def ask(door: TestClient, method: str, target: str, **more):
    """One request with the path sent exactly as written: the client is not
    to tidy `..` or a doubled slash away before the door sees it."""
    scope_path, _, query = target.partition("?")
    seen = {}

    async def receive():
        if seen.setdefault("sent", False):
            await asyncio.Event().wait()  # nothing more, and no hanging up
        seen["sent"] = True
        return {"type": "http.request", "body": more.get("body", b""), "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            seen["status"] = message["status"]
        elif message["type"] == "http.response.body":
            seen["body"] = seen.get("body", b"") + message.get("body", b"")

    from urllib.parse import unquote

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http",
        "path": unquote(scope_path), "raw_path": scope_path.encode(),
        "query_string": query.encode(), "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in more.get("headers", {}).items()],
        "client": ("192.168.50.77", 40000), "server": ("192.168.50.2", 8421),
    }
    asyncio.run(door.app(scope, receive, send))
    return seen


class TestTheDoor:
    @pytest.mark.parametrize("path", CLOSED_GETS)
    def test_no_page_and_no_other_api_is_served(self, door, node, path):
        answer = ask(door, "GET", path, headers=node.headers())

        assert answer["status"] == 404, path
        assert json.loads(answer["body"]) == {"detail": "Not Found"}

    @pytest.mark.parametrize("method,path", CLOSED_OTHERS)
    def test_no_other_method_and_no_form(self, door, node, method, path):
        assert ask(door, method, path, headers=node.headers())["status"] == 404

    def test_the_same_paths_do_answer_on_this_computer(self, client, node):
        """So the 404s above are the door's doing, not missing routes."""
        for path in ("/", "/settings", "/static/css/app.css", "/api/sensors/scale/latest",
                     "/api/station/state", "/health", "/backup/export", "/docs"):
            assert client.get(path).status_code == 200, path

    @pytest.mark.parametrize(
        "method,path",
        [("POST", "/api/nodes/lines"), ("GET", "/api/nodes/health"),
         ("GET", "/api/nodes/firmware/esp32s3.bin")],
    )
    def test_the_three_that_are_served_want_a_paired_node(self, door, node, method, path):
        assert ask(door, method, path)["status"] == 401
        stranger = {"X-Node-Token": "another-token-0123456789", "X-Node-Mac": node.mac}
        assert ask(door, method, path, headers=stranger)["status"] == 401

    def test_a_paired_node_gets_through_to_all_three(self, door, node, tmp_path, monkeypatch):
        bench = fake_node.install(monkeypatch)
        bundle = bench.carry(fake_node.make_bundle(tmp_path))

        lines = ask(door, "POST", "/api/nodes/lines", headers=node.headers(),
                    body=b'{"type":"status","state":"wifi_up"}\n')
        health = ask(door, "GET", "/api/nodes/health", headers=node.headers())
        image = ask(door, "GET", "/api/nodes/firmware/esp32s3.bin", headers=node.headers())

        assert (lines["status"], json.loads(lines["body"])) == (200, {"commands": []})
        assert (health["status"], json.loads(health["body"])) == (200, {"ok": True})
        assert (image["status"], image["body"]) == (200, bundle.app_path.read_bytes())

    def test_a_query_on_an_allowed_path_is_still_allowed(self, door, node):
        assert ask(door, "GET", "/api/nodes/health?x=1", headers=node.headers())["status"] == 200
        assert ask(door, "GET", "/api/nodes/health?next=/settings")["status"] == 401

    def test_through_an_ordinary_client_too(self, door, node):
        assert door.get("/").status_code == 404
        assert door.get("/settings").status_code == 404
        assert door.post("/api/sensors/scale", json={"type": "tare"}).status_code == 404
        assert door.get("/api/nodes/health").status_code == 401
        assert door.get("/api/nodes/health", headers=node.headers()).json() == {"ok": True}

    def test_anything_that_is_not_http_is_refused(self):
        assert not lan.NodesOnly.allows({"type": "websocket", "path": "/api/nodes/lines"})
        assert not lan.NodesOnly.allows({"type": "lifespan"})
        assert not lan.NodesOnly.allows(
            {"type": "http", "method": "GET", "path": "/api/nodes/health"}  # no raw path
        )
        assert not lan.NodesOnly.allows(
            {"type": "http", "method": "GET", "path": "/api/nodes/health",
             "raw_path": b"/api/nodes/health", "root_path": "/x"}
        )


class TestServerId:
    def test_made_once_and_kept(self, session):
        first = lan.server_id(session)

        assert 8 <= len(first) <= 12 and first.isalnum() and first == first.lower()
        assert lan.server_id(session) == first
        assert settings_store.get_setting(session, lan.ID_KEY) == first

    def test_a_damaged_one_is_made_again(self, session):
        settings_store.set_setting(session, lan.ID_KEY, "Not An Id!")
        session.commit()
        assert lan._ID.match(lan.server_id(session))


class TestTheSign:
    def test_dns_sd_on_a_mac(self, monkeypatch):
        monkeypatch.setattr(lan.sys, "platform", "darwin")
        monkeypatch.setattr(lan.shutil, "which", lambda name: f"/usr/bin/{name}")

        assert lan.advert_command(8421, "k3v9q2xw") == [
            "dns-sd", "-R", "Zakvaska", "_zakvaska._tcp", "local", "8421", "id=k3v9q2xw",
        ]

    def test_avahi_on_linux_when_it_is_there(self, monkeypatch):
        monkeypatch.setattr(lan.sys, "platform", "linux")
        monkeypatch.setattr(lan.shutil, "which", lambda name: f"/usr/bin/{name}")
        assert lan.advert_command(8421, "k3v9q2xw") == [
            "avahi-publish-service", "Zakvaska", "_zakvaska._tcp", "8421", "id=k3v9q2xw",
        ]

        monkeypatch.setattr(lan.shutil, "which", lambda name: None)
        assert lan.advert_command(8421, "k3v9q2xw") is None

    def test_nothing_anywhere_else(self, monkeypatch):
        monkeypatch.setattr(lan.sys, "platform", "win32")
        assert lan.advert_command(8421, "k3v9q2xw") is None

    def test_the_tool_is_ended_by_closing_its_line(self):
        class Process:
            def __init__(self):
                self.stdin, self.events = self, []

            def close(self):
                self.events.append("closed")

            def wait(self, timeout):
                self.events.append("waited")

            def kill(self):
                self.events.append("killed")

        process = Process()
        lan._stop_advert(process)
        assert process.events == ["closed", "waited"]
        lan._stop_advert(None)


class Advert:
    """Stands where `dns-sd` would run, and keeps what it was asked."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.stopped = 0
        self.stdin = self

    def __call__(self, command):
        self.commands.append(command)
        return self

    def close(self):
        self.stopped += 1

    def wait(self, timeout):
        return 0


def fetch(url: str, headers: dict | None = None) -> int:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


class TestTheListener:
    @pytest.fixture
    def loopback(self, monkeypatch):
        """The real second server, kept on this machine: bound to 127.0.0.1
        on a port the system picks instead of every address on 8421."""
        monkeypatch.setattr(lan, "EVERY_ADDRESS", "127.0.0.1")
        monkeypatch.setattr(lan, "NETWORK_PORT", 0)
        monkeypatch.setattr(lan, "PORT_TRIES", 1)
        advert = Advert()
        monkeypatch.setattr(lan, "spawn_advert", advert)
        monkeypatch.setattr(lan, "advert_command", lambda port, ident: ["sign", str(port), ident])
        return advert

    def test_off_by_default_and_nothing_is_listening(self, client, session):
        status = lan.status(session)

        assert (status.wanted, status.up, status.port, status.main) == (False, False, None, False)
        assert lan.network_port() is None

    def test_switched_on_it_answers_at_once_and_only_nodes(self, client, session, loopback):
        status = lan.switch(session, True)

        assert status.up and status.wanted and status.advertised and not status.main
        port = status.port
        assert port and port != 8420 and lan.network_port() == port
        base = f"http://127.0.0.1:{port}"
        assert fetch(base + "/") == 404
        assert fetch(base + "/settings") == 404
        assert fetch(base + "/api/sensors/scale/latest") == 404
        assert fetch(base + "/api/nodes/health") == 401
        # Announced on that port, as this notebook.
        assert loopback.commands == [["sign", str(port), lan.server_id(session)]]

        fake_node.pair(session, node := FakeNode())
        assert fetch(base + "/api/nodes/health", node.headers()) == 200

        status = lan.switch(session, False)
        assert (status.up, status.wanted, status.port, status.advertised) == (False, False, None, False)
        assert loopback.stopped == 1
        with pytest.raises(OSError):
            fetch(base + "/api/nodes/health")

    def test_it_stops_with_the_app(self, session, loopback):
        with TestClient(app):
            port = lan.switch(session, True).port
            assert fetch(f"http://127.0.0.1:{port}/api/nodes/health") == 401

        assert lan.network_port() is None and loopback.stopped == 1
        with pytest.raises(OSError):
            fetch(f"http://127.0.0.1:{port}/api/nodes/health")

    def test_it_starts_by_itself_while_the_setting_is_on(self, session, loopback):
        settings_store.set_setting(session, lan.KEY, "1")
        session.commit()

        with TestClient(app):
            status = lan.status(session)
            assert status.up and status.port
            assert fetch(f"http://127.0.0.1:{status.port}/") == 404

    def test_the_scheduler_and_the_migration_do_not_run_again(self, session, loopback, monkeypatch):
        from app.services import scheduler

        starts = []
        monkeypatch.setattr(scheduler, "start", lambda: starts.append(1))
        monkeypatch.setattr(scheduler, "shutdown", lambda: None)

        with TestClient(app):
            port = lan.switch(session, True).port
            fetch(f"http://127.0.0.1:{port}/api/nodes/health")

        assert starts == [1]

    def test_the_signals_stay_with_the_first_server(self, client, session, loopback):
        import signal

        before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
        lan.switch(session, True)
        assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before
        lan.switch(session, False)
        assert (signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)) == before

    def test_no_free_port_leaves_the_setting_off_and_says_so(self, client, session, loopback, monkeypatch):
        def full(preferred, avoid):
            raise lan.LanError("No free port between 8421 and 8440 to listen on.")

        monkeypatch.setattr(lan, "_bind", full)

        with pytest.raises(lan.LanError):
            lan.switch(session, True)
        status = lan.status(session)
        assert (status.up, status.wanted) == (False, False)
        assert "No free port" in status.error

    def test_the_main_port_is_skipped(self, monkeypatch):
        monkeypatch.setattr(lan, "EVERY_ADDRESS", "127.0.0.1")
        first = lan._bind(0, avoid=-1)
        taken = first.getsockname()[1]
        try:
            second = lan._bind(taken, avoid=taken)
            try:
                assert second.getsockname()[1] == taken + 1
            finally:
                second.close()
        finally:
            first.close()

    def test_started_on_the_network_there_is_no_second_listener(self, session, monkeypatch):
        """Docker, or ZAKVASKA_HOST=0.0.0.0: the main port is the one."""
        advert = Advert()
        monkeypatch.setattr(lan, "spawn_advert", advert)
        monkeypatch.setattr(lan, "advert_command", lambda port, ident: ["sign", str(port), ident])
        monkeypatch.setattr(lan, "primary_host", lambda: "0.0.0.0")

        with TestClient(app):
            status = lan.status(session)
            assert (status.up, status.main, status.port, status.advertised) == (True, True, 8420, True)
            assert lan._state.server is None
            assert advert.commands == [["sign", "8420", lan.server_id(session)]]
            # The switch changes the setting and opens nothing.
            lan.switch(session, True)
            assert lan._state.server is None
        assert advert.stopped == 1

    def test_with_no_tool_it_listens_and_says_it_is_not_announced(self, client, session, loopback, monkeypatch):
        monkeypatch.setattr(lan, "advert_command", lambda port, ident: None)

        status = lan.switch(session, True)

        assert status.up and not status.advertised and loopback.commands == []
