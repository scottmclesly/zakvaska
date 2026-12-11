"""Settings → AI assistant (app/routes/assistant.py) and the Claude Desktop
extension it hands out (app/services/assistant/bundle.py, app/mcpb/).

The last test runs the extension's Node relay against the app on a loopback
port, the way Claude Desktop would; it is skipped where there is no Node.
"""

from __future__ import annotations

import io
import json
import shutil
import socket
import subprocess
import threading
import time
import zipfile
from datetime import timedelta

import pytest
import uvicorn
from fastapi.testclient import TestClient

from app import __version__, lan
from app.data.hints import HINTS
from app.main import app
from app.models.base import utcnow
from app.routes import assistant as page
from app.services import settings_store
from app.services.assistant import bundle, tools
from app.services.assistant import server as mcp_server

BASE = "http://127.0.0.1:8420"


@pytest.fixture(autouse=True)
def _fresh_visit_note():
    mcp_server.seen.reset()
    yield
    mcp_server.seen.reset()


def local(**kwargs) -> TestClient:
    return TestClient(app, base_url=BASE, client=("127.0.0.1", 1), **kwargs)


class TestThePage:
    def test_it_is_a_settings_tab(self, client):
        html = client.get("/settings").text
        assert 'href="/settings/assistant"' in html
        assert "AI assistant" in html

    def test_it_gives_the_address_it_was_opened_on(self):
        with local() as c:
            html = c.get("/settings/assistant").text
        assert "http://127.0.0.1:8420/mcp" in html
        assert "claude mcp add --transport http zakvaska http://127.0.0.1:8420/mcp" in html
        assert '/settings/assistant/zakvaska.mcpb' in html
        assert "ChatGPT" in html and "https" in html
        # No token where none is needed.
        assert 'id="token"' not in html

    def test_another_port_is_the_port_given_out(self):
        # The desktop app moves off 8420 when something else has it.
        with TestClient(app, base_url="http://127.0.0.1:8533") as c:
            html = c.get("/settings/assistant").text
        assert "http://127.0.0.1:8533/mcp" in html

    def test_its_tips_are_hints(self, client):
        html = client.get("/settings/assistant").text
        for hint in HINTS:
            if hint.place == "assistant":
                assert hint.id in html

    def test_the_snippets_are_json_that_points_here(self):
        made = page.snippets("http://127.0.0.1:8420/mcp", None)
        cursor = json.loads(made["cursor"])
        assert cursor == {"mcpServers": {"zakvaska": {"url": "http://127.0.0.1:8420/mcp"}}}
        vscode = json.loads(made["vscode"])
        assert vscode["servers"]["zakvaska"]["type"] == "http"

    def test_a_phone_is_never_served_it(self):
        assert any("/settings/assistant".startswith(p) for p in lan.LOCAL_ONLY)


class TestMoreAgents:
    """Gemini CLI, Codex, Windsurf, Zed and LM Studio: each card says what that
    app's own documentation says, and links to it."""

    URL = "http://127.0.0.1:8420/mcp"

    def _by_key(self, token=None):
        return {a.key: a for a in page.more_agents(self.URL, token)}

    def test_every_card_is_on_the_page_with_its_source(self):
        with local() as c:
            html = c.get("/settings/assistant").text
        for agent in page.more_agents(self.URL, None):
            assert f'id="{agent.key}"' in html
            assert agent.doc in html
            assert agent.doc.startswith("https://")

    def test_gemini_uses_http_url_not_url(self):
        gemini = self._by_key()["gemini"]
        assert json.loads(gemini.snippet) == {"mcpServers": {"zakvaska": {"httpUrl": self.URL}}}
        assert gemini.command == f"gemini mcp add --transport http --scope user zakvaska {self.URL}"

    def test_codex_is_toml(self):
        import tomllib

        codex = self._by_key()["codex"]
        assert tomllib.loads(codex.snippet) == {"mcp_servers": {"zakvaska": {"url": self.URL}}}
        assert codex.command == f"codex mcp add zakvaska --url {self.URL}"

    def test_the_editors(self):
        agents = self._by_key()
        windsurf = json.loads(agents["windsurf"].snippet)["mcpServers"]["zakvaska"]
        assert windsurf == {"url": self.URL, "transport": "http"}
        zed = json.loads(agents["zed"].snippet)
        assert zed == {"context_servers": {"zakvaska": {"url": self.URL}}}
        lm = json.loads(agents["lmstudio"].snippet)
        assert lm == {"mcpServers": {"zakvaska": {"url": self.URL}}}

    def test_a_token_goes_in_every_one(self):
        import tomllib

        agents = self._by_key("TOK")
        for key in ("gemini", "windsurf", "lmstudio"):
            body = json.loads(agents[key].snippet)["mcpServers"]["zakvaska"]
            assert body["headers"] == {"Authorization": "Bearer TOK"}, key
        zed = json.loads(agents["zed"].snippet)["context_servers"]["zakvaska"]
        assert zed["headers"] == {"Authorization": "Bearer TOK"}
        codex = tomllib.loads(agents["codex"].snippet)["mcp_servers"]["zakvaska"]
        assert codex["http_headers"] == {"Authorization": "Bearer TOK"}
        assert '--header "Authorization: Bearer TOK"' in agents["gemini"].command
        # Codex's and Devin's commands have no way to pass a header: file only.
        assert agents["codex"].command == "" and agents["windsurf"].command == ""


