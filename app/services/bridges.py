"""Paired bridges: who may post to the endpoints a bridge posts to.

A bridge (`tools/counter-bridge/bridge.py`) carries a node's lines from a USB
cable to `/api/sensors/scale`, `/scale/live`, `/tag` and `/api/nodes/bridge`.
It is paired like a node (`docs/node-protocol.md`, section 4): a token made
here, shown once on the Settings page, of which only the SHA-256 is kept.

**The rule** (`admit`): with nothing paired at all, those endpoints are as
open as they ever were. Once anything is paired, a node or a bridge, every
post to them has to carry a paired bridge's token, wherever it comes from.
Nothing is trusted for looking local: the bridge on this computer is paired
too.

**A bridge's row** is a `node` row of kind `bridge`. A bridge has no Wi-Fi
address, so what stands in the `mac` column is `bridge:` and its name
(`key_of`). The column is 17 characters, which is what holds a name to ten;
it is unique, which is what keeps two bridges from sharing one. Such a key
can never be read as an address (`node_lines.clean_mac`), so a bridge's token
opens none of a node's endpoints, and a node's token is not looked for here.

A bridge is unpaired by taking its hash away, as a node is. The row stays.

Two things are live and not rows (`watch`): when each bridge was last
heard, and who was lately turned away. The second is what lets the card say
"the bridge on this computer needs pairing too" the moment the first node
is paired, instead of leaving the scale silently dead.
"""

from __future__ import annotations

import hmac
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import lan
from app.models.base import utcnow
from app.models.node import BRIDGE, BRIDGE_KEY, Node
from app.services import node_lines

#: A bridge that has been turned away asks again once a minute. Twice that
#: and a little: one lost try does not take the notice off the card.
RECENT_S = 150.0
#: A bridge that is running says where it is every two seconds.
FRESH_S = 30.0
#: How many different senders' refusals are remembered.
MAX_REFUSED = 16

#: One to ten of a-z, 0-9 and hyphens, not starting or ending with a hyphen.
_NAME = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,8}[a-z0-9])?$")
DEFAULT_NAME = "bridge"


class BridgeError(Exception):
    """Something went wrong, in words for the person at the page."""


# --- a bridge's row ----------------------------------------------------------------


def clean_name(raw: object) -> str:
    """A name as it is kept, or a BridgeError. Blank is the default name."""
    name = re.sub(r"[\s_]+", "-", raw.strip().lower()) if isinstance(raw, str) else ""
    if not name:
        return DEFAULT_NAME
    if not _NAME.match(name):
        raise BridgeError(
            "A bridge's name is up to ten letters, digits and hyphens, like kitchen-mac."
        )
    return name


def key_of(name: str) -> str:
    """What stands in the `mac` column for the bridge called `name`."""
    return BRIDGE_KEY + name


def name_of(row: Node) -> str:
    return row.mac.removeprefix(BRIDGE_KEY)


def paired(session: Session) -> list[Node]:
    """The bridges that hold a token, by name."""
    return list(session.scalars(
        select(Node)
        .where(Node.kind == BRIDGE, Node.token_sha256.is_not(None))
        .order_by(Node.mac)
    ))


def pair(session: Session, raw_name: object, now: datetime | None = None) -> tuple[Node, str]:
    """Pair a bridge called `raw_name`. Returns its row and its token: the
    one time the token exists here. Raises BridgeError for a name that will
    not do, or one a paired bridge already has."""
    name = clean_name(raw_name)
    row = node_lines.by_mac(session, key_of(name))
    if row is not None and row.kind != BRIDGE:
        raise BridgeError("That name is taken. Choose another.")
    if row is not None and row.paired:
        raise BridgeError(
            f"There is already a bridge called {name}. Unpair it first, or choose another name."
        )
    token = secrets.token_urlsafe(24)
    if row is None:
        row = Node(kind=BRIDGE, mac=key_of(name))
        session.add(row)
    row.token_sha256 = node_lines.hash_token(token)
    row.paired_at = now or utcnow()
    session.commit()
    return row, token


