"""Phone notifications, through ntfy.

An alert that fires reaches a browser tab only if one is open on the
computer. This sends the same alert to a phone as well: one HTTP POST to an
ntfy topic (ntfy.sh, or a server of the baker's own), which the ntfy app on
the phone is subscribed to.

It is the one place the server calls out, so it is fenced in:

- **Off until switched on.** Nothing here runs for a notebook that has not
  been given a topic and had the switch turned on.
- **Never in the way.** A five-second timeout, and every failure is caught,
  written on the alert and carried on from. The banner, the scheduler and
  the pages do not know or care whether a push worked.
- **Once.** `Alert.pushed_at` says an alert has gone, so another tick, a
  restart or a second scheduler sends nothing. A snooze that has run out
  is the one thing that sends it again.
- **The token stays put.** It is never logged, never rendered into a page
  and never exported.

Snoozing and dismissing stay in the app: a notification only says what is
due and, where the app's own address is known, opens the page to deal
with it.
"""

from __future__ import annotations

import base64
import logging
import re
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import __version__
from app.config import get_settings
from app.models.alert import Alert
from app.models.enums import AlertKind
from app.services import alerts as alert_service
from app.services import settings_store, tls

log = logging.getLogger("zakvaska.push")

DEFAULT_SERVER = "https://ntfy.sh"
TOPIC_PREFIX = "zakvaska-"
#: How long one POST may take. The scheduler waits on it, so it is short.
TIMEOUT_S = 5
#: As much of an error as is worth keeping on an alert.
ERROR_MAX = 300

#: What ntfy accepts as a topic name.
_TOPIC = re.compile(r"[-_A-Za-z0-9]{1,64}")
#: A token goes into a header, so it may hold nothing a header cannot.
_TOKEN = re.compile(r"[!-~]{1,512}")


class PushError(Exception):
    """A push did not go. The message is fit to show the baker."""


# --- Settings -----------------------------------------------------------


@dataclass(frozen=True)
class PushConfig:
    enabled: bool
    server: str
    topic: str
    token: str
    base_url: str

    @property
    def ready(self) -> bool:
        """Whether there is somewhere to send to at all."""
        return bool(self.server and self.topic)

    @property
    def publish_url(self) -> str:
        """Where a message is posted — and where a browser can read it."""
        return f"{self.server}/{self.topic}"

    @property
    def app_link(self) -> str:
        """The address Android's ntfy app subscribes from. iOS does not
        answer to it, so it is offered as a link and is not what the QR holds."""
        parts = urlsplit(self.server)
        plain = "?secure=false" if parts.scheme == "http" else ""
        return f"ntfy://{parts.netloc}{parts.path}/{self.topic}{plain}"

    @property
    def has_token(self) -> bool:
        return bool(self.token)


def config(session: Session) -> PushConfig:
    def read(key: str) -> str:
        return (settings_store.get_setting(session, key) or "").strip()

    return PushConfig(
        enabled=read("push_enabled") == "1",
        server=read("push_server") or DEFAULT_SERVER,
        topic=read("push_topic"),
        token=read("push_token"),
        base_url=read("push_base_url"),
    )


def suggest_topic() -> str:
    """A topic nobody could guess: 22 random URL-safe characters."""
    return TOPIC_PREFIX + secrets.token_urlsafe(16)


def _clean_url(raw: str, *, what: str) -> str:
    value = (raw or "").strip().rstrip("/")
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{what} must be an address starting http:// or https://")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError(f"{what} must be a plain address, with nothing after it")
    try:
        value.encode("ascii")
        parts.port  # noqa: B018 - reading it is what checks it
    except (UnicodeEncodeError, ValueError):
        raise ValueError(f"{what} is not an address that can be used") from None
    return value


def clean_server(raw: str) -> str:
    if not (raw or "").strip():
        return DEFAULT_SERVER
    return _clean_url(raw, what="The ntfy server")


def clean_topic(raw: str) -> str:
    value = (raw or "").strip()
    if value and not _TOPIC.fullmatch(value):
        raise ValueError(
            "A topic is up to 64 letters, digits, hyphens and underscores"
        )
    return value


def clean_token(raw: str) -> str:
    value = (raw or "").strip()
    if value and not _TOKEN.fullmatch(value):
        raise ValueError("That access token has characters a token cannot have")
    return value


def clean_base_url(raw: str) -> str:
    if not (raw or "").strip():
        return ""
    return _clean_url(raw, what="This app's address")


# --- What a notification says -------------------------------------------


