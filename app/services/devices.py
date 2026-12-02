"""Pairing a phone, and knowing it again.

The notebook has no login, so the network listener lets a browser in for
one reason only: it holds the cookie of a paired device. Pairing goes:

1. At the notebook (Settings → Devices, which the network cannot reach) a
   person asks to pair a phone. `new_token` makes a token, good **once**
   and for **five minutes**, and the page shows it as a QR code.
2. The phone opens `/pair/<token>`, says what it is called, and
   `redeem` swaps the token for a cookie: 32 random bytes, kept by the
   phone for about a year.
3. Every later request carries the cookie, and `device_for` finds whose
   it is. Revoking a device forgets its cookie's hash; nothing matches it
   again.

Only SHA-256 hashes are stored, of the token and of the cookie. Both are
long random strings, so a plain hash is enough: there is nothing to guess.
`/pair/*` is rate-limited all the same (`allow_attempt`).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.base import utcnow
from app.models.device import NAME_MAX, Device, PairToken

COOKIE = "zk_device"
COOKIE_MAX_AGE = 365 * 24 * 3600
TOKEN_TTL = timedelta(minutes=5)
#: A device's "last seen" is written at most this often.
SEEN_EVERY = timedelta(minutes=1)
#: `/pair/*` from one address: this many tries in this many seconds.
ATTEMPTS, ATTEMPT_WINDOW_S = 10, 300.0


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8", "surrogatepass")).hexdigest()


def _plausible(secret: object) -> bool:
    """Shaped like something `token_urlsafe(32)` made: nothing else is
    worth a query."""
    return isinstance(secret, str) and 40 <= len(secret) <= 64 and secret.isascii() and all(
        c.isalnum() or c in "-_" for c in secret
    )


# --- pairing ------------------------------------------------------------------------


def new_token(session: Session, now: datetime | None = None) -> str:
    """A fresh pairing token. Returned once, here; only its hash is kept.
    Tokens that are spent or out of date are swept away as it is made."""
    now = now or utcnow()
    for old in session.scalars(select(PairToken)):
        if old.used_at is not None or old.expires_at <= now:
            session.delete(old)
    token = secrets.token_urlsafe(32)
    session.add(PairToken(token_sha256=_hash(token), expires_at=now + TOKEN_TTL))
    session.flush()
    return token


def token_is_good(session: Session, token: str, now: datetime | None = None) -> bool:
    return _live_token(session, token, now or utcnow()) is not None


def _live_token(session: Session, token: str, now: datetime) -> PairToken | None:
    if not _plausible(token):
        return None
    row = session.scalars(
        select(PairToken).where(PairToken.token_sha256 == _hash(token))
    ).first()
    if row is None or row.used_at is not None or row.expires_at <= now:
        return None
    return row


def clean_name(raw: str | None) -> str:
    return " ".join((raw or "").split())[:NAME_MAX] or "A phone"


def redeem(
    session: Session, token: str, name: str | None, now: datetime | None = None
) -> str | None:
    """Spend `token` and make a device of whoever holds it. Returns the
    cookie to hand them, once, or None when the token is not good: wrong,
    used already, or older than five minutes. The caller commits."""
    now = now or utcnow()
    row = _live_token(session, token, now)
    if row is None:
        return None
    row.used_at = now
    cookie = secrets.token_urlsafe(32)
    session.add(Device(name=clean_name(name), cookie_sha256=_hash(cookie), last_seen_at=now))
    session.flush()
    return cookie


# --- knowing a device again ---------------------------------------------------------------


def device_for(session: Session, cookie: str | None, now: datetime | None = None) -> Device | None:
    """The paired device that holds `cookie`, or None. Notes that it was
    seen, at most once a minute; the caller commits if `session.dirty`."""
    if not _plausible(cookie):
        return None
    wanted = _hash(cookie)
    device = session.scalars(select(Device).where(Device.cookie_sha256 == wanted)).first()
    if device is None or device.revoked_at is not None or device.cookie_sha256 is None:
        return None
    if not hmac.compare_digest(device.cookie_sha256, wanted):
        return None
    now = now or utcnow()
    if device.last_seen_at is None or now - device.last_seen_at >= SEEN_EVERY:
        device.last_seen_at = now
    return device


def all_devices(session: Session) -> list[Device]:
    """The devices that are paired now, newest first."""
    return list(session.scalars(
        select(Device).where(Device.revoked_at.is_(None)).order_by(Device.created_at.desc())
    ))


def revoke(session: Session, device: Device, now: datetime | None = None) -> None:
    """Forget the device's cookie. The row stays, as a record that it was."""
    device.revoked_at = now or utcnow()
    device.cookie_sha256 = None
    session.flush()


def rename(session: Session, device: Device, name: str | None) -> None:
    device.name = clean_name(name)
    session.flush()


# --- not too fast --------------------------------------------------------------------------


class Limiter:
    """So many tries from one address in so long. In memory: a restart
    forgets, which costs an attacker nothing they could not wait out."""

    def __init__(self, tries: int = ATTEMPTS, window_s: float = ATTEMPT_WINDOW_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._tries, self._window, self._clock = tries, window_s, clock
        self._lock = threading.Lock()
        self._seen: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, who: str) -> bool:
        now = self._clock()
        with self._lock:
            if len(self._seen) > 5000:  # never an unbounded table of strangers
                self._seen.clear()
            tries = self._seen[who]
            while tries and now - tries[0] > self._window:
                tries.popleft()
            if len(tries) >= self._tries:
                return False
            tries.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()


pairing = Limiter()


def allow_attempt(who: str | None) -> bool:
    return pairing.allow(who or "?")