class TestStatus:
    def test_nobody_yet(self, client):
        assert "No assistant has connected yet" in client.get("/settings/assistant/status").text

    def test_the_last_assistant_is_named(self, client, session):
        settings_store.set_setting(session, mcp_server.LAST_CLIENT_KEY, "Claude Desktop")
        settings_store.set_setting(
            session, mcp_server.LAST_SEEN_KEY, utcnow().isoformat()
        )
        session.commit()
        html = client.get("/settings/assistant/status").text
        assert "Claude Desktop" in html
        assert "Connected just now" in html
        assert "is-live" in html

    def test_an_old_visit_is_not_now(self, client, session):
        settings_store.set_setting(session, mcp_server.LAST_CLIENT_KEY, "Cursor")
        settings_store.set_setting(
            session, mcp_server.LAST_SEEN_KEY, (utcnow() - timedelta(days=2)).isoformat()
        )
        session.commit()
        html = client.get("/settings/assistant/status").text
        assert "Last connected" in html and "Cursor" in html
        assert "is-live" not in html


class TestTheToken:
    def test_shown_only_when_the_notebook_answers_the_network(self, session, monkeypatch):
        monkeypatch.setattr(lan, "main_is_open", lambda: True)
        with TestClient(app, base_url="http://192.168.50.2:8420") as c:
            html = c.get("/settings/assistant").text
        made = mcp_server.token(session)
        assert 'id="token"' in html
        assert made in html
        # And the snippets carry it, with the address it was opened on.
        assert "http://192.168.50.2:8420/mcp" in html
        assert f"Authorization: Bearer {made}" in html

    def test_a_new_one_can_be_made(self, session, monkeypatch):
        monkeypatch.setattr(lan, "main_is_open", lambda: True)
        old = mcp_server.token(session)
        with TestClient(app, base_url="http://192.168.50.2:8420") as c:
            answer = c.post("/settings/assistant/token", follow_redirects=False)
        assert answer.status_code == 303
        session.expire_all()
        assert mcp_server.token(session) != old

    def test_none_is_made_when_none_is_used(self, session):
        with local() as c:
            c.post("/settings/assistant/token", follow_redirects=False)
        assert settings_store.get_setting(session, mcp_server.TOKEN_KEY) is None


class TestTheExtension:
    def _open(self, data: bytes) -> zipfile.ZipFile:
        return zipfile.ZipFile(io.BytesIO(data))

    def test_it_downloads(self):
        with local() as c:
            answer = c.get("/settings/assistant/zakvaska.mcpb")
        assert answer.status_code == 200
        assert answer.headers["content-type"] == "application/zip"
        assert 'filename="zakvaska.mcpb"' in answer.headers["content-disposition"]
        names = set(self._open(answer.content).namelist())
        assert names == {"manifest.json", "server/bridge.js", "icon.png"}

    def test_its_port_is_the_one_the_page_was_opened_on(self):
        with TestClient(app, base_url="http://127.0.0.1:8533") as c:
            data = c.get("/settings/assistant/zakvaska.mcpb").content
        made = json.loads(self._open(data).read("manifest.json"))
        assert made["user_config"]["port"]["default"] == 8533

    def test_the_manifest_has_what_mcpb_requires(self):
        made = bundle.manifest()
        # MCPB 0.3: the fields `mcpb validate` insists on.
        for key in ("manifest_version", "name", "version", "description", "author", "server"):
            assert made[key], key
        assert made["manifest_version"] == "0.3"
        assert made["version"] == __version__
        assert made["author"]["name"]
        server = made["server"]
        assert server["type"] == "node"
        assert server["entry_point"] == "server/bridge.js"
        assert server["mcp_config"]["command"] == "node"
        assert server["mcp_config"]["args"][0] == "${__dirname}/server/bridge.js"
        assert {t["name"] for t in made["tools"]} == set(tools.REGISTRY)
        for name, option in made["user_config"].items():
            assert option["type"] in {"string", "number", "boolean", "directory", "file"}, name
            assert option["title"] and option["description"]
        assert made["user_config"]["token"]["sensitive"] is True

    def test_the_same_inputs_make_the_same_file(self):
        assert bundle.build() == bundle.build()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="no Node here")
def test_the_relay_carries_a_whole_conversation(tmp_path):
    """Unzip the extension and talk to the app through it, as Claude Desktop
    does: initialize, then a tool, over stdin and stdout."""
    with zipfile.ZipFile(io.BytesIO(bundle.build())) as z:
        z.extractall(tmp_path)

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "the app did not start"
            time.sleep(0.05)
        lines = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "Claude Desktop", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        done = subprocess.run(
            ["node", str(tmp_path / "server" / "bridge.js"), str(port), "${user_config.token}"],
            input="".join(json.dumps(line) + "\n" for line in lines),
            capture_output=True, text=True, timeout=20,
        )
        answers = [json.loads(line) for line in done.stdout.splitlines() if line.strip()]
        assert [a["id"] for a in answers] == [1, 2], done.stderr
        assert answers[0]["result"]["serverInfo"]["name"] == "zakvaska"
        assert len(answers[1]["result"]["tools"]) == len(tools.REGISTRY)
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.mark.skipif(shutil.which("node") is None, reason="no Node here")
def test_the_relay_says_when_zakvaska_is_not_running(tmp_path):
    with zipfile.ZipFile(io.BytesIO(bundle.build())) as z:
        z.extractall(tmp_path)
    line = {"jsonrpc": "2.0", "id": 7, "method": "tools/list"}
    done = subprocess.run(
        ["node", str(tmp_path / "server" / "bridge.js"), str(_free_port())],
        input=json.dumps(line) + "\n", capture_output=True, text=True, timeout=20,
    )
    answer = json.loads(done.stdout)
    assert answer["id"] == 7
    assert "not answering" in answer["error"]["message"]
