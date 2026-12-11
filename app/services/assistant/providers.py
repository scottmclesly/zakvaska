"""The model providers the assistant panel can talk to, over plain urllib.

Four ways of asking, each in the provider's own format for tools:

- **Anthropic**: the Messages API (`POST /v1/messages`).
- **OpenAI**: the Responses API (`POST /v1/responses`), which OpenAI's
  current models need for tool calling. Stateless (`store: false`), with
  the reasoning items carried back encrypted, as OpenAI's docs ask.
- **Google Gemini**: `generateContent` on the Gemini API, with an API key.
- **OpenAI-compatible**: Chat Completions at a base URL the baker gives:
  OpenRouter, or Ollama and LM Studio on this computer with no key.

Nothing here knows about the notebook. A provider is given the tools as
plain JSON Schema and the conversation so far, in its own format (the
"wire"), and answers one `Turn`: the text, the tool calls, what to append
to the wire, and the tokens spent. The wire is only ever appended to:
what a provider answered goes back to it exactly as it came, which is what
Anthropic's thinking blocks, OpenAI's reasoning items and Gemini's thought
signatures all require.

Like the ntfy push (`push.py`) it is fenced in: off until the baker
switches it on, one function that touches the network (`http_post`, which
tests replace), a timeout, and an error that says what happened in words
fit to show and holds nothing of the request, so never the key.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from app import __version__
from app.services import tls

#: How long one request may take. A model working through a tool call can
#: be slow; the panel waits on a background thread, never on a page.
TIMEOUT_S = 90
#: Room for an answer. Replies are meant to be short; this is a ceiling.
MAX_OUTPUT_TOKENS = 4096
#: Anthropic's API version header.
ANTHROPIC_VERSION = "2026-10-21"


class ProviderError(Exception):
    """A request did not work. `str()` is fit to show the baker.

    `kind` is one of: key, rate, quota, network, model, server, other.
    """

    def __init__(self, message: str, kind: str = "other") -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class ProviderInfo:
    key: str
    name: str
    #: Offered in the model box; any other id may be typed.
    models: tuple[str, ...]
    default_model: str
    needs_key: bool = True
    needs_base_url: bool = False
    key_help: str = ""
    #: Where the model ids came from, for the docs.
    docs: str = ""
    #: What the panel calls it, in its small print.
    short: str = ""


PROVIDERS: dict[str, ProviderInfo] = {
    "anthropic": ProviderInfo(
        key="anthropic",
        name="Anthropic (Claude)",
        models=("claude-sonnet-5-5", "claude-opus-5-5", "claude-haiku-5-5"),
        default_model="claude-sonnet-5-5",
        key_help="An API key from platform.claude.com (Settings → API keys).",
        docs="https://platform.claude.com/docs/en/about-claude/models/overview",
        short="Claude",
    ),
    "openai": ProviderInfo(
        key="openai",
        name="OpenAI",
        models=("gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra", "gpt-6-luna"),
        default_model="gpt-6.2-sol",
        key_help="An API key from platform.openai.com (API keys).",
        docs="https://developers.openai.com/api/docs/models",
        short="OpenAI",
    ),
    "gemini": ProviderInfo(
        key="gemini",
        name="Google Gemini",
        models=("gemini-3.8-flash", "gemini-4-hydrogen", "gemini-3.6-flash", "gemini-3.5-flash-lite"),
        default_model="gemini-3.8-flash",
        key_help="An API key from Google AI Studio (aistudio.google.com, Get API key).",
        docs="https://aistudio.google.com/docs/models.md",
        short="Gemini",
    ),
    "compatible": ProviderInfo(
        key="compatible",
        name="OpenAI-compatible (OpenRouter, Ollama, LM Studio)",
        models=(),
        default_model="",
        needs_key=False,
        needs_base_url=True,
        key_help="OpenRouter wants its key; Ollama and LM Studio on this computer want none.",
        docs="https://docs.ollama.com/api/openai-compatibility",
        short="your server",
    ),
}

#: US dollars per million tokens, (in, out), from each provider's own price
#: list; for the estimate on the settings page only. A model not here has
#: no estimate. Checked 2026-12-10: platform.claude.com pricing,
#: developers.openai.com/api/docs/pricing (up to 272K input),
#: aistudio.google.com/docs/pricing (the two Flash models double on
#: 2027-01-01).
PRICES: dict[str, tuple[float, float]] = {
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "gpt-6.2-sol": (2.00, 10.00),
    "gpt-6.2-astra": (8.00, 40.00),
    "gpt-6.1-terra": (1.00, 5.00),
    "gpt-6-luna": (0.10, 0.50),
    "gemini-3.8-flash": (0.75, 3.75),
    "gemini-4-hydrogen": (1.50, 7.50),
    "gemini-3.6-flash": (0.75, 3.75),
    "gemini-3.5-flash-lite": (0.30, 2.50),
}

#: Base URLs offered for the compatible provider.
COMPATIBLE_BASES = (
    ("OpenRouter", "https://openrouter.ai/api/v1"),
    ("Ollama on this computer", "http://localhost:11434/v1"),
    ("LM Studio on this computer", "http://localhost:1234/v1"),
)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict[str, Any]


@dataclass(frozen=True)
class Call:
    id: str
    name: str
    arguments: dict[str, Any]
    #: The arguments could not be read as a JSON object.
    bad_arguments: str | None = None


@dataclass
class Turn:
    text: str = ""
    calls: list[Call] = field(default_factory=list)
    #: Appended to the wire as it stands, before any tool results.
    append: list[Any] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0
    #: Why it stopped, in the provider's own word.
    stop: str = ""
    #: The answer ran out of room before it was finished.
    truncated: bool = False
    refused: bool = False


@dataclass(frozen=True)
class Result:
    call: Call
    #: What the tool answered, as JSON text.
    output: str
    is_error: bool = False


# --- The network ---------------------------------------------------------


def http_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
    """The one function that touches the network. Tests replace it.

    Answers (status, body) for any HTTP answer, error statuses included.
    Raises ProviderError only when there was no answer at all.
    """
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    context = tls.context() if url.startswith("https:") else None
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, exc.read()
        except OSError:
            return exc.code, b""
    except (TimeoutError, socket.timeout):
        raise ProviderError(f"No answer within {timeout:g} seconds.", "network") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise ProviderError(f"No answer within {timeout:g} seconds.", "network") from None
        raise ProviderError(
            f"Could not reach {_host(url)}: check the network, or that the server is running.",
            "network",
        ) from None
    except (OSError, ValueError):
        raise ProviderError(f"Could not reach {_host(url)}.", "network") from None


def _host(url: str) -> str:
    return urlsplit(url).netloc or url


def _post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    who: str,
    timeout: float = TIMEOUT_S,
) -> dict[str, Any]:
    headers = {
        "Content-Type": "application/json",
        "User-Agent": f"Zakvaska/{__version__}",
        **headers,
    }
    status, raw = http_post(url, headers, json.dumps(payload).encode("utf-8"), timeout)
    try:
        answer = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, ValueError):
        answer = {}
    if status >= 400 or not isinstance(answer, dict):
        raise _status_error(status, answer if isinstance(answer, dict) else {}, who)
    return answer


def _error_text(answer: dict[str, Any]) -> str:
    error = answer.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        if isinstance(message, str):
            return message[:240]
    if isinstance(error, str):
        return error[:240]
    return ""


def _status_error(status: int, answer: dict[str, Any], who: str) -> ProviderError:
    said = _error_text(answer)
    error = answer.get("error") if isinstance(answer.get("error"), dict) else {}
    reasons = json.dumps(error.get("details", "")) if error else ""
    if status in (401, 403) or "API_KEY_INVALID" in reasons:
        return ProviderError(
            f"{who} refused the key ({status}). Check it on Settings → AI assistant.", "key"
        )
    if status == 402 or "insufficient_quota" in json.dumps(error):
        return ProviderError(
            f"{who} says the account is out of credit ({status}). Top it up, then try again.",
            "quota",
        )
    if status == 429:
        return ProviderError(
            f"{who} says too many requests just now (429). Wait a minute and try again.", "rate"
        )
    if status == 404:
        return ProviderError(
            f"{who} does not know that model or address (404). Check the model on Settings → AI assistant.",
            "model",
        )
    if status >= 500:
        return ProviderError(f"{who} is having trouble ({status}). Try again in a little while.", "server")
    tail = f": {said}" if said else ""
    return ProviderError(f"{who} answered {status}{tail}", "other")


def _json_args(raw: Any) -> tuple[dict[str, Any], str | None]:
    if isinstance(raw, dict):
        return raw, None
    if raw in (None, ""):
        return {}, None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}, "The arguments were not valid JSON."
    if not isinstance(value, dict):
        return {}, "The arguments must be a JSON object."
    return value, None


# --- The providers ---------------------------------------------------------


class Provider:
    """One provider's format. `wire` is a list of its own messages."""

    key = ""
    name = ""

    def __init__(self, *, api_key: str, model: str, base_url: str = "") -> None:
        #: Seconds one request may take; a nudge asks for less.
        self.timeout: float = TIMEOUT_S
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")

    def user(self, text: str) -> list[Any]:
        """What a message from the baker adds to the wire."""
        raise NotImplementedError

    def assistant(self, text: str) -> list[Any]:
        """An earlier answer, rebuilt from what the panel showed."""
        raise NotImplementedError

    def results(self, results: list[Result]) -> list[Any]:
        """What the tools' answers add to the wire."""
        raise NotImplementedError

    def ask(self, *, system: str, wire: list[Any], tools: list[ToolSpec]) -> Turn:
        raise NotImplementedError


