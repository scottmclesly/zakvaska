"""Which jar is on the counter.

Two ways of knowing. A person says, by pressing the jar's button on the
feeding station; or the jar says, because the tag stuck to it is on the
counter node's NFC reader. Everything that needs to know which jar is being
fed asks `identifier()`, so the pages do not care which it was.

The reader's side of it is live state, like the scale's weight
(`scale_live`): the bridge posts each tag that arrives and each that leaves
to `POST /api/sensors/tag`, it is held here in memory, and nothing about it
is stored. What *is* stored is which tag belongs to which jar: `Jar.nfc_uid`.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.jar import Jar
from app.services import jars as jar_service

#: The node says a tag is still there every five seconds. Not heard for this
#: long, it is no longer believed to be: the node was unplugged mid-feed.
TAG_STALE_S = 12.0

_UID = re.compile(r"^[0-9a-f]{8,20}$")


def clean_uid(raw: object) -> str | None:
    """A tag's UID as it is kept: lower-case hex, 4 to 10 bytes. Else None."""
    if not isinstance(raw, str):
        return None
    uid = raw.strip().lower().replace(":", "").replace(" ", "")
    return uid if _UID.match(uid) and len(uid) % 2 == 0 else None


@dataclass(frozen=True)
class OnReader:
    """The tag on the reader, and the jar it belongs to if it has one."""

    uid: str
    jar_id: int | None
    jar_name: str | None


class TagReader:
    """What the counter node's reader has on it, as far as we have heard."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._tag: OnReader | None = None
        self._at = 0.0

    def reset(self) -> None:
        with self._lock:
            self._tag = None

    def arrived(self, session: Session, uid: str) -> OnReader:
        """A tag is on the reader (said on arrival, and again while it stays)."""
        jar = jar_with_tag(session, uid)
        tag = OnReader(uid, jar.id if jar else None, jar.name if jar else None)
        with self._lock:
            self._tag, self._at = tag, self._clock()
        return tag

    def left(self, uid: str | None = None) -> None:
        with self._lock:
            if uid is None or (self._tag is not None and self._tag.uid == uid):
                self._tag = None

    def current(self) -> OnReader | None:
        with self._lock:
            if self._tag is not None and self._clock() - self._at > TAG_STALE_S:
                self._tag = None
            return self._tag

    def relabel(self, session: Session) -> None:
        """A tag was just given to a jar, or taken from one: look again."""
        with self._lock:
            tag = self._tag
        if tag is not None:
            jar = jar_with_tag(session, tag.uid)
            with self._lock:
                if self._tag is not None and self._tag.uid == tag.uid:
                    self._tag = OnReader(
                        tag.uid, jar.id if jar else None, jar.name if jar else None
                    )


reader = TagReader()


def jar_with_tag(session: Session, uid: str) -> Jar | None:
    return session.scalars(
        select(Jar).where(Jar.nfc_uid == uid, Jar.archived.is_(False))
    ).first()


def assign(session: Session, jar: Jar, uid: str) -> Jar | None:
    """Give `uid` to `jar`. A tag marks one jar, so it is taken from any jar
    that had it, which is returned so the page can say so."""
    previous = session.scalars(
        select(Jar).where(Jar.nfc_uid == uid, Jar.id != jar.id)
    ).first()
    if previous is not None:
        previous.nfc_uid = None
        session.flush()
    jar.nfc_uid = uid
    session.flush()
    reader.relabel(session)
    return previous


def unassign(session: Session, jar: Jar) -> None:
    jar.nfc_uid = None
    session.flush()
    reader.relabel(session)


class JarIdentifier(Protocol):
    def identified(self, session: Session) -> Jar | None:
        """The jar that is known to be on the counter, or None if nothing
        says: then the page offers `candidates` to choose from."""

    def candidates(self, session: Session) -> list[Jar]:
        """The jars it could be, for a person to pick from."""


class PickByHand:
    """No reader: every live jar is a candidate and none identifies itself."""

    def identified(self, session: Session) -> Jar | None:
        return None

    def candidates(self, session: Session) -> list[Jar]:
        return jar_service.list_jars(session)


class ByTag:
    """The jar whose tag is on the reader; any jar, when none is."""

    def __init__(self, tags: TagReader | None = None) -> None:
        self._tags = tags or reader

    def identified(self, session: Session) -> Jar | None:
        tag = self._tags.current()
        if tag is None or tag.jar_id is None:
            return None
        return jar_service.get_jar(session, tag.jar_id)

    def candidates(self, session: Session) -> list[Jar]:
        return jar_service.list_jars(session)


_identifier: JarIdentifier = ByTag()


def identifier() -> JarIdentifier:
    return _identifier


def use(new: JarIdentifier) -> None:
    """Swap in another way of telling jars apart (a test, mostly)."""
    global _identifier
    _identifier = new
