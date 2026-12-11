"""`/mcp` (app/routes/mcp.py): the tools through the protocol, end to end with
the official SDK's own client in both protocol eras, and who is let in.

The client talks to the app in process (httpx2's ASGI transport), so nothing
listens on a port and nothing reaches the network.
"""

from __future__ import annotations

import asyncio
import json

import httpx2
import pytest
from fastapi.testclient import TestClient
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sqlalchemy import select

from app import lan
from app.main import app
from app.models.base import utcnow
from app.models.feeding import Feeding
from app.models.jar import Jar
from app.models.setting import SECRET_SETTINGS
from app.routes.mcp import endpoint
from app.services import demo
from app.services.assistant import server as mcp_server
from app.services.assistant import tools

BASE = "http://127.0.0.1:8420"
INIT = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "Claude Desktop", "version": "9.9"},
    },
}
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def notebook(session):
    assert demo.load(session, utcnow())
    session.commit()
    return session


@pytest.fixture(autouse=True)
def _fresh_visit_note():
    mcp_server.seen.reset()
    yield
    mcp_server.seen.reset()


def run_client(mode: str, work):
    """Run `work(client)` against the app with the SDK's client."""

    async def main():
        async with endpoint.running():
            http = httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=BASE)
            transport = streamable_http_client(f"{BASE}/mcp", http_client=http)
            async with Client(transport, mode=mode) as client:
                return await work(client)

    return asyncio.run(main())


@pytest.fixture
def local() -> TestClient:
    """This computer, as the notebook sees it: a loopback address and host."""
    with TestClient(app, base_url=BASE, client=("127.0.0.1", 50000)) as c:
        yield c


class TestTheProtocol:
    @pytest.mark.parametrize("mode", ["legacy", "2026-07-28"])
    def test_tools_listed_and_called(self, notebook, mode):
        async def work(client):
            listed = await client.list_tools()
            now = await client.call_tool("whats_happening", {})
            return client.protocol_version, listed, now

        version, listed, now = run_client(mode, work)
        assert version == ("2025-11-25" if mode == "legacy" else "2026-07-28")
        assert [one.name for one in listed.tools] == list(tools.REGISTRY)
        by_name = {one.name: one for one in listed.tools}
        assert by_name["get_jar"].annotations.read_only_hint is True
        assert by_name["log_feeding"].annotations.read_only_hint is False
        assert all(one.annotations.destructive_hint is False for one in listed.tools)
        assert by_name["get_jar"].input_schema["required"] == ["jar_id"]
        assert not now.is_error
        said = json.loads(now.content[0].text)
        assert said == now.structured_content
        assert {jar["name"] for jar in said["jars"]} == {"Rye (demo)", "Soviet rye (demo)"}

    def test_a_write_through_the_protocol_lands_in_the_notebook(self, notebook):
        jar = notebook.scalars(select(Jar).where(Jar.name == "Rye (demo)")).one()

        async def work(client):
            return await client.call_tool(
                "log_feeding", {"jar_id": jar.id, "starter": "20 g", "flour": "40 g", "water": "40 g"}
            )

        answer = run_client("2026-07-28", work)
        assert not answer.is_error
        feeding = notebook.get(Feeding, answer.structured_content["feeding_id"])
        assert (feeding.starter_g, feeding.flour_g, feeding.water_g) == (20, 40, 40)
        assert feeding.source == "assistant"

    def test_a_refusal_is_a_tool_error_not_a_crash(self, notebook):
        async def work(client):
            return await client.call_tool("get_jar", {"jar_id": 999})

        answer = run_client("legacy", work)
        assert answer.is_error
        assert "no jar 999" in answer.content[0].text
        assert notebook.scalars(select(Feeding)).all()  # the demo's, untouched

    def test_the_bake_coach_handles_rye_as_rye(self, notebook):
        jar = notebook.scalars(select(Jar).where(Jar.name == "Rye (demo)")).one()
        version = next(
            r for r in tools.call("list_recipes", {}, session=notebook)["recipes"]
            if r["name"] == "Borodinsky (demo)"
        )["version_id"]
        bake = tools.call("plan_bake", {"version_id": version, "jar_id": jar.id}, session=notebook)

        async def work(client):
            listed = await client.list_prompts()
            got = await client.get_prompt("bake_coach", {})
            return listed, got

        listed, got = run_client("legacy", work)
        assert [one.name for one in listed.prompts] == ["bake_coach"]
        text = got.messages[0].content.text
        assert f'"bake_id": {bake["bake_id"]}' in text
        assert "rye dough" in text and "never by a poke test" in text
        assert "one step at a time" in text.lower()

    def test_with_no_bake_the_coach_says_so(self, notebook):
        async def work(client):
            return await client.get_prompt("bake_coach", {})

        got = run_client("2026-07-28", work)
        assert "no bake under way" in got.messages[0].content.text

    def test_the_last_assistant_is_noted(self, notebook, local):
        answer = local.post("/mcp", json=INIT, headers=ACCEPT)
        assert answer.status_code == 200
        assert answer.json()["result"]["serverInfo"]["name"] == "zakvaska"
        name, when = mcp_server.last_client(notebook)
        assert name == "Claude Desktop 9.9" and when