class Anthropic(Provider):
    key = "anthropic"
    name = "Anthropic"
    url = "https://api.anthropic.com/v1/messages"

    def user(self, text: str) -> list[Any]:
        return [{"role": "user", "content": [{"type": "text", "text": text}]}]

    def assistant(self, text: str) -> list[Any]:
        return [{"role": "assistant", "content": [{"type": "text", "text": text}]}]

    def results(self, results: list[Result]) -> list[Any]:
        # Every result in one user message: splitting them teaches the
        # model not to call tools side by side.
        return [{
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": one.call.id,
                    "content": one.output,
                    **({"is_error": True} if one.is_error else {}),
                }
                for one in results
            ],
        }]

    def ask(self, *, system: str, wire: list[Any], tools: list[ToolSpec]) -> Turn:
        payload = {
            "model": self.model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": system,
            "messages": wire,
            "tools": [
                {"name": one.name, "description": one.description, "input_schema": one.schema}
                for one in tools
            ],
        }
        answer = _post(
            self.url,
            {"x-api-key": self.api_key, "anthropic-version": ANTHROPIC_VERSION},
            payload,
            self.name,
            self.timeout,
        )
        content = answer.get("content") or []
        turn = Turn(stop=str(answer.get("stop_reason") or ""))
        # The whole answer goes back as it came: thinking blocks included.
        turn.append = [{"role": "assistant", "content": content}]
        texts = []
        for block in content:
            if block.get("type") == "text":
                texts.append(block.get("text", ""))
            elif block.get("type") == "tool_use":
                args, bad = _json_args(block.get("input"))
                turn.calls.append(Call(block.get("id", ""), block.get("name", ""), args, bad))
        turn.text = "\n\n".join(t for t in texts if t).strip()
        usage = answer.get("usage") or {}
        turn.input_tokens = int(usage.get("input_tokens") or 0) + int(
            usage.get("cache_read_input_tokens") or 0
        ) + int(usage.get("cache_creation_input_tokens") or 0)
        turn.output_tokens = int(usage.get("output_tokens") or 0)
        turn.truncated = turn.stop == "max_tokens"
        turn.refused = turn.stop == "refusal"
        return turn


