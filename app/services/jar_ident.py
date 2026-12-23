"""Which jar is on the counter, and which ingredient was just tapped.

A tag is one of two kinds. A **jar** tag says which starter this is; an
**ingredient** tag says what is in a bag or a bottle (`Ingredient.nfc_uid`),
whatever container that is. One tag is one or the other, never both. The
reader can hold two at once, which is a jar sitting on it while the flour
is tapped.

For jars, two ways of knowing. A person says, by pressing the jar's button on the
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

from app.models.ingredient import Ingredient
from app.models.jar import Jar
from app.services import jars as jar_service

JAR, INGREDIENT = "jar", "ingredient"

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
    """A tag on the reader, and what it marks, if anything yet."""

    uid: str
    jar_id: int | None = None
    jar_name: str | None = None
    ingredient_id: int | None = None
    ingredient_name: str | None = None

    @property
    def kind(self) -> str | None:
        if self.jar_id is not None:
            return JAR
        return INGREDIENT if self.ingredient_id is not None else None


def _look_up(session: Session, uid: str) -> OnReader:
    jar = jar_with_tag(session, uid)
    if jar is not None:
        return OnReader(uid, jar_id=jar.id, jar_name=jar.name)
    ingredient = session.scalars(
        select(Ingredient).where(Ingredient.nfc_uid == uid, Ingredient.archived.is_(False))
    ).first()
    if ingredient is not None:
        return OnReader(uid, ingredient_id=ingredient.id, ingredient_name=ingredient.name)
    return OnReader(uid)


class TagReader:
    """What the counter node's reader has on it, as far as we have heard."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._tags: dict[str, tuple[OnReader, float]] = {}
        # The last jar tapped with no feed under way: how many such taps
        # there have been, and which jar. Pages go to that jar (`tapped`).
        self._tap: tuple[int, OnReader | None, float] = (0, None, 0.0)
        # The last supply's fob held to the reader, at any time: a phone
        # tapping the counter's tag just after it goes to that product.
        self._supply: tuple[OnReader | None, float] = (None, 0.0)

    def reset(self) -> None:
        with self._lock:
            self._tags = {}
            self._tap = (0, None, 0.0)
            self._supply = (None, 0.0)

    def supply_tap(self, tag: OnReader) -> None:
        """An ingredient's tag arrived on the reader."""
        with self._lock:
            self._supply = (tag, self._clock())

    def recent_supply(self, within: float) -> OnReader | None:
        with self._lock:
            tag, at = self._supply
            return tag if tag is not None and self._clock() - at <= within else None

    def tap(self, tag: OnReader) -> None:
        """A jar's tag arrived while nothing was being fed."""
        with self._lock:
            self._tap = (self._tap[0] + 1, tag, self._clock())

    def tapped(self) -> tuple[int, int | None]:
        with self._lock:
            return self._tap[0], self._tap[1].jar_id if self._tap[1] else None

    def recent_tap(self, within: float) -> OnReader | None:
        """The jar tapped in the last `within` seconds, if one was: a tag is
        held to the reader for a moment, not left on it."""
        with self._lock:
            _, tag, at = self._tap
            return tag if tag is not None and self._clock() - at <= within else None

    def armed(self, within: float) -> tuple[int, OnReader] | None:
        """The last jar tapped with no feed under way, and the count of such
        taps, for as long as its tag is still on the reader and `within`
        seconds after it has gone (docs/feed-flow.md, "armed"). A jar left
        standing on the reader is still the jar that was tapped."""
        with self._lock:
            seq, tag, at = self._tap
            if tag is None:
                return None
            if tag.uid in self._fresh() or self._clock() - at <= within:
                return seq, tag
            return None

    def _fresh(self) -> dict[str, tuple[OnReader, float]]:
        now = self._clock()
        self._tags = {u: t for u, t in self._tags.items() if now - t[1] <= TAG_STALE_S}
        return self._tags

    def arrived(self, session: Session, uid: str) -> tuple[OnReader, bool]:
        """A tag is on the reader (said on arrival, and again while it
        stays). Returns it, and whether this is it *arriving*: a tap."""
        tag = _look_up(session, uid)
        with self._lock:
            new = uid not in self._fresh()
            now = self._clock()
            self._tags[uid] = (tag, now)
            # Still there: the grace after it goes is counted from when it
            # was last seen, not from when it first arrived.
            if not new and self._tap[1] is not None and self._tap[1].uid == uid:
                self._tap = (self._tap[0], self._tap[1], now)
        return tag, new

    def left(self, uid: str | None = None) -> None:
        with self._lock:
            if uid is None:
                self._tags = {}
            else:
                self._tags.pop(uid, None)

    def all(self) -> list[OnReader]:
        with self._lock:
            return [tag for tag, _ in self._fresh().values()]

    def jar(self) -> OnReader | None:
        return next((t for t in self.all() if t.kind == JAR), None)

    def unknown(self) -> OnReader | None:
        return next((t for t in self.all() if t.kind is None), None)

    def current(self) -> OnReader | None:
        """The one tag a page should be talking about: a tag that marks
        nothing yet, if there is one; else the jar; else whatever is there."""
        tags = self.all()
        return self.unknown() or self.jar() or (tags[0] if tags else None)

    def relabel(self, session: Session) -> None:
        """A tag was just given to something, or taken away: look again."""
        with self._lock:
            held = dict(self._fresh())
        fresh = {uid: (_look_up(session, uid), at) for uid, (_, at) in held.items()}
        with self._lock:
            for uid, value in fresh.items():
                if uid in self._tags:
                    self._tags[uid] = value


