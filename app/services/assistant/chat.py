"""The assistant panel: a conversation inside Zakvaska with a model the
baker brings their own key for.

The loop is the same for every provider (`providers.py` holds the four
formats): the baker's message goes on the conversation, the model is
asked, every tool it calls is run through the same registry the MCP
endpoint serves (`tools.call`), the answers go back, and round it goes
until the model answers in words or `MAX_ROUNDS` is reached. Every write
is marked `source="assistant"` by the tools themselves, and each one is
shown in the panel as a line with an Undo where it can be taken back
(`undo.py`).

A reply is worked out on a background thread with its own database
session, so a page never waits on a model: the panel polls the
conversation until `busy_since` clears.

The key is a secret setting (`assistant_key`, in `SECRET_SETTINGS`): never
logged, never rendered beyond its last four characters, never exported.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.assistant_chat import (
    ROLE_ACTION,
    ROLE_ASSISTANT,
    ROLE_ERROR,
    ROLE_USER,
    AssistantChat,
    AssistantMessage,
)
from app.models.bake import Bake
from app.models.brew import Brew
from app.models.cheese import Cheese
from app.models.base import utcnow
from app.models.jar import Jar
from app.services import settings_store
from app.services.assistant import providers, tools, undo
from app.services.assistant.providers import ProviderError

log = logging.getLogger("zakvaska.assistant")

#: Model calls in one reply, at most. Each tool round is one call.
MAX_ROUNDS = 8
#: A reply still "working" after this long died with its thread.
STALE_AFTER = timedelta(minutes=5)
#: A message from the baker, at most.
MAX_MESSAGE = 4000
#: What a tool may answer, at most, before it is cut short for the model.
MAX_RESULT = 24_000

KEY = "assistant_key"
_KEY_OK = re.compile(r"[!-~]{8,512}")


# --- Settings -----------------------------------------------------------


@dataclass(frozen=True)
class PanelConfig:
    enabled: bool
    provider: str
    model: str
    base_url: str
    key: str

    @property
    def info(self) -> providers.ProviderInfo | None:
        return providers.PROVIDERS.get(self.provider)

    @property
    def model_or_default(self) -> str:
        info = self.info
        return self.model or (info.default_model if info else "")

    @property
    def missing(self) -> str | None:
        """What is still needed before it can be used, or None."""
        info = self.info
        if info is None:
            return "Pick a provider."
        if info.needs_base_url and not self.base_url:
            return "Give the server's address."
        if not self.model_or_default:
            return "Give a model."
        if info.needs_key and not self.key:
            return "Paste an API key."
        return None

    @property
    def ready(self) -> bool:
        return self.enabled and self.missing is None

    @property
    def key_hint(self) -> str:
        return key_hint(self.key)


def key_hint(key: str) -> str:
    """All a page is ever shown of a key: its last four characters."""
    return f"…{key[-4:]}" if len(key) >= 8 else ("set" if key else "")


def config(session: Session) -> PanelConfig:
    get = lambda key: settings_store.get_setting(session, key) or ""  # noqa: E731
    return PanelConfig(
        enabled=get("assistant_enabled") == "1",
        provider=get("assistant_provider") or "anthropic",
        model=get("assistant_model").strip(),
        base_url=get("assistant_base_url").strip(),
        key=get(KEY),
    )


class ConfigError(ValueError):
    """A setting the baker gave cannot be used. The message says why."""


def save_config(
    session: Session,
    *,
    provider: str,
    model: str,
    base_url: str,
    key: str | None,
    enabled: bool,
    forget_key: bool = False,
    nudges: bool | None = None,
    nudge_cap: int | None = None,
) -> PanelConfig:
    """Keep the panel's settings. A blank `key` keeps the one stored."""
    if provider not in providers.PROVIDERS:
        raise ConfigError("Pick one of the providers.")
    model = model.strip()
    if len(model) > 120 or any(ch.isspace() for ch in model):
        raise ConfigError("A model id is one word, like claude-sonnet-5-5.")
    base_url = base_url.strip().rstrip("/")
    if base_url:
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.query:
            raise ConfigError("The server's address starts with http:// or https://.")
    key = (key or "").strip()
    if key and not _KEY_OK.fullmatch(key):
        raise ConfigError("That does not look like an API key: paste it again, all of it.")
    settings_store.set_setting(session, "assistant_provider", provider)
    settings_store.set_setting(session, "assistant_model", model)
    settings_store.set_setting(session, "assistant_base_url", base_url)
    if forget_key:
        settings_store.set_setting(session, KEY, "")
    elif key:
        settings_store.set_setting(session, KEY, key)
    settings_store.set_setting(session, "assistant_enabled", "1" if enabled else "0")
    if nudges is not None:
        settings_store.set_setting(session, "assistant_nudges", "1" if nudges else "0")
    if nudge_cap is not None:
        settings_store.set_setting(session, "assistant_nudge_cap", str(nudge_cap))
    return config(session)