class OpenAI(Provider):
    key = "openai"
    name = "OpenAI"
    url = "https://api.openai.com/v1/responses"

    def user(self, text: str) -> list[Any]:
        return [{"role": "user", "content": [{"type": "input_text", "text": text}]}]

    def assistant(self, text: str) -> list[Any]:
        return [{"role": "assistant", "content": text}]

    def results(self, results: list[Result]) -> list[Any]:
        return [
            {"type": "function_call_output", "call_id": one.call.id, "output": one.output}
            for one in results
        ]

    def ask(self, *, system: str, wire: list[Any], tools: list[ToolSpec]) -> Turn:
        payload = {
            "model": self.model,
            "instructions": system,
            "input": wire,
            "tools": [
                {
                    "type": "function",
                    "name": one.name,
                    "description": one.description,
                    "parameters": one.schema,
                    "strict": False,
                }
                for one in tools
            ],
            "max_output_tokens": MAX_OUTPUT_TOKENS,
            "store": False,
            "include": ["reasoning.encrypted_content"],
        }
        answer = _post(
            self.url, {"Authorization": f"Bearer {self.api_key}"}, payload, self.name, self.timeout
        )
        output = answer.get("output") or []
        turn = Turn(stop=str(answer.get("status") or ""))
        turn.append = list(output)
        texts = []
        for item in output:
            kind = item.get("type")
            if kind == "message":
                for part in item.get("content") or []:
                    if part.get("type") == "output_text":
                        texts.append(part.get("text", ""))
                    elif part.get("type") == "refusal":
                        turn.refused = True
                        texts.append(part.get("refusal", ""))
            elif kind == "function_call":
                args, bad = _json_args(item.get("arguments"))
                turn.calls.append(Call(item.get("call_id", ""), item.get("name", ""), args, bad))
        turn.text = "\n\n".join(t for t in texts if t).strip()
        usage = answer.get("usage") or {}
        turn.input_tokens = int(usage.get("input_tokens") or 0)
        turn.output_tokens = int(usage.get("output_tokens") or 0)
        details = answer.get("incomplete_details") or {}
        turn.truncated = details.get("reason") == "max_output_tokens"
        return turn