def unpair(session: Session, ident: int) -> Node | None:
    """Take the bridge's token away: its next post is turned away. The row
    is kept. Returns it, or None if `ident` is not a bridge."""
    row = session.get(Node, ident)
    if row is None or row.kind != BRIDGE:
        return None
    row.token_sha256 = None
    session.commit()
    watch.forget(row.mac)
    return row


def holder(session: Session, token: object) -> Node | None:
    """The paired bridge this token belongs to, or None."""
    if not isinstance(token, str) or not node_lines.TOKEN.match(token):
        return None
    given = node_lines.hash_token(token)
    row = session.scalars(
        select(Node).where(Node.kind == BRIDGE, Node.token_sha256 == given)
    ).first()
    if row is None or not hmac.compare_digest(row.token_sha256 or "", given):
        return None
    return row


def admit(session: Session, token: object, host: str | None) -> bool:
    """Whether a post to one of the bridge's endpoints is let in."""
    if not node_lines.any_paired(session):
        return True
    row = holder(session, token)
    if row is None:
        watch.refused(host)
        return False
    watch.heard(row.mac, host)
    if host and host != row.last_ip:
        row.last_ip = host[:45]
        session.commit()
    return True


# --- what is live --------------------------------------------------------------------


@dataclass(frozen=True)
class Seen:
    at: float
    when: datetime
    ip: str | None


@dataclass(frozen=True)
class Refused:
    """A post that was turned away for want of a paired bridge's token."""

    at: float
    ip: str | None
    #: It came from this computer.
    local: bool


class Watch:
    """When each bridge was last heard, and who was lately turned away."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """Forget everything. For tests, and nothing else."""
        with self._lock:
            self._heard: dict[str, Seen] = {}
            self._refused: dict[str, Refused] = {}

    def heard(self, key: str, host: str | None) -> None:
        """A paired bridge posted from `host`. Whatever was turned away
        from there before was this bridge, before it had its token."""
        with self._lock:
            self._heard[key] = Seen(self._clock(), utcnow(), host)
            self._refused.pop(host or "", None)

    def refused(self, host: str | None) -> None:
        with self._lock:
            self._refused.pop(host or "", None)
            while len(self._refused) >= MAX_REFUSED:
                del self._refused[next(iter(self._refused))]
            self._refused[host or ""] = Refused(self._clock(), host, lan.is_loopback(host))

    def last(self, key: str) -> Seen | None:
        with self._lock:
            return self._heard.get(key)

    def fresh(self, key: str) -> bool:
        with self._lock:
            seen = self._heard.get(key)
            return seen is not None and self._clock() - seen.at <= FRESH_S

    def forget(self, key: str) -> None:
        with self._lock:
            self._heard.pop(key, None)

    def turned_away(self) -> Refused | None:
        """The sender lately turned away that most needs saying: the one on
        this computer if there is one, else the latest."""
        with self._lock:
            now = self._clock()
            recent = [r for r in self._refused.values() if now - r.at <= RECENT_S]
        if not recent:
            return None
        return max(recent, key=lambda r: (r.local, r.at))


watch = Watch()


# --- what the card shows -------------------------------------------------------------


@dataclass(frozen=True)
class Row:
    id: int
    name: str
    #: Posting right now.
    fresh: bool
    #: When it was last heard, if it has been since the app started.
    seen: datetime | None
    ip: str | None


def rows(session: Session) -> tuple[Row, ...]:
    listed = []
    for row in paired(session):
        seen = watch.last(row.mac)
        listed.append(Row(
            id=row.id, name=name_of(row), fresh=watch.fresh(row.mac),
            seen=seen.when if seen else None, ip=(seen.ip if seen else None) or row.last_ip,
        ))
    return tuple(listed)


def needs_pairing(session: Session) -> Refused | None:
    """A sender that is being turned away right now, to say on the card.
    None when nothing is paired: then nobody is turned away."""
    if not node_lines.any_paired(session):
        return None
    return watch.turned_away()