def provider_for(cfg: PanelConfig) -> providers.Provider:
    return providers.make(
        cfg.provider, api_key=cfg.key, model=cfg.model_or_default, base_url=cfg.base_url
    )


def check(cfg: PanelConfig) -> str:
    """One small request with no tools, to see that the key and model work.

    Answers what the model said; raises ProviderError otherwise.
    """
    provider = provider_for(cfg)
    turn = provider.ask(
        system="Answer in at most five words.",
        wire=provider.user("Say that the connection works."),
        tools=[],
    )
    return turn.text or "(an empty answer, but the connection works)"


# --- Usage --------------------------------------------------------------

USAGE = "assistant_usage"


def record_usage(session: Session, model: str, turn: providers.Turn, now: datetime) -> None:
    """Tokens spent, by month and model, for the estimate on the settings page."""
    try:
        usage = json.loads(settings_store.get_setting(session, USAGE) or "{}")
    except ValueError:
        usage = {}
    if not isinstance(usage, dict):
        usage = {}
    month = usage.setdefault(f"{now:%Y-%m}", {})
    row = month.setdefault(model or "?", [0, 0, 0])
    row[0] += turn.input_tokens
    row[1] += turn.output_tokens
    row[2] += 1
    # A year is enough to say what it costs.
    for old in sorted(usage)[:-12]:
        usage.pop(old, None)
    settings_store.set_setting(session, USAGE, json.dumps(usage, sort_keys=True))


def usage_for(session: Session, month: str) -> dict[str, list[int]]:
    try:
        usage = json.loads(settings_store.get_setting(session, USAGE) or "{}")
    except ValueError:
        return {}
    found = usage.get(month) if isinstance(usage, dict) else None
    return found if isinstance(found, dict) else {}


# --- Conversations --------------------------------------------------------


def current(
    session: Session, bake_id: int | None, brew_id: int | None = None, cheese_id: int | None = None
) -> AssistantChat | None:
    query = select(AssistantChat).where(AssistantChat.archived.is_(False))
    query = query.where(
        AssistantChat.bake_id.is_not_distinct_from(bake_id),
        AssistantChat.brew_id.is_not_distinct_from(brew_id),
        AssistantChat.cheese_id.is_not_distinct_from(cheese_id),
    )
    return session.scalar(query.order_by(AssistantChat.id.desc()).limit(1))


def open_chat(
    session: Session, bake_id: int | None, brew_id: int | None = None, cheese_id: int | None = None
) -> AssistantChat:
    """The conversation for this bake, brew or cheese (or the general one),
    made if need be."""
    if bake_id is not None and session.get(Bake, bake_id) is None:
        bake_id = None
    if brew_id is not None and (bake_id is not None or session.get(Brew, brew_id) is None):
        brew_id = None
    if cheese_id is not None and (
        bake_id is not None or brew_id is not None or session.get(Cheese, cheese_id) is None
    ):
        cheese_id = None
    found = current(session, bake_id, brew_id, cheese_id)
    if found is None:
        found = AssistantChat(bake_id=bake_id, brew_id=brew_id, cheese_id=cheese_id, updated_at=utcnow())
        session.add(found)
        session.flush()
    return found


def new_chat(session: Session, chat: AssistantChat) -> AssistantChat:
    """Put this conversation away (never deleted) and start a fresh one."""
    chat.archived = True
    session.flush()
    return open_chat(session, chat.bake_id, chat.brew_id, chat.cheese_id)