class Gemini(Provider):
    key = "gemini"
    name = "Gemini"
    base = "https://generativelanguage.googleapis.com/v1beta/models"

    def user(self, text: str) -> list[Any]:
        return [{"role": "user", "parts": [{"text": text}]}]

    def assistant(self, text: str) -> list[Any]:
        return [{"role": "model", "parts": [{"text": text}]}]

    def results(self, results: list[Result]) -> list[Any]:
        parts = []
        for one in results:
            try:
                value = json.loads(one.output)
            except ValueError:
                value = one.output
            response = {"error": value} if one.is_error else {"result": value}
            part: dict[str, Any] = {"name": one.call.name, "response": response}
            if one.call.id:
                part["id"] = one.call.id
            parts.append({"functionResponse": part})
        # All the answers after all the calls, in one turn.
        return [{"role": "user", "parts": parts}]

    def ask(self, *, system: str, wire: list[Any], tools: list[ToolSpec]) -> Turn:
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": wire,
            "tools": [{
                "functionDeclarations": [
                    {"name": one.name, "description": one.description, "parametersJsonSchema": one.schema}
                    for one in tools
                ]
            }],
            "generationConfig": {"maxOutputTokens": MAX_OUTPUT_TOKENS},
        }
        url = f"{self.base}/{self.model}:generateContent"
        answer = _post(url, {"x-goog-api-key": self.api_key}, payload, self.name, self.timeout)
        candidates = answer.get("candidates") or []
        if not candidates:
            blocked = (answer.get("promptFeedback") or {}).get("blockReason")
            return Turn(text="", stop=str(blocked or "empty"), refused=bool(blocked))
        first = candidates[0]
        content = first.get("content") or {"role": "model", "parts": []}
        content.setdefault("role", "model")
        turn = Turn(stop=str(first.get("finishReason") or ""))
        # Back exactly as it came: the thought signatures ride on the parts.
        turn.append = [content]
        texts = []
        for index, part in enumerate(content.get("parts") or []):
            if "functionCall" in part:
                call = part["functionCall"] or {}
                args, bad = _json_args(call.get("args"))
                turn.calls.append(Call(call.get("id") or "", call.get("name", ""), args, bad))
            elif "text" in part and not part.get("thought"):
                texts.append(part.get("text") or "")
        turn.text = "".join(texts).strip()
        usage = answer.get("usageMetadata") or {}
        turn.input_tokens = int(usage.get("promptTokenCount") or 0)
        turn.output_tokens = int(usage.get("candidatesTokenCount") or 0) + int(
            usage.get("thoughtsTokenCount") or 0
        )
        turn.truncated = turn.stop == "MAX_TOKENS"
        turn.refused = turn.stop in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST")
        return turn


class Compatible(Provider):
    """Chat Completions, as OpenRouter, Ollama and LM Studio speak it."""

    key = "compatible"
    name = "The server"

    def user(self, text: str) -> list[Any]:
        return [{"role": "user", "content": text}]

    def assistant(self, text: str) -> list[Any]:
        return [{"role": "assistant", "content": text}]

    def results(self, results: list[Result]) -> list[Any]:
        return [
            {"role": "tool", "tool_call_id": one.call.id, "content": one.output}
            for one in results
        ]

    def ask(self, *, system: str, wire: list[Any], tools: list[ToolSpec]) -> Turn:
        if not self.base_url:
            raise ProviderError("Give the server's address on Settings → AI assistant.", "model")
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, *wire],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": one.name,
                        "description": one.description,
                        "parameters": one.schema,
                    },
                }
                for one in tools
            ],
            "max_tokens": MAX_OUTPUT_TOKENS,
        }
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        who = _host(self.base_url)
        answer = _post(f"{self.base_url}/chat/completions", headers, payload, who, self.timeout)
        choices = answer.get("choices") or []
        if not choices:
            raise ProviderError(f"{who} answered with nothing.", "other")
        first = choices[0]
        message = dict(first.get("message") or {})
        message.setdefault("role", "assistant")
        turn = Turn(stop=str(first.get("finish_reason") or ""))
        turn.append = [message]
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            args, bad = _json_args(function.get("arguments"))
            turn.calls.append(Call(call.get("id", ""), function.get("name", ""), args, bad))
        content = message.get("content")
        turn.text = content.strip() if isinstance(content, str) else ""
        usage = answer.get("usage") or {}
        turn.input_tokens = int(usage.get("prompt_tokens") or 0)
        turn.output_tokens = int(usage.get("completion_tokens") or 0)
        turn.truncated = turn.stop == "length"
        return turn


_CLASSES: dict[str, type[Provider]] = {
    one.key: one for one in (Anthropic, OpenAI, Gemini, Compatible)
}


def make(provider: str, *, api_key: str, model: str, base_url: str = "") -> Provider:
    found = _CLASSES.get(provider)
    if found is None:
        raise ProviderError("Pick a provider on Settings → AI assistant.", "model")
    return found(api_key=api_key, model=model, base_url=base_url)
