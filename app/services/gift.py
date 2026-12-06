"""Gift loaf stickers: a link to a page about the loaf, on an NTAG215.

A loaf given away carries a sticker. A phone held to it opens a static page
kept in this repository (`site/loaf/`, published to Netlify by
`scripts/deploy_loaf_site.py`), and
everything the page shows travels **in the link itself**, after the `#`:
the day it was baked, the loaf's name, and its flours with their share.
Nothing after a `#` is ever sent to a server, Netlify's included, so there is
no server, no record of who opened it, and nothing personal in it: no
names of people, no jars, no notebook address.

    https://zakvaska-loaf.netlify.app/loaf/#v=1&d=2026-12-05&n=Borodinsky&f=Whole%20rye~85.Bread%20flour~15

`f` is the flours as `name~percent`, joined by `.`; each name is
percent-encoded, so a `.` or `~` in a name cannot be mistaken for one.
`p`, when there is one, is the name of the loaf's photo, published beside
the page (`services/gift_photo.py`, off by default): the one thing a sticker
points at that is not in the link itself.

The link is kept to what an NTAG215's NDEF memory holds with room over: the
record's payload in one short record (at most 254 bytes after `https://`).
A long name is cut short and the smallest flours are left off first.

Writing (`Writer`): a person asks on the bake's page, then holds a blank
sticker to the counter node's reader. The writer waits for a tag that marks
**nothing** to be on the reader, and only then sends the node one line
(`sticker <uid> <link> <sum>`), for that tag by its UID. It refuses, here,
before the node is asked:

- a tag that is a jar's or a supply's (`jar_ident`), whatever is asked;
- a tag whose UID is not seven bytes: a MIFARE Classic fob has four, and an
  NTAG always seven.

The node refuses again on its side (an NTAG, by its answer to selection; a
writeable NTAG215, by its capability container), writes from page 4 only,
never locks, and reads the whole back before it says `ok`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from urllib.parse import quote

from app.models.bake import Bake
from app.models.enums import IngredientRole
from app.services import jar_ident

#: Where the page is published (Netlify, from `site/`). Until there is a
#: domain of its own: a sticker already given away keeps the address it was
#: written with, so a change here should leave this one answering.
PAGE = "https://zakvaska-loaf.netlify.app/loaf/"
#: The NDEF short record holds 255 bytes of payload: one for the prefix code,
#: so 254 after `https://`.
MAX_AFTER_SCHEME = 254
NAME_MAX = 60
#: How long a job waits for a sticker to be held to the reader.
WAIT_S = 60.0
#: How long a finished job's outcome stays to be shown.
SHOW_S = 120.0

WAITING, SENT, DONE, FAILED = "waiting", "sent", "done", "failed"

_SAFE = "-_!*'()"  # left as they are inside a name; everything else is encoded


def _enc(text: str) -> str:
    # quote() leaves "." and "~" alone always; here they are separators.
    return quote(text, safe=_SAFE).replace(".", "%2E").replace("~", "%7E")


def flours_of(bake: Bake) -> list[tuple[str, int]]:
    """The loaf's flours and each one's share of the flour, largest first."""
    lines = [i for i in bake.version.ingredients if i.role is IngredientRole.FLOUR]
    total = sum(i.baker_pct for i in lines) or 0.0
    if total <= 0:
        return []
    shares = [(i.name.strip(), round(100.0 * i.baker_pct / total)) for i in lines if i.name.strip()]
    return sorted(shares, key=lambda pair: -pair[1])


def loaf_link(name: str, baked: date | None, flours: list[tuple[str, int]], page: str = PAGE,
              photo: str | None = None) -> str:
    """The sticker's link, kept within what the sticker holds. The photo's
    name is never cut: the name and flours give way to it."""
    name = " ".join(name.split())[:NAME_MAX] or "A loaf"
    parts = ["v=1"]
    if baked is not None:
        parts.append(f"d={baked.isoformat()}")
    if photo:
        parts.append(f"p={photo}")

    def build(name: str, flours: list[tuple[str, int]]) -> str:
        fields = [*parts, f"n={_enc(name)}"]
        if flours:
            fields.append("f=" + ".".join(f"{_enc(n)}~{max(p, 0)}" for n, p in flours))
        return f"{page}#{'&'.join(fields)}"

    def fits(link: str) -> bool:
        return len(link.encode()) - len("https://") <= MAX_AFTER_SCHEME

    kept = list(flours)
    link = build(name, kept)
    while not fits(link) and kept:
        kept.pop()  # the smallest share goes first
        link = build(name, kept)
    while not fits(link) and len(name) > 1:
        name = name[: max(1, len(name) - 4)]
        link = build(name, kept)
    return link


def link_for(bake: Bake, page: str = PAGE, photo: str | None = None) -> str:
    baked = (bake.finished_at or bake.started_at or bake.created_at)
    return loaf_link(bake.version.recipe.name, baked.date() if baked else None, flours_of(bake), page, photo)


def sticker_line(uid: str, link: str) -> str:
    """The host line for the node: the UID, the link and the link's byte sum."""
    return f"sticker {uid} {link} {sum(link.encode()) & 0xFF:02x}"


