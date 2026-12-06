"""Where a phone tapped on the counter's tag should go.

The counter node keeps one link on its ST25DV64 tag: this notebook's `/tap`
(firmware `src/st25dv.cpp`). Holding a phone to it opens that link, and this
decides where it lands, first match wins:

1. **The phone is not paired**: pairing, then back here (`routes/tap.py`
   and the pairing requests in `services/devices.py`).
2. **A supply's fob was read in the last 30 seconds**: that product, with the
   barcode scanner ready (a new bag, about to be logged).
3. **A jar is on the scale**: its tag on the reader, or the feed in progress.
   Something in front of the reader now says more than a loaf from yesterday.
4. **A bake has finished and has no photo yet**: that bake's "add a photo".
5. Otherwise **the jar next due for a feed**, or the home page if none is.

Only the first is the route's; this module is 2 to 5, so their order is
tested on its own.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.bake import Bake
from app.models.enums import BakeStatus, JarState, PhotoOwner
from app.models.photo import Photo
from app.services import jar_ident

#: A fob read this recently is what the phone came for.
SUPPLY_S = 30.0
#: A bake finished longer ago than this is not "just out of the oven".
BAKE_RECENT = timedelta(hours=36)


def bake_wanting_photo(session: Session, now: datetime) -> Bake | None:
    """The latest bake that finished lately, is kept, and has no photo."""
    photos = (
        select(func.count(Photo.id))
        .where(Photo.owner_type == PhotoOwner.BAKE, Photo.owner_id == Bake.id)
        .scalar_subquery()
    )
    return session.scalars(
        select(Bake)
        .where(
            Bake.status.in_((BakeStatus.DONE, BakeStatus.FAILED)),
            Bake.archived.is_(False),
            Bake.finished_at.is_not(None),
            Bake.finished_at >= now - BAKE_RECENT,
            photos == 0,
        )
        .order_by(Bake.finished_at.desc(), Bake.id.desc())
        .limit(1)
    ).first()


def jar_on_scale() -> int | None:
    from app.services import station

    tag = jar_ident.reader.jar()
    if tag is not None:
        return tag.jar_id
    feed = station.current()
    return feed.jar_id if feed is not None and feed.feeding_id is None else None


def next_due_jar(session: Session, now: datetime) -> int | None:
    from app.services import jars as jar_service

    for card in jar_service.dashboard(session, now):  # overdue first, then soonest due
        if card.jar.state is JarState.ACTIVE and card.status.next_due_at is not None:
            return card.jar.id
    return None


def destination(session: Session, now: datetime) -> str:
    """Where a paired phone's tap goes (rules 2 to 5)."""
    supply = jar_ident.reader.recent_supply(SUPPLY_S)
    if supply is not None and supply.ingredient_id is not None:
        return f"/supplies/{supply.ingredient_id}?scan=1#scan"
    jar_id = jar_on_scale()
    if jar_id is not None:
        return f"/jars/{jar_id}"
    bake = bake_wanting_photo(session, now)
    if bake is not None:
        return f"/bakes/{bake.id}#add-photo"
    jar_id = next_due_jar(session, now)
    if jar_id is not None:
        return f"/jars/{jar_id}"
    return "/"


# --- the link on the tag --------------------------------------------------------

#: The link is sent again this often, so a node that restarted gets it back.
LINK_EVERY_S = 60.0


def tag_link(session: Session) -> str | None:
    """Where a phone reaches this notebook's `/tap`, or None if none can.

    By number, not by `zakvaska.local`: every phone can open an address,
    not every Android can find a `.local` name. The node rewrites the tag
    when it changes."""
    from app import lan
    from app.config import get_settings

    status = lan.phone_status(session)
    if status.up and status.ip and status.port:
        return f"http://{status.ip}:{status.port}/tap"
    if status.main:
        ip = lan.lan_ip()
        return f"http://{ip}:{get_settings().port}/tap" if ip else None
    return None


def taplink_line(url: str) -> str:
    """The host line that gives the node its tag's link (firmware lib/hostline)."""
    return f"taplink {url} {sum(url.encode()) & 0xFF:02x}"


class LinkFeed:
    """Sends the tap tag's link to a node that has said it has the tag:
    when it changes, and again every LINK_EVERY_S. Over Wi-Fi the node can
    work out an address itself; over the USB bridge it cannot, and this is
    how the tag gets one there."""

    def __init__(self, clock=None) -> None:
        import threading
        import time

        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._tag = False
            self._sent: str | None = None
            self._sent_at = 0.0

    def tag(self, present: bool, *, fresh: bool = False) -> None:
        """A node said it has the tag. `fresh` when it has just started (its
        boot check): it has forgotten the link, so it goes again now."""
        with self._lock:
            self._tag = present
            if not present or fresh:
                self._sent = None

    def take(self, session: Session) -> list[str]:
        with self._lock:
            if not self._tag:
                return []
        url = tag_link(session)
        if url is None:
            return []
        now = self._clock()
        with self._lock:
            if url == self._sent and now - self._sent_at < LINK_EVERY_S:
                return []
            self._sent, self._sent_at = url, now
        return [taplink_line(url)]


link_feed = LinkFeed()
