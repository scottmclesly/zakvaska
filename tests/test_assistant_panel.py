"""The assistant panel (app/services/assistant/chat.py, providers.py, undo.py,
app/routes/assistant_panel.py): each provider's own format for tools, the
loop and its cap, Undo, what errors say, and the key kept secret.

Nothing here reaches the network: `providers.http_post` is a script that
answers what each test says a provider would, and records what was sent.
"""

from __future__ import annotations

import json
import logging
import re
import zipfile
from pathlib import Path
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models.assistant_chat import AssistantChat, AssistantMessage
from app.models.bake import Bake
from app.models.base import utcnow
from app.models.enums import BakeStatus
from app.models.feeding import Feeding
from app.models.jar import Jar
from app.services import backup, demo
from app.services import recipes as recipe_service
from app.services.assistant import chat, providers, tools

KEY = "sk-test-0123456789-wxyz"


class Script:
    """Answers each request with the next scripted reply; keeps what was sent."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent: list[dict] = []

    def __call__(self, url, headers, body, timeout):
        self.sent.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
        if not self.replies:
            raise AssertionError("more requests than the script expected")
        status, answer = self.replies.pop(0) if isinstance(self.replies[0], tuple) else (200, self.replies.pop(0))
        return status, json.dumps(answer).encode()


class Always(Script):
    def __call__(self, url, headers, body, timeout):
        self.sent.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
        return 200, json.dumps(self.replies[0]).encode()


@pytest.fixture
def notebook(session):
    assert demo.load(session, utcnow())
    session.commit()
    return session


def setup(session, provider="anthropic", *, key=KEY, base_url="", model=""):
    chat.save_config(
        session, provider=provider, model=model, base_url=base_url, key=key, enabled=True,
    )
    session.commit()


def converse(session, text, *, bake_id=None):
    talk = chat.open_chat(session, bake_id)
    chat.ask(session, talk, text, utcnow())
    session.commit()
    chat.reply(session, talk.id)
    session.expire_all()
    return session.get(AssistantChat, talk.id)


def shown(talk):
    return [(m.role, m.text) for m in talk.messages]


def jar_named(session, name):
    return session.scalars(select(Jar).where(Jar.name == name)).one()


# --- Each provider's own format ----------------------------------------------


ANTHROPIC_CALL = {
    "content": [
        {"type": "thinking", "thinking": "", "signature": "sig-1"},
        {"type": "text", "text": "Looking."},
        {"type": "tool_use", "id": "toolu_1", "name": "list_jars", "input": {}},
    ],
    "stop_reason": "tool_use",
    "usage": {"input_tokens": 1200, "output_tokens": 40},
}
ANTHROPIC_DONE = {
    "content": [{"type": "text", "text": "You have three jars."}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 1500, "output_tokens": 12},
}


class TestAnthropic:
    def test_tools_and_results_in_its_format(self, notebook, monkeypatch):
        script = Script(ANTHROPIC_CALL, ANTHROPIC_DONE)
        monkeypatch.setattr(providers, "http_post", script)
        setup(notebook)
        talk = converse(notebook, "How many jars?")

        first, second = script.sent
        assert first["url"] == "https://api.anthropic.com/v1/messages"
        assert first["headers"]["x-api-key"] == KEY
        assert first["headers"]["anthropic-version"] == providers.ANTHROPIC_VERSION
        body = first["body"]
        assert body["model"] == "claude-sonnet-5-5"
        assert {t["name"] for t in body["tools"]} == set(tools.REGISTRY)
        assert all("input_schema" in t for t in body["tools"])
        assert body["messages"][0]["role"] == "user"
        assert "How many jars?" in body["messages"][0]["content"][0]["text"]
        assert "Kitchen time" in body["messages"][0]["content"][0]["text"]

        # The answer goes back exactly as it came, thinking block and all,
        # then every result in one user message.
        messages = second["body"]["messages"]
        assert messages[1] == {"role": "assistant", "content": ANTHROPIC_CALL["content"]}
        result = messages[2]["content"][0]
        assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_1"
        assert "Rye (demo)" in result["content"]
        assert second["body"]["system"] == first["body"]["system"]

        assert shown(talk) == [
            ("user", "How many jars?"),
            ("assistant", "Looking."),
            ("assistant", "You have three jars."),
        ]
        assert talk.busy_since is None

    def test_the_conversation_carries_on(self, notebook, monkeypatch):
        script = Script(ANTHROPIC_DONE, ANTHROPIC_DONE)
        monkeypatch.setattr(providers, "http_post", script)
        setup(notebook)
        converse(notebook, "One")
        converse(notebook, "Two")
        messages = script.sent[1]["body"]["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant", "user"]
        assert messages[1]["content"] == ANTHROPIC_DONE["content"]


class TestOpenAI:
    def test_responses_api_with_reasoning_carried_back(self, notebook, monkeypatch):
        call = {
            "status": "completed",
            "output": [
                {"type": "reasoning", "id": "rs_1", "encrypted_content": "enc-1", "summary": []},
                {"type": "function_call", "id": "fc_1", "call_id": "call_1",
                 "name": "list_jars", "arguments": "{}"},
            ],
            "usage": {"input_tokens": 900, "output_tokens": 30},
        }
        done = {
            "status": "completed",
            "output": [{"type": "message", "role": "assistant",
                        "content": [{"type": "output_text", "text": "Three jars."}]}],
            "usage": {"input_tokens": 1000, "output_tokens": 8},
        }
        script = Script(call, done)
        monkeypatch.setattr(providers, "http_post", script)
        setup(notebook, "openai")
        talk = converse(notebook, "Jars?")

        first, second = script.sent
        assert first["url"] == "https://api.openai.com/v1/responses"
        assert first["headers"]["Authorization"] == f"Bearer {KEY}"
        body = first["body"]
        assert body["model"] == "gpt-6.2-sol"
        assert body["store"] is False
        assert body["include"] == ["reasoning.encrypted_content"]
        assert body["instructions"]
        tool = body["tools"][0]
        assert tool["type"] == "function" and "parameters" in tool and "function" not in tool

        given = second["body"]["input"]
        assert given[1] == call["output"][0]  # the reasoning item, untouched
        assert given[2] == call["output"][1]
        assert given[3]["type"] == "function_call_output"
        assert given[3]["call_id"] == "call_1"
        assert shown(talk)[-1] == ("assistant", "Three jars.")


class TestGemini:
    def test_generate_content_with_thought_signatures(self, notebook, monkeypatch):
        part = {"functionCall": {"id": "fc-1", "name": "list_jars", "args": {}},
                "thoughtSignature": "ts-1"}
        call = {"candidates": [{"content": {"role": "model", "parts": [part]},
                                "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 800, "candidatesTokenCount": 10}}
        done = {"candidates": [{"content": {"role": "model", "parts": [{"text": "Three."}]},
                                "finishReason": "STOP"}],
                "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 3}}
        script = Script(call, done)
        monkeypatch.setattr(providers, "http_post", script)
        setup(notebook, "gemini")
        talk = converse(notebook, "Jars?")

        first, second = script.sent
        assert first["url"].endswith("/v1beta/models/gemini-3.8-flash:generateContent")
        assert first["headers"]["x-goog-api-key"] == KEY
        declarations = first["body"]["tools"][0]["functionDeclarations"]
        assert all("parametersJsonSchema" in d for d in declarations)
        assert first["body"]["systemInstruction"]["parts"][0]["text"]

        contents = second["body"]["contents"]
        assert contents[1] == {"role": "model", "parts": [part]}  # signature kept
        answer = contents[2]
        assert answer["role"] == "user"
        response = answer["parts"][0]["functionResponse"]
        assert response["id"] == "fc-1" and response["name"] == "list_jars"
        assert "jars" in response["response"]["result"]
        assert shown(talk)[-1] == ("assistant", "Three.")


class TestCompatible:
    def test_chat_completions_at_a_local_server_with_no_key(self, notebook, monkeypatch):
        call = {"choices": [{"finish_reason": "tool_calls", "message": {
            "role": "assistant", "content": None,
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "list_jars", "arguments": "{}"}}]}}],
            "usage": {"prompt_tokens": 500, "completion_tokens": 9}}
        done = {"choices": [{"finish_reason": "stop",
                             "message": {"role": "assistant", "content": "Three jars."}}]}
        script = Script(call, done)
        monkeypatch.setattr(providers, "http_post", script)
        setup(notebook, "compatible", key="", base_url="http://localhost:11434/v1/", model="qwen3")
        talk = converse(notebook, "Jars?")

        first, second = script.sent
        assert first["url"] == "http://localhost:11434/v1/chat/completions"
        assert "Authorization" not in first["headers"]
        body = first["body"]
        assert body["messages"][0]["role"] == "system"
        assert body["tools"][0]["function"]["name"]
        tool_answer = second["body"]["messages"][-1]
        assert tool_answer["role"] == "tool" and tool_answer["tool_call_id"] == "c1"
        assert shown(talk)[-1] == ("assistant", "Three jars.")

    def test_it_needs_an_address(self, session):
        cfg = chat.save_config(
            session, provider="compatible", model="x", base_url="", key="", enabled=True,
        )
        assert cfg.missing == "Give the server's address."
        assert not cfg.ready


# --- The loop, writes and Undo ------------------------------------------------


def anthropic_calls(name, arguments, *, then="Done."):
    return Script(
        {"content": [{"type": "tool_use", "id": "t1", "name": name, "input": arguments}],
         "stop_reason": "tool_use", "usage": {}},
        {"content": [{"type": "text", "text": then}], "stop_reason": "end_turn", "usage": {}},
    )


class TestWrites:
    def test_a_feed_is_logged_shown_and_undone(self, notebook, monkeypatch):
        jar = jar_named(notebook, "Rye (demo)")
        anchor = jar.schedule_anchor_utc
        count = len(jar.feedings)
        script = anthropic_calls(
            "log_feeding", {"jar_id": jar.id, "starter": "20", "flour": "40", "water": "40"},
        )
        monkeypatch.setattr(providers, "http_post", script)
        setup(notebook)
        talk = converse(notebook, "I fed the rye 20/40/40")

        action = next(m for m in talk.messages if m.role == "action")
        assert action.text.startswith("Logged a feed for Rye (demo) at ")
        assert re.search(r"\d{2}:\d{2}$", action.text)
        assert chat.can_undo(action)
        notebook.expire_all()
        fed = notebook.scalars(
            select(Feeding).where(Feeding.jar_id == jar.id).order_by(Feeding.fed_at.desc())
        ).first()
        assert fed.source == "assistant" and fed.flour_g == 40

        chat.undo_action(notebook, action, utcnow())
        notebook.commit()
        notebook.expire_all()
        jar = notebook.get(Jar, jar.id)
        assert len(jar.feedings) == count
        assert jar.schedule_anchor_utc == anchor
        assert notebook.get(AssistantMessage, action.id).undone_at is not None
        assert not chat.can_undo(notebook.get(AssistantMessage, action.id))

    def test_a_feed_with_a_later_one_is_left_alone(self, notebook, monkeypatch):
        jar = jar_named(notebook, "Rye (demo)")
        script = anthropic_calls(
            "log_feeding", {"jar_id": jar.id, "starter": "20", "flour": "40", "water": "40"},
        )
        monkeypatch.setattr(providers, "http_post", script)
        setup(notebook)
        talk = converse(notebook, "fed it")
        action = next(m for m in talk.messages if m.role == "action")
        from app.services import jars as jar_service

        jar_service.log_feeding(
            notebook, notebook.get(Jar, jar.id), fed_at=utcnow(), starter_g=10, flour_g=10, water_g=10,
        )
        notebook.commit()
        from app.services.assistant.undo import UndoError

        with pytest.raises(UndoError, match="later feed"):
            chat.undo_action(notebook, action, utcnow())

    def test_a_note_on_a_jar_is_undone(self, notebook, monkeypatch):
        jar = jar_named(notebook, "Rye (demo)")
        before = len(jar.observations)
        monkeypatch.setattr(providers, "http_post", anthropic_calls(
            "add_note", {"jar_id": jar.id, "text": "Smells of apples"}))
        setup(notebook)
        talk = converse(notebook, "note it smells of apples")
        action = next(m for m in talk.messages if m.role == "action")
        assert action.text == "Noted on Rye (demo)"
        chat.undo_action(notebook, action, utcnow())
        notebook.commit()
        notebook.expire_all()
        assert len(notebook.get(Jar, jar.id).observations) == before

    def test_starting_a_step_is_undone_back_to_planned(self, notebook, monkeypatch):
        version = next(
            r for r in recipe_service.list_recipes(notebook) if r.name == "Borodinsky (demo)"
        ).latest_version
        tomorrow = (utcnow() + timedelta(days=1)).astimezone(tools.context(notebook).tz)
        made = tools.call(
            "plan_bake",
            {"version_id": version.id, "start_at": tomorrow.strftime("%Y-%m-%d %H:%M")},
            session=notebook,
        )
        bake_id = made["bake_id"]
        assert notebook.get(Bake, bake_id).status is BakeStatus.PLANNED
        monkeypatch.setattr(providers, "http_post", anthropic_calls("start_step", {"bake_id": bake_id}))
        setup(notebook)
        talk = converse(notebook, "I've started", bake_id=bake_id)
        action = next(m for m in talk.messages if m.role == "action")
        assert action.text.startswith("Started ")
        notebook.expire_all()
        assert notebook.get(Bake, bake_id).status is BakeStatus.IN_PROGRESS

        chat.undo_action(notebook, action, utcnow())
        notebook.commit()
        notebook.expire_all()
        bake = notebook.get(Bake, bake_id)
        assert bake.status is BakeStatus.PLANNED and bake.started_at is None
        assert all(log.actual_start is None for log in bake.stage_logs)

    def test_a_tool_error_goes_back_to_the_model(self, notebook, monkeypatch):
        script = anthropic_calls("get_jar", {"jar_id": 999999}, then="No such jar.")
        monkeypatch.setattr(providers, "http_post", script)
        setup(notebook)
        talk = converse(notebook, "jar 999999?")
        result = script.sent[1]["body"]["messages"][-1]["content"][0]
        assert result["is_error"] is True and "999999" in result["content"]
        assert shown(talk)[-1] == ("assistant", "No such jar.")

    def test_the_rounds_are_capped(self, notebook, monkeypatch):
        script = Always({"content": [{"type": "tool_use", "id": "t", "name": "list_jars", "input": {}}],
                         "stop_reason": "tool_use", "usage": {}})
        monkeypatch.setattr(providers, "http_post", script)
        setup(notebook)
        talk = converse(notebook, "loop forever")
        assert len(script.sent) == chat.MAX_ROUNDS
        assert "more steps" in shown(talk)[-1][1]
        assert talk.busy_since is None

    def test_usage_is_counted_for_the_month(self, notebook, monkeypatch):
        monkeypatch.setattr(providers, "http_post", Script(ANTHROPIC_CALL, ANTHROPIC_DONE))
        setup(notebook)
        converse(notebook, "jars")
        month = f"{utcnow():%Y-%m}"
        assert chat.usage_for(notebook, month)["claude-sonnet-5-5"] == [2700, 52, 2]


# --- Errors ---------------------------------------------------------------------


class TestErrors:
    @pytest.mark.parametrize(
        ("provider", "status", "answer", "words"),
        [
            ("anthropic", 401, {"type": "error", "error": {"type": "authentication_error",
                                                           "message": "invalid x-api-key"}}, "refused the key"),
            ("openai", 429, {"error": {"message": "Rate limit reached", "type": "requests"}}, "too many requests"),
            ("openai", 429, {"error": {"message": "quota", "type": "insufficient_quota"}}, "out of credit"),
            ("gemini", 400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid.",
                                       "details": [{"reason": "API_KEY_INVALID"}]}}, "refused the key"),
            ("gemini", 429, {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}, "too many requests"),
            ("anthropic", 529, {"type": "error", "error": {"type": "overloaded_error"}}, "having trouble"),
            ("anthropic", 404, {"type": "error", "error": {"type": "not_found_error"}}, "does not know that model"),
        ],
    )
    def test_what_a_failure_says(self, notebook, monkeypatch, provider, status, answer, words):
        monkeypatch.setattr(providers, "http_post", Script((status, answer)))
        setup(notebook, provider)
        talk = converse(notebook, "hello")
        role, text = shown(talk)[-1]
        assert role == "error" and words in text
        assert KEY not in text
        assert talk.busy_since is None

    def test_no_network(self, notebook):
        setup(notebook)  # the suite's http_post says the network is unreachable
        talk = converse(notebook, "hello")
        assert shown(talk)[-1] == ("error", "the suite does not reach the network")

    def test_switched_off_it_says_so(self, notebook):
        chat.save_config(notebook, provider="anthropic", model="", base_url="", key=KEY, enabled=False)
        notebook.commit()
        talk = converse(notebook, "hello")
        assert "not set up" in shown(talk)[-1][1]


# --- The key stays secret -------------------------------------------------------


class TestTheKey:
    def test_never_exported(self, notebook, tmp_path):
        setup(notebook)
        path = tmp_path / "export.zip"
        backup.write_export(path, notebook)
        with zipfile.ZipFile(path) as archive:
            everything = b"".join(archive.read(name) for name in archive.namelist())
        assert KEY.encode() not in everything
        assert b"assistant_key" not in everything

    def test_the_page_shows_only_its_last_four(self, client):
        response = client.post("/settings/assistant/panel", data={
            "provider": "anthropic", "model": "", "base_url": "", "key": KEY, "enabled": "1",
        }, follow_redirects=True)
        assert response.status_code == 200
        assert KEY not in response.text
        assert "…wxyz" in response.text

    def test_a_blank_box_keeps_it_and_the_tick_forgets_it(self, client, session):
        client.post("/settings/assistant/panel", data={"provider": "anthropic", "key": KEY, "enabled": "1"})
        client.post("/settings/assistant/panel", data={"provider": "anthropic", "key": "", "enabled": "1"})
        session.expire_all()
        assert chat.config(session).key == KEY
        client.post("/settings/assistant/panel", data={"provider": "anthropic", "forget_key": "1"})
        session.expire_all()
        assert chat.config(session).key == ""

    def test_never_logged(self, notebook, monkeypatch, caplog):
        def broken(url, headers, body, timeout):
            raise RuntimeError(f"boom {headers}")

        monkeypatch.setattr(providers, "http_post", broken)
        setup(notebook)
        with caplog.at_level(logging.DEBUG):
            talk = converse(notebook, "hello")
        assert shown(talk)[-1][0] == "error"
        assert KEY not in caplog.text
        assert all(KEY not in text for _, text in shown(talk))

    def test_a_bad_key_is_refused(self, client):
        response = client.post("/settings/assistant/panel", data={
            "provider": "anthropic", "key": "short", "enabled": "1",
        })
        assert response.status_code == 400
        assert "does not look like an API key" in response.text


# --- The routes ------------------------------------------------------------------


class TestRoutes:
    def test_the_launcher_is_empty_until_switched_on(self, client):
        assert "assistant-fab" not in client.get("/assistant/launcher").text
        client.post("/settings/assistant/panel", data={"provider": "anthropic", "key": KEY, "enabled": "1"})
        assert "assistant-fab" in client.get("/assistant/launcher").text

    def test_home_and_a_bake_mount_it(self, client, notebook):
        assert "/assistant/launcher" in client.get("/").text
        bake = notebook.scalars(select(Bake)).first()
        page = client.get(f"/bakes/{bake.id}").text
        assert f"/assistant/launcher?bake_id={bake.id}" in page

    def test_ask_and_undo_through_the_pages(self, client, notebook, monkeypatch):
        jar = jar_named(notebook, "Rye (demo)")
        monkeypatch.setattr(providers, "http_post", anthropic_calls(
            "log_feeding", {"jar_id": jar.id, "starter": "20", "flour": "40", "water": "40"},
            then="Logged it."))
        client.post("/settings/assistant/panel", data={"provider": "anthropic", "key": KEY, "enabled": "1"})
        panel = client.get("/assistant/chat").text
        chat_id = int(re.search(r"/assistant/chat/(\d+)/ask", panel).group(1))

        log = client.post(f"/assistant/chat/{chat_id}/ask", data={"text": "fed the rye"}).text
        assert "Logged it." in log and "Logged a feed for Rye (demo)" in log
        message_id = int(re.search(r"/assistant/message/(\d+)/undo", log).group(1))

        undone = client.post(f"/assistant/message/{message_id}/undo").text
        assert "Feed taken back." in undone and "undone" in undone
        assert f"/assistant/message/{message_id}/undo" not in undone

    def test_a_new_conversation_puts_the_old_one_away(self, client, session):
        client.post("/settings/assistant/panel", data={"provider": "anthropic", "key": KEY, "enabled": "1"})
        first = int(re.search(r"/assistant/chat/(\d+)/ask", client.get("/assistant/chat").text).group(1))
        fresh = client.post(f"/assistant/chat/{first}/new").text
        second = int(re.search(r"/assistant/chat/(\d+)/ask", fresh).group(1))
        assert second != first
        session.expire_all()
        assert session.get(AssistantChat, first).archived is True

    def test_check_it(self, client, monkeypatch):
        client.post("/settings/assistant/panel", data={"provider": "anthropic", "key": KEY, "enabled": "1"})
        monkeypatch.setattr(providers, "http_post", Script(
            {"content": [{"type": "text", "text": "It works."}], "stop_reason": "end_turn", "usage": {}}))
        answer = client.post("/settings/assistant/panel/check", headers={"HX-Request": "true"}).text
        assert "It works." in answer
        monkeypatch.setattr(providers, "http_post", Script((401, {"error": {"message": "no"}})))
        answer = client.post("/settings/assistant/panel/check", headers={"HX-Request": "true"}).text
        assert "refused the key" in answer


class TestThePanelLooksLikeTheApp:
    """The drawer uses the stylesheet's own sizes and its own field rule:
    the ask box was once left to the browser's default textarea font."""

    CSS = (Path(__file__).resolve().parents[1] / "app/static/css/app.css").read_text()

    def section(self):
        start = self.CSS.index("/* --- The assistant panel")
        return self.CSS[start:self.CSS.index(".assistant-open .assistant-fab", start)]

    def test_no_sizes_of_its_own(self):
        import re

        sizes = re.findall(r"font-size:\s*([^;]+);", self.section())
        assert sizes and all(s.strip().startswith("var(--text-") for s in sizes), sizes
        for prop, value in re.findall(r"\b(padding|gap|margin|border-radius):\s*([^;]+);", self.section()):
            assert not re.search(r"\b\d+(\.\d+)?(rem|em|px)\b", value), (prop, value)

    def test_the_ask_box_is_the_apps_field(self):
        rule = self.CSS[self.CSS.index(":where(.form, .inline-form"):]
        assert ".assistant-ask)" in rule[: rule.index("{")]

    def test_one_header_row_with_an_x(self, client, session):
        chat.save_config(session, provider="anthropic", model="", base_url="", key=KEY, enabled=True)
        session.commit()
        page = client.get("/assistant/chat").text
        head = page[page.index('<header class="assistant-head">'):page.index("</header>")]
        assert 'aria-label="Close"' in head and "&times;" in head and ">Close<" not in head
        assert "New conversation" in head
        assert 'class="muted assistant-about"' in head and "<br" not in head