def is_busy(chat: AssistantChat, now: datetime) -> bool:
    return chat.busy_since is not None and now - chat.busy_since < STALE_AFTER


class Busy(Exception):
    """A reply is still being worked out."""


def ask(session: Session, chat: AssistantChat, text: str, now: datetime) -> AssistantMessage:
    """Put the baker's message on the conversation and mark it busy.

    The reply is worked out by `spawn(chat.id)` once this is committed.
    """
    text = text.strip()
    if not text:
        raise ValueError("Write something to ask.")
    if len(text) > MAX_MESSAGE:
        raise ValueError(f"A message is at most {MAX_MESSAGE} characters.")
    if is_busy(chat, now):
        raise Busy()
    message = AssistantMessage(chat=chat, role=ROLE_USER, text=text, created_at=now)
    session.add(message)
    chat.busy_since = now
    chat.updated_at = now
    session.flush()
    return message


def _run_in_thread(chat_id: int) -> None:
    def work() -> None:
        from app.db import get_sessionmaker

        with get_sessionmaker()() as session:
            reply(session, chat_id)

    threading.Thread(target=work, name="assistant-reply", daemon=True).start()


#: How a reply is started. Tests replace it to run in line.
spawn: Callable[[int], None] = _run_in_thread


# --- The system prompt ------------------------------------------------------


_SYSTEM = """\
You are the assistant inside Zakvaska, the baker's own lab notebook for \
sourdough: starter jars, their feeds, recipes in baker's percentages, and \
bakes followed step by step. You work through the notebook's tools, which \
read and write the notebook directly. Never invent a number the tools can \
give you: look it up.

How to help:
- One step at a time. Say what to do now, with amounts in the units the \
notebook shows ({weight} and {temp}), and when to come back, as a clock time \
in the kitchen ({tz}). Do not walk through later steps until they come up.
- Write only what the baker has told you happened: tick a step with \
start_step or finish_step when they say it began or ended, log a feed with \
log_feeding when they say they fed a jar. Ask when it is unclear which jar, \
bake or amount. Each write shows in the panel with an Undo.
- When a levain rise ends, ask whether it was at its peak and record it with \
answer_peak. Call hints_for_step for the notebook's own tips.
- Rye is not wheat. A dough half or more rye is a sticky paste: no kneading, \
folds, stretching, pre-shaping or poke test; smooth it with a wet hand, judge \
the proof by cracks and volume, and let the loaf rest before cutting (a rye \
usually wants a day). get_bake says which dough it is.
- Kvas is a drink fermented from rye, not a loaf: get_brew says how a brew is \
doing. You can read a brew but not write to it, so when the baker did or \
tasted something, tell them which button on the brew's page to press.
- Cheese here is fresh cheese, set by souring, by rennet or by hot milk and \
an acid, and kefir: get_cheese says how a batch is doing and what sets it. It \
is read only too. Salt is worked out from the drained curd's weight, never \
from the milk. How much rennet to use is on its own packet.
- Short answers: the baker may be reading with flour on their hands. Plain \
words, no tables.
"""


def system_prompt(session: Session, chat: AssistantChat) -> str:
    ctx = tools.context(session)
    temp = "°F" if ctx.temp_unit == "F" else "°C"
    text = _SYSTEM.format(weight=ctx.weight_unit, temp=temp, tz=ctx.tz.key)
    if chat.bake_id is not None:
        bake = session.get(Bake, chat.bake_id)
        if bake is not None:
            text += (
                f"\nThis conversation is about bake {bake.id}. Start from get_bake "
                f"with bake_id {bake.id} when you need its state.\n"
            )
    if chat.brew_id is not None:
        text += (
            f"\nThis conversation is about kvas brew {chat.brew_id}. Start from "
            f"get_brew with brew_id {chat.brew_id} when you need its state.\n"
        )
    if chat.cheese_id is not None:
        text += (
            f"\nThis conversation is about cheese or kefir batch {chat.cheese_id}. Start from "
            f"get_cheese with cheese_id {chat.cheese_id} when you need its state.\n"
        )
    return text


