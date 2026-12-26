"""Nudges: one short line from the assistant panel's model on a feed or bake
alert ("Turn it out onto a wet board now; back at 14:10 to shape"), in the
phone push and in the panel.

The plain push is never held up for it and never dropped because of it:

- The line is asked for **ahead of time**, a few minutes before the alert
  is due (`LEAD`), on a thread of its own with its own session and a short
  timeout (`TIMEOUT_S`). The scheduler only starts the thread.
- When the alert fires, the push carries the line if it has come
  (`Alert.nudge`, read by `push.message_for`), and goes out plain if it has
  not, if the model failed, or if the day's cap was reached.
- The panel gets the line when the alert fires (`post_fired`), or when the
  line arrives, if that is later.

Off unless the panel is set up and switched on **and** nudges are switched
on (`assistant_nudges`), and at most `assistant_nudge_cap` a day (20 by
default), counted on the kitchen's own day.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.alert import Alert
from app.models.assistant_chat import ROLE_NUDGE, AssistantMessage
from app.models.base import utcnow
from app.services import alerts as alert_service
from app.services import settings_store
from app.services.assistant import chat, providers, tools

log = logging.getLogger("zakvaska.assistant")

#: How long before an alert is due its line is asked for.
LEAD = timedelta(minutes=10)
#: An alert that fired longer ago than this gets no line.
LATE = timedelta(minutes=5)
#: How long the model may take over one line.
TIMEOUT_S = 20
#: A line, at most.
MAX_LINE = 160
DEFAULT_CAP = 20
MAX_CAP = 200
COUNT = "assistant_nudge_count"

#: Alerts asked about in this process, so each is asked once.
_asked: set[int] = set()
_lock = threading.Lock()


def forget() -> None:
    """Tests start from nothing asked."""
    with _lock:
        _asked.clear()


# --- Settings -----------------------------------------------------------


def enabled(session: Session) -> bool:
    return settings_store.get_setting(session, "assistant_nudges") == "1"


def cap(session: Session) -> int:
    try:
        value = int(settings_store.get_setting(session, "assistant_nudge_cap") or DEFAULT_CAP)
    except ValueError:
        return DEFAULT_CAP
    return max(0, min(MAX_CAP, value))


def clean_cap(raw: str) -> int:
    try:
        value = int((raw or "").strip() or DEFAULT_CAP)
    except ValueError:
        raise chat.ConfigError("The daily limit is a whole number.") from None
    if not 1 <= value <= MAX_CAP:
        raise chat.ConfigError(f"The daily limit is between 1 and {MAX_CAP}.")
    return value


def _today(now: datetime) -> str:
    return f"{now.astimezone(get_settings().tz):%Y-%m-%d}"


def used_today(session: Session, now: datetime) -> int:
    try:
        stored = json.loads(settings_store.get_setting(session, COUNT) or "{}")
    except ValueError:
        return 0
    if not isinstance(stored, dict) or stored.get("day") != _today(now):
        return 0
    return int(stored.get("n") or 0)


def _count(session: Session, now: datetime) -> None:
    n = used_today(session, now) + 1
    settings_store.set_setting(session, COUNT, json.dumps({"day": _today(now), "n": n}))


# --- Which alerts --------------------------------------------------------


def wanted(session: Session, now: datetime) -> list[Alert]:
    """Alerts that should have a line and do not yet: a feed or a bake's
    moment, due within `LEAD`, not dealt with. Supplies running low,
    timers, kvas and cheese get none: there is nothing to coach."""
    rows = session.scalars(
        select(Alert).where(
            Alert.nudge.is_(None),
            Alert.acknowledged_at.is_(None),
            Alert.due_at <= now + LEAD,
            Alert.due_at >= now - LATE,
        ).order_by(Alert.due_at)
    ).all()
    found = []
    for alert in rows:
        if alert.kind.is_reorder or alert.kind.is_timer or alert.id in _asked:
            continue
        if alert.kind.is_brew or alert.kind.is_cheese:
            continue
        if alert.fired_at is not None and now - alert.fired_at > LATE:
            continue
        found.append(alert)
    return found


def request(session: Session, now: datetime) -> int:
    """Start asking for the lines that are wanted. Answers how many were
    started. Never waits on a model: each line is worked out by `spawn`."""
    if not enabled(session):
        return 0
    if not chat.config(session).ready:
        return 0
    limit = cap(session)
    started = 0
    for alert in wanted(session, now):
        if used_today(session, now) >= limit:
            log.info("assistant nudges: the day's %s are used", limit)
            break
        with _lock:
            if alert.id in _asked:
                continue
            _asked.add(alert.id)
        # Counted when asked, not when answered: a line that times out
        # still cost a request.
        _count(session, now)
        session.commit()
        spawn(alert.id)
        started += 1
    return started


def _run_in_thread(alert_id: int) -> None:
    def work() -> None:
        from app.db import get_sessionmaker

        with get_sessionmaker()() as session:
            write_line(session, alert_id)

    threading.Thread(target=work, name="assistant-nudge", daemon=True).start()


#: How a line is worked out. Tests replace it to run in line.
spawn: Callable[[int], None] = _run_in_thread


# --- One line -------------------------------------------------------------

_SYSTEM = """\
You write one short line for a phone notification from Zakvaska, a baker's \
sourdough notebook. The notification already says what is due; your line \
says what to do now and when to come back, in at most {words} words, plain \
words, no greeting, no emoji. Use the units given ({weight}, {temp}) and \
the kitchen's clock. A dough half or more rye is a paste: never suggest \
kneading, folding, shaping tension or a poke test for it."""


def _facts(session: Session, alert: Alert, now: datetime) -> dict[str, Any]:
    ctx = tools.context(session, now)
    facts: dict[str, Any] = {
        "alert": alert_service.headline(alert, ctx.temp_unit),
        "due": alert.effective_due_at.astimezone(ctx.tz).strftime("%a %H:%M"),
        "kitchen_time_now": now.astimezone(ctx.tz).strftime("%a %H:%M"),
    }
    try:
        if alert.stage_log is not None:
            facts["bake"] = tools.call(
                "get_bake", {"bake_id": alert.stage_log.bake_id}, session=session, now=now
            )
        elif alert.jar_id is not None:
            facts["jar"] = tools.call("get_jar", {"jar_id": alert.jar_id}, session=session, now=now)
    except tools.ToolError:
        pass
    return facts


def clean_line(text: str) -> str:
    line = " ".join((text or "").split())
    line = line.strip("\"'“”")
    if len(line) > MAX_LINE:
        line = line[: MAX_LINE - 1].rsplit(" ", 1)[0] + "…"
    return line


def write_line(session: Session, alert_id: int, *, now: Callable[[], datetime] = utcnow) -> str | None:
    """Ask the model for this alert's line and keep it. Never raises."""
    try:
        alert = session.get(Alert, alert_id)
        if alert is None or alert.nudge is not None:
            return None
        cfg = chat.config(session)
        if not cfg.ready:
            return None
        ctx = tools.context(session, now())
        system = _SYSTEM.format(
            words=25,
            weight=ctx.weight_unit,
            temp="°F" if ctx.temp_unit == "F" else "°C",
        )
        facts = _facts(session, alert, now())
        session.rollback()
        provider = chat.provider_for(cfg)
        provider.timeout = TIMEOUT_S
        turn = provider.ask(
            system=system,
            wire=provider.user(json.dumps(facts, ensure_ascii=False, default=str)),
            tools=[],
        )
        chat.record_usage(session, cfg.model_or_default, turn, now())
        line = clean_line(turn.text)
        alert = session.get(Alert, alert_id)
        if not line or alert is None:
            session.commit()
            return None
        alert.nudge = line
        if alert.fired_at is not None:
            # Fired before the line came: the push has gone plain, and the
            # panel hears it now.
            _post(session, alert, now())
        session.commit()
        return line
    except providers.ProviderError as exc:
        session.rollback()
        log.warning("assistant nudge skipped: %s", exc.kind)
    except Exception as exc:  # noqa: BLE001 - a nudge must never break anything
        session.rollback()
        log.warning("assistant nudge skipped: %s", type(exc).__name__)
    return None


# --- Into the panel ---------------------------------------------------------


def _post(session: Session, alert: Alert, when: datetime) -> None:
    bake_id = alert.stage_log.bake_id if alert.stage_log is not None else None
    talk = chat.open_chat(session, bake_id)
    temp_unit = settings_store.temp_unit(session)
    session.add(
        AssistantMessage(
            chat_id=talk.id,
            role=ROLE_NUDGE,
            text=f"{alert_service.headline(alert, temp_unit)}: {alert.nudge}",
            created_at=when,
        )
    )
    talk.updated_at = when


def post_fired(session: Session, fired: list[Alert], now: datetime) -> int:
    """Put the line of each alert that just fired into the panel."""
    posted = 0
    for alert in fired:
        if alert.nudge:
            _post(session, alert, now)
            posted += 1
    return posted