class TestWhoIsLetIn:
    def test_this_computer_is_let_in(self, local):
        assert local.post("/mcp", json=INIT, headers=ACCEPT).status_code == 200

    def test_the_app_starts_the_endpoint_with_itself(self, local):
        assert endpoint.manager is not None

    def test_another_address_is_not(self):
        with TestClient(app, base_url=BASE, client=("192.168.50.7", 50000)) as other:
            assert other.post("/mcp", json=INIT, headers=ACCEPT).status_code == 403

    def test_another_host_name_is_not(self):
        # A website that points its own name at 127.0.0.1 (DNS rebinding).
        with TestClient(app, base_url="http://evil.example:8420", client=("127.0.0.1", 1)) as c:
            assert c.post("/mcp", json=INIT, headers=ACCEPT).status_code == 403

    def test_a_web_page_is_not(self, local):
        refused = local.post("/mcp", json=INIT, headers={**ACCEPT, "Origin": "https://evil.example"})
        assert refused.status_code == 403
        allowed = local.post("/mcp", json=INIT, headers={**ACCEPT, "Origin": "http://localhost:8420"})
        assert allowed.status_code == 200

    def test_a_paired_phone_never_reaches_it(self):
        assert "/mcp" in lan.LOCAL_ONLY

    def test_answering_the_network_wants_the_token(self, session, monkeypatch):
        monkeypatch.setattr(lan, "main_is_open", lambda: True)
        made = mcp_server.token(session)
        with TestClient(app, base_url="http://192.168.50.2:8420", client=("192.168.50.7", 1)) as c:
            missing = c.post("/mcp", json=INIT, headers=ACCEPT)
            assert missing.status_code == 401
            assert missing.headers["www-authenticate"].startswith("Bearer")
            wrong = c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": "Bearer nope"})
            assert wrong.status_code == 401
            right = c.post("/mcp", json=INIT, headers={**ACCEPT, "Authorization": f"Bearer {made}"})
            assert right.status_code == 200
        # This computer too: in that mode nothing gets in without it.
        with TestClient(app, base_url=BASE, client=("127.0.0.1", 1)) as c:
            assert c.post("/mcp", json=INIT, headers=ACCEPT).status_code == 401

    def test_a_new_token_shuts_out_the_old_one(self, session):
        old = mcp_server.token(session)
        assert mcp_server.token(session) == old  # made once, then kept
        new = mcp_server.new_token(session)
        assert new != old
        assert mcp_server.token_matches(session, new)
        assert not mcp_server.token_matches(session, old)

    def test_the_token_is_never_exported(self):
        assert "mcp_token" in SECRET_SETTINGS