def _stamp(session: Session, chat: AssistantChat, now: datetime) -> str:
    """The time, put on each message from the baker (the system prompt
    stays the same for the whole conversation, as some providers need)."""
    ctx = tools.context(session, now)
    local = now.astimezone(ctx.tz)
    return f"[Kitchen time: {local:%a %d %b %Y, %H:%M}]"


# --- The wire -------------------------------------------------------------


def _load_wire(chat: AssistantChat, cfg: PanelConfig) -> dict[str, Any] | None:
    if (
        chat.wire_json
        and chat.wire_provider == cfg.provider
        and chat.wire_model == cfg.model_or_default
    ):
        try:
            wire = json.loads(chat.wire_json)
        except ValueError:
            return None
        if isinstance(wire, dict) and isinstance(wire.get("messages"), list):
            return wire
    return None


def _rebuild(
    session: Session,
    chat: AssistantChat,
    provider: providers.Provider,
    shown: list[AssistantMessage],
) -> dict[str, Any]:
    """The conversation from what the panel shows, for a provider or model
    that has not seen it: the words both ways, and each write as a line."""
    messages: list[Any] = []
    for one in shown:
        if one.role == ROLE_USER:
            messages += provider.user(one.text)
        elif one.role in (ROLE_ASSISTANT,) and one.text:
            messages += provider.assistant(one.text)
        elif one.role == ROLE_ACTION:
            note = f"(Earlier in this conversation you did this: {one.text}"
            note += ", since undone.)" if one.undone_at else ".)"
            messages += provider.user(note)
    return {"system": system_prompt(session, chat), "messages": messages}


def _save_wire(chat: AssistantChat, cfg: PanelConfig, wire: dict[str, Any]) -> None:
    chat.wire_provider = cfg.provider
    chat.wire_model = cfg.model_or_default
    chat.wire_json = json.dumps(wire, ensure_ascii=False)


# --- One reply -------------------------------------------------------------


def tool_specs() -> list[providers.ToolSpec]:
    return [
        providers.ToolSpec(one.name, one.description, one.input_schema)
        for one in tools.REGISTRY.values()
    ]


def reply(session: Session, chat_id: int, *, now: Callable[[], datetime] = utcnow) -> None:
    """Work out the answer to the newest message. Never raises."""
    chat = session.get(AssistantChat, chat_id)
    if chat is None:
        return
    try:
        _reply(session, chat, now)
    except ProviderError as exc:
        session.rollback()
        _say(session, chat, ROLE_ERROR, str(exc), now())
    except Exception:  # noqa: BLE001 - the panel must always come back
        session.rollback()
        _log_fault(session, "assistant reply failed")
        _say(session, chat, ROLE_ERROR, "Something went wrong working that out. Try again.", now())
    finally:
        chat = session.get(AssistantChat, chat_id)
        if chat is not None:
            chat.busy_since = None
            chat.updated_at = now()
            session.commit()


def _log_fault(session: Session, what: str) -> None:
    """Log the traceback with the key taken out of it: an exception can
    carry a request's headers in its message."""
    text = traceback.format_exc()
    try:
        secret = settings_store.get_setting(session, KEY) or ""
    except Exception:  # noqa: BLE001 - a broken session must not hide the fault
        secret = ""
    log.error("%s\n%s", what, redact(text, secret))


def redact(text: str, secret: str) -> str:
    return text.replace(secret, "***") if secret else text


def _say(session: Session, chat: AssistantChat, role: str, text: str, when: datetime) -> AssistantMessage:
    message = AssistantMessage(chat_id=chat.id, role=role, text=text, created_at=when)
    session.add(message)
    session.commit()
    return message