reader = TagReader()


def jar_with_tag(session: Session, uid: str) -> Jar | None:
    return session.scalars(
        select(Jar).where(Jar.nfc_uid == uid, Jar.archived.is_(False))
    ).first()


def _release(session: Session, uid: str) -> str | None:
    """Take `uid` off whatever has it. A tag marks one thing. Returns the
    name of what it was on, so the page can say so."""
    was = None
    for jar in session.scalars(select(Jar).where(Jar.nfc_uid == uid)):
        jar.nfc_uid, was = None, jar.name
    for ingredient in session.scalars(select(Ingredient).where(Ingredient.nfc_uid == uid)):
        ingredient.nfc_uid, was = None, ingredient.name
    session.flush()
    return was


def assign(session: Session, jar: Jar, uid: str) -> str | None:
    """Give `uid` to `jar`, taking it from whatever jar or ingredient had it."""
    was = _release(session, uid)
    jar.nfc_uid = uid
    session.flush()
    reader.relabel(session)
    return was if was != jar.name else None


def assign_ingredient(session: Session, ingredient: Ingredient, uid: str) -> str | None:
    """Give `uid` to `ingredient`, taking it from whatever had it."""
    was = _release(session, uid)
    ingredient.nfc_uid = uid
    session.flush()
    reader.relabel(session)
    return was if was != ingredient.name else None


def _removed_key(jar: Jar) -> str:
    return f"jar_tag_removed_{jar.id}"


def unassign(session: Session, owner: Jar | Ingredient) -> None:
    """Take the tag off `owner`. A jar's is remembered, so it can be put
    back without the reader (`restore`): on 2026-12-23 a tag was removed
    to give it again while the reader was not answering, and there was no
    way back until the reader was."""
    from app.services import settings_store

    if isinstance(owner, Jar) and owner.nfc_uid:
        settings_store.set_setting(session, _removed_key(owner), owner.nfc_uid)
    owner.nfc_uid = None
    session.flush()
    reader.relabel(session)


def removed_tag(session: Session, jar: Jar) -> str | None:
    """The tag last taken off `jar`, if the jar has none now and nothing
    else has been given that tag since."""
    from app.services import settings_store

    if jar.nfc_uid or jar.id is None:
        return None
    uid = clean_uid(settings_store.get_setting(session, _removed_key(jar)))
    if uid is None or _look_up(session, uid).kind is not None:
        return None
    return uid


def restore(session: Session, jar: Jar) -> bool:
    """Put back the tag last taken off `jar`. False, and nothing changed, if
    there is none or something else has it now."""
    uid = removed_tag(session, jar)
    if uid is None:
        return False
    assign(session, jar, uid)
    return True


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
        tag = self._tags.jar()
        return jar_service.get_jar(session, tag.jar_id) if tag is not None else None

    def candidates(self, session: Session) -> list[Jar]:
        return jar_service.list_jars(session)


_identifier: JarIdentifier = ByTag()


def identifier() -> JarIdentifier:
    return _identifier


def use(new: JarIdentifier) -> None:
    """Swap in another way of telling jars apart (a test, mostly)."""
    global _identifier
    _identifier = new