@dataclass(frozen=True)
class Message:
    title: str
    body: str
    #: ntfy's own names: "high" makes the phone insist, "default" does not.
    priority: str = "default"
    #: ntfy turns a tag it knows as an emoji into that emoji.
    tags: tuple[str, ...] = ()
    #: Where tapping the notification goes. None when the app's own address
    #: has not been given, since a phone cannot follow "/jars/3".
    click: str | None = None


_TAGS = {
    AlertKind.FEED_DUE: ("spoon",),
    AlertKind.STAGE_DUE: ("bread",),
    AlertKind.PREHEAT_DUE: ("fire",),
    AlertKind.FOLD_DUE: ("raised_hands",),
    AlertKind.LID_OFF_DUE: ("hourglass_flowing_sand",),
    AlertKind.RISE_READY: ("chart_with_upwards_trend",),
    AlertKind.REORDER: ("shopping_cart",),
    AlertKind.TIMER_DUE: ("alarm_clock",),
    AlertKind.BREW_DUE: ("beers",),
    AlertKind.CHEESE_DUE: ("cheese",),
}


def _clock(moment: datetime, tz: ZoneInfo) -> str:
    return moment.astimezone(tz).strftime("%H:%M")


def message_for(
    alert: Alert, *, temp_unit: str, tz: ZoneInfo, base_url: str = ""
) -> Message:
    """One alert as a notification: what it is about, what to do, and when,
    and the assistant's line under it if one came in time (nudges.py)."""
    plain = _plain_message(alert, temp_unit=temp_unit, tz=tz, base_url=base_url)
    if alert.nudge and not alert.kind.is_reorder:
        return replace(plain, body=f"{plain.body}\n{alert.nudge}")
    return plain


def _plain_message(
    alert: Alert, *, temp_unit: str, tz: ZoneInfo, base_url: str = ""
) -> Message:
    when = _clock(alert.effective_due_at, tz)
    click = f"{base_url}{alert.url}" if base_url else None
    tags = _TAGS.get(alert.kind, ())

    if alert.kind.is_reorder:
        from app.services import supplies

        return Message(
            title=alert.subject,
            body=supplies.low_sentence(alert) or "Time to buy more.",
            priority="default",
            tags=tags,
            click=click,
        )

    if alert.kind.is_timer:
        return Message(
            title=f"Time's up: {alert.subject}",
            body=f"The timer ended at {when}.",
            priority="high",
            tags=tags,
            click=click,
        )

    if alert.is_about_a_tube:
        return Message(
            title=alert_service.headline(alert, temp_unit),
            body=f"Seen in the proofing box at {when}.",
            priority="high",
            tags=tags,
            click=click,
        )

    if alert.kind.is_brew or alert.kind.is_cheese:
        step = alert.cheese_step
        what = "Kvas" if alert.kind.is_brew else step.cheese.kind_label if step else "Cheese"
        return Message(
            title=f"{what}: {alert_service.headline(alert, temp_unit)}",
            body=f"Due at {when}.",
            priority="high",
            tags=tags,
            click=click,
        )

    if not alert.kind.is_about_a_bake:
        name = alert.jar.name if alert.jar is not None else "a jar"
        return Message(
            title=f"Feed {name}",
            body=f"{name} is due a feed ({when}).",
            priority="default",
            tags=tags,
            click=click,
        )

    log_row = alert.stage_log
    bake = log_row.bake.label if log_row is not None and log_row.bake else "Bake"
    headline = alert_service.headline(alert, temp_unit)
    if alert.kind is AlertKind.STAGE_DUE:
        body = f"{alert.subject} is due ({when})."
    else:
        body = f"{headline} ({when})."
    return Message(
        title=f"{bake}: {alert.subject}",
        body=body,
        priority="high",
        tags=tags,
        click=click,
    )


def trial_message(tz: ZoneInfo, now: datetime) -> Message:
    return Message(
        title="Zakvaska can reach this phone",
        body=(
            f"A test, sent at {_clock(now, tz)}. Feeds and bake steps "
            "will arrive like this."
        ),
        tags=("white_check_mark",),
    )


# --- Sending ------------------------------------------------------------


def _header(value: str) -> str:
    """A header value ntfy will read back as written.

    Headers are Latin-1 on the wire and a jar may well be called Закваска,
    so anything outside ASCII goes as an RFC 2047 encoded word, which ntfy
    decodes. Line breaks are flattened first: a header may not hold one.
    """
    flat = " ".join(value.split())
    try:
        flat.encode("ascii")
    except UnicodeEncodeError:
        encoded = base64.b64encode(flat.encode("utf-8")).decode("ascii")
        return f"=?UTF-8?B?{encoded}?="
    return flat