def _reply(session: Session, chat: AssistantChat, now: Callable[[], datetime]) -> None:
    cfg = config(session)
    if not cfg.ready:
        raise ProviderError(
            "The assistant is not set up: see Settings → AI assistant.", "model"
        )
    provider = provider_for(cfg)
    shown = list(chat.messages)
    newest = next((m for m in reversed(shown) if m.role == ROLE_USER), None)
    if newest is None:
        return

    wire = _load_wire(chat, cfg)
    if wire is None:
        # Everything before the newest message; the newest goes on below.
        before = [m for m in shown if m.id < newest.id]
        wire = _rebuild(session, chat, provider, before)
    wire["messages"] += provider.user(f"{_stamp(session, chat, now())}\n{newest.text}")
    _save_wire(chat, cfg, wire)
    session.commit()

    specs = tool_specs()
    for _round in range(MAX_ROUNDS):
        turn = provider.ask(system=wire["system"], wire=wire["messages"], tools=specs)
        record_usage(session, cfg.model_or_default, turn, now())
        wire["messages"] += turn.append
        if turn.text and turn.calls:
            # Words said on the way to a tool call are shown as they come.
            _say(session, chat, ROLE_ASSISTANT, turn.text, now())
        if not turn.calls:
            _save_wire(chat, cfg, wire)
            session.commit()
            text = turn.text
            if turn.refused and not text:
                text = "The model declined to answer that."
            elif turn.truncated:
                text = (text + "\n\n(cut short)").strip()
            if text:
                _say(session, chat, ROLE_ASSISTANT, text, now())
            elif not turn.text:
                _say(session, chat, ROLE_ASSISTANT, "(no answer)", now())
            return
        results = [_run_tool(session, chat, call, now()) for call in turn.calls]
        wire["messages"] += provider.results(results)
        # Saved only here, where every call has its answer: a conversation
        # sent back with a call and no answer is refused by every provider.
        _save_wire(chat, cfg, wire)
        session.commit()
    _say(
        session,
        chat,
        ROLE_ASSISTANT,
        "That took more steps than I am allowed in one go. Ask again to carry on.",
        now(),
    )


def _run_tool(
    session: Session, chat: AssistantChat, call: providers.Call, when: datetime
) -> providers.Result:
    if call.bad_arguments:
        return providers.Result(call, json.dumps({"error": call.bad_arguments}), True)
    found = tools.REGISTRY.get(call.name)
    snapshot = None
    if found is not None and not found.read_only:
        snapshot = undo.before(session, call.name, call.arguments)
    try:
        result = tools.call(call.name, call.arguments, session=session, now=when)
    except tools.ToolError as exc:
        return providers.Result(call, json.dumps({"error": str(exc)}), True)
    except Exception:  # noqa: BLE001 - a fault in one tool is told to the model
        session.rollback()
        _log_fault(session, f"assistant tool {call.name} failed")
        return providers.Result(call, json.dumps({"error": "That tool failed."}), True)
    if found is not None and not found.read_only:
        _note_action(session, chat, call, snapshot, result, when)
    output = json.dumps(result, ensure_ascii=False, default=str)
    if len(output) > MAX_RESULT:
        output = output[:MAX_RESULT] + ' …"(cut short)"'
    return providers.Result(call, output)


def _note_action(
    session: Session,
    chat: AssistantChat,
    call: providers.Call,
    snapshot: dict[str, Any] | None,
    result: dict[str, Any],
    when: datetime,
) -> None:
    label = action_label(session, call.name, call.arguments, result)
    if label is None:
        return
    taken = undo.record(session, call.name, snapshot, result)
    payload = {"tool": call.name, "arguments": call.arguments, "undo": taken}
    message = AssistantMessage(
        chat_id=chat.id,
        role=ROLE_ACTION,
        text=label,
        action_json=json.dumps(payload, ensure_ascii=False, default=str),
        created_at=when,
    )
    session.add(message)
    session.commit()


def _clock(session: Session, moment: str | None) -> str:
    """'Thu 10 Dec 19:32 (5 min ago)' as just '19:32'."""
    if not moment:
        return ""
    match = re.search(r"\d{1,2}:\d{2}", moment)
    return match.group(0) if match else moment