# --- writing one ------------------------------------------------------------------


class Refused(ValueError):
    """Not written, and why, in words for the page."""


@dataclass(frozen=True)
class Job:
    bake_id: int
    link: str
    state: str = WAITING
    uid: str | None = None
    why: str | None = None
    at: float = 0.0
    #: Said beside the job: why the photo is not on this sticker, if it was meant to be.
    note: str | None = None


#: The node's reasons, as a person reads them.
WHY = {
    "not_ntag": "That tag is not an NTAG sticker.",
    "mifare_classic": "That is a fob, not a sticker. Fobs are never written to.",
    "not_ntag215": "That sticker is not a blank, writeable NTAG215.",
    "read": "The sticker moved before it could be read. Hold it still and try again.",
    "write": "The sticker moved while it was being written. Hold it still and try again.",
    "verify": "What was read back was not what was written. Try again.",
    "no_tag": "No sticker was held to the reader in time.",
    "no_reader": "The counter node's reader is not answering.",
    "too_long": "The link was too long for the sticker.",
    "busy": "The reader was busy with another sticker.",
    "bad_line": "The node did not take the request. Try again.",
}


class Writer:
    """The one sticker being written, if any. In memory, like the reader."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 tags: jar_ident.TagReader | None = None) -> None:
        self._clock = clock
        self._tags = tags
        self._lock = threading.Lock()
        self._job: Job | None = None

    @property
    def tags(self) -> jar_ident.TagReader:
        return self._tags or jar_ident.reader

    def reset(self) -> None:
        with self._lock:
            self._job = None

    def start(self, bake: Bake, photo: str | None = None, note: str | None = None) -> Job:
        with self._lock:
            self._job = Job(bake.id, link_for(bake, photo=photo), at=self._clock(), note=note)
            return self._job

    def cancel(self) -> None:
        with self._lock:
            self._job = None

    def job(self, bake_id: int | None = None) -> Job | None:
        """The job, while it is waiting or for a while after it ended."""
        with self._lock:
            job = self._job
            if job is None or (bake_id is not None and job.bake_id != bake_id):
                return None
            age = self._clock() - job.at
            if job.state in (WAITING, SENT) and age > WAIT_S + 10:
                job = self._job = replace(job, state=FAILED, why=WHY["no_tag"], at=self._clock())
            elif job.state in (DONE, FAILED) and age > SHOW_S:
                self._job = None
                return None
            return job

    def blocker(self) -> str | None:
        """Why the tag on the reader will not be written, if one is there
        and none is blank: in words for the page."""
        for tag in self.tags.all():
            if tag.kind == jar_ident.JAR:
                return f"The tag on the reader is {tag.jar_name}'s. Jar tags are never written to."
            if tag.kind == jar_ident.INGREDIENT:
                return f"The tag on the reader is {tag.ingredient_name}'s. Supply tags are never written to."
        return None

    @staticmethod
    def check(tag: jar_ident.OnReader) -> None:
        """Raises Refused for a tag no sticker may be written to."""
        if tag.kind == jar_ident.JAR:
            raise Refused(f"That is {tag.jar_name}'s tag.")
        if tag.kind == jar_ident.INGREDIENT:
            raise Refused(f"That is {tag.ingredient_name}'s tag.")
        if len(tag.uid) != 14:
            raise Refused(WHY["mifare_classic"])

    def take_lines(self) -> list[str]:
        """The sticker line, once, when a blank tag is on the reader."""
        with self._lock:
            job = self._job
            if job is None or job.state != WAITING:
                return []
            if self._clock() - job.at > WAIT_S:
                self._job = replace(job, state=FAILED, why=WHY["no_tag"], at=self._clock())
                return []
            blank = [t for t in self.tags.all() if t.kind is None]
            if len(blank) != 1:
                return []  # none yet, or two blank tags at once: which one is meant is not known
            tag = blank[0]
            try:
                self.check(tag)
            except Refused:
                return []
            self._job = replace(job, state=SENT, uid=tag.uid, at=self._clock())
            return [sticker_line(tag.uid, job.link)]

    def result(self, obj: dict[str, Any]) -> None:
        """The node's `sticker` line."""
        with self._lock:
            job = self._job
            if job is None or job.state != SENT:
                return
            uid = obj.get("uid")
            if isinstance(uid, str) and uid != job.uid:
                return
            if obj.get("ok") is True:
                self._job = replace(job, state=DONE, at=self._clock())
            else:
                why = obj.get("why") if isinstance(obj.get("why"), str) else ""
                self._job = replace(job, state=FAILED, why=WHY.get(why, "The sticker was not written."),
                                    at=self._clock())


writer = Writer()