def headers_for(cfg: PushConfig, message: Message) -> dict[str, str]:
    headers = {
        "Title": _header(message.title),
        "Priority": message.priority,
        "Content-Type": "text/plain; charset=utf-8",
        "User-Agent": f"zakvaska/{__version__}",
    }
    if message.tags:
        headers["Tags"] = ",".join(message.tags)
    if message.click:
        headers["Click"] = message.click
    if cfg.token:
        headers["Authorization"] = f"Bearer {cfg.token}"
    return headers


def http_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> None:
    """The one function that touches the network. Tests replace it.

    Raises PushError with a sentence that says what happened and holds
    nothing of the request: not the headers, so not the token.
    """
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(  # noqa: S310
            request, timeout=timeout, context=tls.context()
        ) as response:
            response.read()
    except urllib.error.HTTPError as exc:
        raise PushError(_http_reason(exc.code, exc.reason)) from None
    except TimeoutError:
        raise PushError(f"no answer within {timeout:g} seconds") from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, TimeoutError):
            raise PushError(f"no answer within {timeout:g} seconds") from None
        raise PushError(f"could not reach the server ({reason})") from None
    except (OSError, ValueError) as exc:
        raise PushError(f"could not reach the server ({exc})") from None


def _http_reason(code: int, reason: object) -> str:
    if code in (401, 403):
        return f"the server refused it ({code}): check the access token"
    if code == 429:
        return "the server says too many messages (429): it will try again"
    return f"the server answered {code} {reason}".strip()


def send(cfg: PushConfig, message: Message) -> None:
    """Post one message. Raises PushError; never anything else."""
    if not cfg.ready:
        raise PushError("there is no topic to send to yet")
    try:
        http_post(
            cfg.publish_url,
            headers_for(cfg, message),
            message.body.encode("utf-8"),
            TIMEOUT_S,
        )
    except PushError:
        raise
    except Exception as exc:  # noqa: BLE001 - nothing here may take the app down
        raise PushError(f"could not send ({type(exc).__name__})") from None


# --- Alerts on their way out ---------------------------------------------


@dataclass
class DeliverResult:
    sent: int = 0
    failed: int = 0

    @property
    def changed(self) -> bool:
        return bool(self.sent or self.failed)


def wants_push(alert: Alert, now: datetime) -> bool:
    """Whether this alert is on screen and the phone has not heard of it.

    "Not heard" is: never pushed, or pushed before a snooze that has since
    run out. Everything else has been sent already, and a second look at it
    sends nothing.
    """
    if not alert.is_showing_at(now):
        return False
    if alert.pushed_at is None:
        return True
    return alert.snoozed_until is not None and alert.pushed_at < alert.snoozed_until


def deliver(session: Session, now: datetime) -> DeliverResult:
    """Send every alert that is showing and has not been sent. Never raises
    for a push that fails: the failure goes on the alert.

    The first failure ends the pass. If the server is down, each alert
    after it would only wait out the same timeout, and the next tick tries
    again anyway, for as long as the alert is still showing.

    The caller commits.
    """
    result = DeliverResult()
    cfg = config(session)
    if not (cfg.enabled and cfg.ready):
        return result

    temp_unit = settings_store.temp_unit(session)
    tz = get_settings().tz
    # Every message is written before anything is sent, so no query runs
    # (and no write lock is taken) while a request is in the air.
    outgoing = [
        (alert, message_for(alert, temp_unit=temp_unit, tz=tz, base_url=cfg.base_url))
        for alert in alert_service.showing(session, now)
        if wants_push(alert, now)
    ]

    for alert, message in outgoing:
        try:
            send(cfg, message)
        except PushError as exc:
            alert.push_error = str(exc)[:ERROR_MAX]
            alert.push_failed_at = now
            result.failed += 1
            log.warning("phone push failed for alert %s: %s", alert.id, exc)
            break
        alert.pushed_at = now
        alert.push_error = None
        alert.push_failed_at = None
        result.sent += 1
        log.info("phone push sent: %s %s", alert.kind.value, alert.subject)

    session.flush()
    return result


@dataclass(frozen=True)
class Failure:
    error: str
    at: datetime


def last_failure(session: Session) -> Failure | None:
    """The most recent push that did not go, if nothing has gone since."""
    failed = session.scalars(
        select(Alert)
        .where(Alert.push_error.is_not(None), Alert.push_failed_at.is_not(None))
        .order_by(Alert.push_failed_at.desc())
        .limit(1)
    ).first()
    if failed is None:
        return None
    later = session.scalars(
        select(Alert.id).where(Alert.pushed_at > failed.push_failed_at).limit(1)
    ).first()
    if later is not None:
        return None
    return Failure(error=failed.push_error, at=failed.push_failed_at)