def action_label(
    session: Session, name: str, args: dict[str, Any], result: dict[str, Any]
) -> str | None:
    """The one line a write is shown as, or None if nothing was written."""
    def jar_name() -> str:
        jar = session.get(Jar, args.get("jar_id")) if isinstance(args.get("jar_id"), int) else None
        return jar.name if jar is not None else "a jar"

    step = result.get("step") if isinstance(result.get("step"), dict) else {}
    step_name = step.get("name") or "a step"
    if name == "log_feeding":
        if not result.get("logged"):
            return None
        return f"Logged a feed for {jar_name()} at {_clock(session, result.get('fed'))}"
    if name == "start_step":
        return f"Started {step_name}" if result.get("step_started") else None
    if name == "finish_step":
        return f"Finished {step_name}" if result.get("step_finished") else None
    if name == "answer_peak":
        peak = "at its peak" if step.get("at_peak") else "not at its peak"
        return f"Recorded the levain as {peak}"
    if name == "add_note":
        if result.get("observation_id") is not None:
            return f"Noted on {jar_name()}" + (" (at its peak)" if result.get("peaked") else "")
        return f"Noted on {step_name}"
    if name.startswith("edit_") and result.get("edited"):
        return _edit_label(session, name, result)
    if name == "replan_bake":
        return "Re-planned the rest of the bake from now"
    if name == "plan_bake":
        return "Planned a bake"
    if name == "snooze_alert":
        return f"Snoozed “{result.get('what', 'an alert')}”"
    if name == "dismiss_alert":
        return f"Dismissed “{result.get('what', 'an alert')}”"
    return f"Ran {name}"


def _edit_label(session: Session, name: str, result: dict[str, Any]) -> str:
    """"Changed feed 85 (Old Rye): flour type bread flour → whole rye"."""
    what = {
        "edit_feeding": f"feed {result.get('feeding_id')} ({result.get('jar')})",
        "edit_note": f"a note on {result.get('jar')}",
        "edit_step": f"{(result.get('step') or {}).get('name', 'a step')}",
        "edit_bake_result": f"the result of {result.get('bake')}",
        "edit_jar": f"{result.get('jar')}",
    }.get(name)
    if name == "edit_recipe":
        return (
            f"Saved {result.get('recipe')} as v{result.get('new_version')}"
            f" (v{result.get('previous_version')} kept)"
        )
    changed = result.get("changed") or {}
    if not changed:
        return f"Checked {what}: nothing to change"
    parts = []
    for key, change in list(changed.items())[:3]:
        label = key.replace("_", " ")
        old = _short(change.get("from"))
        new = _short(change.get("to"))
        parts.append(f"{label} {old} → {new}")
    more = f" and {len(changed) - 3} more" if len(changed) > 3 else ""
    return f"Changed {what}: " + "; ".join(parts) + more


def _short(value: Any) -> str:
    if value in (None, ""):
        return "none"
    text = str(value)
    text = re.sub(r" \((?:in |)[^)]*(?:ago|from now|now)\)$", "", text)
    return text if len(text) <= 40 else text[:39] + "…"


def action_of(message: AssistantMessage) -> dict[str, Any]:
    try:
        found = json.loads(message.action_json or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def can_undo(message: AssistantMessage) -> bool:
    return (
        message.role == ROLE_ACTION
        and message.undone_at is None
        and bool(action_of(message).get("undo"))
    )


def undo_action(session: Session, message: AssistantMessage, now: datetime) -> undo.Undone:
    """Take back one write the panel shows. Raises undo.UndoError."""
    if not can_undo(message):
        raise undo.UndoError("That cannot be undone here.")
    done = undo.undo(session, action_of(message)["undo"], now)
    message.undone_at = now
    session.flush()
    return done


def about_label(session: Session, chat: AssistantChat) -> str | None:
    if chat.brew_id is not None:
        brew = session.get(Brew, chat.brew_id)
        return brew.label if brew is not None else None
    if chat.cheese_id is not None:
        cheese = session.get(Cheese, chat.cheese_id)
        return cheese.label if cheese is not None else None
    if chat.bake_id is None:
        return None
    bake = session.get(Bake, chat.bake_id)
    if bake is None:
        return None
    return f"{bake.version.recipe.name}" if bake.version and bake.version.recipe else f"Bake {bake.id}"


__all__ = [
    "Busy",
    "ConfigError",
    "PanelConfig",
    "ask",
    "check",
    "config",
    "new_chat",
    "open_chat",
    "reply",
    "save_config",
    "spawn",
    "undo_action",
]

