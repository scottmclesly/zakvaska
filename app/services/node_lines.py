"""A node's lines, arriving over Wi-Fi, and who is allowed to send them.

A paired node posts the same JSON lines it prints on USB to
`POST /api/nodes/lines` (`docs/node-protocol.md`, section 3). This module
does with each line what the bridge does with it on the other route: a
settled weight or a tare is written down (`services/scale.py`), the live
weight and the node's account of the scale go to the hub
(`services/scale_live.py`), a tag goes to the reader
(`services/jar_ident.py`). The answer carries the commands waiting for the
scale, from the same queue the bridge's posts drain, and an update when a
person has asked for one.

It also holds the two things about a node that are not rows:

- **who it is.** A token made at provisioning, of which the `node` row keeps
  only the SHA-256. `authenticate` is the one check, used by the lines
  endpoint and the firmware download. The older sensor endpoints are a
  bridge's, and who may post to those is `services/bridges.py`.
- **how it is right now** (`registry`): when it was last heard and from
  where, its firmware and slot, its route, and an update on offer. In
  memory, like the live weight, and gone at a restart.

The two helpers at the bottom (`take_live`, `take_tag`) are what the older
endpoints in `routes/sensors.py` do too, so there is one of each.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.base import utcnow
from app.models.node import BOX_NODE, COUNTER_NODE, Node
from app.services import ingredients as ingredient_service
from app.services import box_live, jar_ident, scale_live, station
from app.services import scale as scale_service

#: The most a node sends at once is 8 kB. Twice that is somebody else.
MAX_BODY = 16 * 1024
#: A node posts at least every 10 s. Not heard for this long, it is not
#: called online.
FRESH_S = 30.0
#: A pairing that was begun and never used is forgotten after this.
PENDING_S = 10 * 60.0
#: An update that was offered and never finished is given up on.
OTA_GIVE_UP_S = 15 * 60.0

ASKED, STARTED, DONE, FAILED = "asked", "started", "done", "failed"

#: What the counter node says about its link to the scale, which the hub
#: follows. Anything else in a `state` is about the node itself.
SCALE_STATES = frozenset({"scanning", "connecting", "ready", "scale_off", "disconnected"})

_MAC = re.compile(r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class LineError(ValueError):
    """What was sent is not something this takes, in words worth sending back."""


# --- who a node is -----------------------------------------------------------


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_mac(raw: object) -> str | None:
    """A Wi-Fi address as it is kept: lower case with colons. Else None."""
    if not isinstance(raw, str):
        return None
    mac = raw.strip().lower().replace("-", ":")
    return mac if _MAC.match(mac) else None


def any_paired(session: Session) -> bool:
    """Whether anything holds a token: a node, or a bridge."""
    return (
        session.scalars(select(Node.id).where(Node.token_sha256.is_not(None)).limit(1)).first()
        is not None
    )


def by_mac(session: Session, mac: str) -> Node | None:
    return session.scalars(select(Node).where(Node.mac == mac)).first()


def pair(
    session: Session,
    mac: str,
    token_sha256: str,
    *,
    kind: str,
    fw: str | None = None,
    chip: str | None = None,
    ip: str | None = None,
    server_url: str | None = None,
    now: datetime | None = None,
) -> Node:
    """Write down that the node at `mac` holds the token with this hash.
    Its row is made if this is the first time, and the token before, if
    there was one, stops working."""
    node = by_mac(session, mac)
    if node is None:
        node = Node(kind=kind, mac=mac)
        session.add(node)
    node.kind = kind
    node.token_sha256 = token_sha256
    node.paired_at = now or utcnow()
    node.fw = fw or node.fw
    node.chip = chip or node.chip
    node.last_ip = ip or node.last_ip
    node.server_url = server_url or node.server_url
    session.commit()
    registry.forget_pending(mac)
    return node


def authenticate(session: Session, token: object, mac: object) -> Node | None:
    """The paired node this token and address belong to, or None.

    A token that was handed out a moment ago and is being used for the
    first time counts: the node can be quicker to post than the app is to
    hear that provisioning worked, and turning it away then would cost it a
    minute of silence."""
    address = clean_mac(mac)
    if address is None or not isinstance(token, str) or not TOKEN.match(token):
        return None
    given = hash_token(token)
    node = by_mac(session, address)
    if node is not None and node.token_sha256 and hmac.compare_digest(node.token_sha256, given):
        return node
    waiting = registry.pending(address)
    if waiting is not None and hmac.compare_digest(waiting.token_sha256, given):
        return pair(
            session, address, given,
            kind=waiting.kind, fw=waiting.fw, chip=waiting.chip, server_url=waiting.server_url,
        )
    return None


def feeding_in_progress() -> bool:
    """A guided feed that has been started and not yet saved or left."""
    feed = station.current()
    return feed is not None and feed.feeding_id is None


# --- how a node is, right now -------------------------------------------------


@dataclass(frozen=True)
class Offer:
    """An update a person asked for, and how far it has got."""

    version: str
    url: str
    size: int
    sha256: str
    state: str = ASKED
    error: str | None = None
    at: float = 0.0

    @property
    def open(self) -> bool:
        return self.state in (ASKED, STARTED)

    def answer(self) -> dict[str, Any]:
        return {"url": self.url, "version": self.version, "size": self.size, "sha256": self.sha256}


@dataclass(frozen=True)
class LiveNode:
    mac: str
    kind: str
    ip: str | None = None
    fw: str | None = None
    chip: str | None = None
    slot: str | None = None
    pending: bool = False
    #: "wifi" while its posts arrive; what it last said otherwise.
    route: str | None = None
    #: The last thing it said about itself (`wifi_up`, `idle`, `rollback`...).
    state: str | None = None
    #: What it last said of its tag reader (`ready`, `absent`), and when a
    #: tag was last on it: without these, a reader that has come unplugged
    #: and a tag that is simply not there look the same from here.
    reader: str | None = None
    tag_at: datetime | None = None
    #: How the reader is wired ("i2c", "uart"), the tap tag's state
    #: ("present", "missing", "written", "same", "failed", "absent") and the
    #: link it holds, and the LED stick ("ready", "none", "failed").
    transport: str | None = None
    taptag: str | None = None
    taptag_url: str | None = None
    leds: str | None = None
    seen: float = 0.0
    seen_at: datetime | None = None
    posts: int = 0
    offer: Offer | None = None


@dataclass(frozen=True)
class Pending:
    token_sha256: str
    kind: str
    fw: str | None
    chip: str | None
    server_url: str | None
    until: float


class Registry:
    """Every node heard from since the app started, by address."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """Forget everything. For tests, and nothing else."""
        with self._lock:
            self._nodes: dict[str, LiveNode] = {}
            self._pending: dict[str, Pending] = {}
        globals().get("_reader_seen", {}).clear()

    def now(self) -> float:
        return self._clock()

    # A pairing under way.

    def expect(
        self, mac: str, token_sha256: str, *, kind: str,
        fw: str | None = None, chip: str | None = None, server_url: str | None = None,
    ) -> None:
        """A token is about to be given to the node at `mac`."""
        with self._lock:
            self._pending[mac] = Pending(
                token_sha256, kind, fw, chip, server_url, self._clock() + PENDING_S
            )

    def pending(self, mac: str) -> Pending | None:
        with self._lock:
            waiting = self._pending.get(mac)
            if waiting is not None and self._clock() > waiting.until:
                del self._pending[mac]
                return None
            return waiting

    def forget_pending(self, mac: str) -> None:
        with self._lock:
            self._pending.pop(mac, None)

    # A node heard from.

    def heard(self, node: Node, **about: Any) -> LiveNode:
        """One post from `node`. Returns it as it now stands."""
        with self._lock:
            now = self._clock()
            before = self._nodes.get(node.mac) or LiveNode(mac=node.mac, kind=node.kind)
            live = replace(
                before, kind=node.kind, route="wifi", seen=now, seen_at=utcnow(),
                posts=before.posts + 1, **about,
            )
            offer = live.offer
            if offer is not None and offer.open:
                if live.fw == offer.version:
                    offer = replace(offer, state=DONE)
                elif now - offer.at > OTA_GIVE_UP_S:
                    offer = replace(offer, state=FAILED, error="no word")
                live = replace(live, offer=offer)
            self._nodes[node.mac] = live
            return live

    def reader_said(self, mac: str, state: str | None = None, tag: bool = False) -> None:
        """The node's word on its tag reader, or a tag seen on it."""
        with self._lock:
            live = self._nodes.get(mac)
            if live is None:
                return
            if state is not None:
                live = replace(live, reader=state)
            if tag:
                live = replace(live, reader="ready", tag_at=utcnow())
            self._nodes[mac] = live

    def device_said(self, mac: str, **about: str | None) -> None:
        """The node's word on one of its devices: the reader's transport,
        the tap tag, the LED stick."""
        with self._lock:
            live = self._nodes.get(mac)
            if live is not None:
                self._nodes[mac] = replace(live, **{k: v for k, v in about.items() if v is not None})

    def said(self, mac: str, state: str, obj: dict[str, Any]) -> None:
        """A `status` line about the node itself."""
        with self._lock:
            live = self._nodes.get(mac)
            if live is None:
                return
            if state == "route":
                if obj.get("route") in ("wifi", "usb"):
                    live = replace(live, route=obj["route"])
            else:
                live = replace(live, state=state)
            offer = live.offer
            if offer is not None and offer.open:
                if state == "ota_start":
                    offer = replace(offer, state=STARTED)
                elif state in ("ota_failed", "rollback"):
                    error = obj.get("error") if state == "ota_failed" else "rollback"
                    offer = replace(
                        offer, state=FAILED, error=error if isinstance(error, str) else "failed"
                    )
                live = replace(live, offer=offer)
            self._nodes[mac] = live

    def get(self, mac: str) -> LiveNode | None:
        with self._lock:
            return self._nodes.get(mac)

    def online(self, mac: str) -> LiveNode | None:
        """The node, if it has posted lately."""
        with self._lock:
            live = self._nodes.get(mac)
            if live is None or self._clock() - live.seen > FRESH_S:
                return None
            return live

    def reader_down(self) -> bool:
        """A counter node that is posting says its tag reader is not
        answering. Then no tag will read, whatever is held to it, and a
        page waiting for one should say so rather than keep asking."""
        with self._lock:
            now = self._clock()
            return any(
                live.kind == COUNTER_NODE and live.reader == "absent" and now - live.seen <= FRESH_S
                for live in self._nodes.values()
            )

    def heard_since(self, mac: str, when: float) -> bool:
        with self._lock:
            live = self._nodes.get(mac)
            return live is not None and live.seen >= when

    # An update.

    def offer(self, mac: str, offer: Offer) -> None:
        with self._lock:
            live = self._nodes.get(mac)
            if live is not None:
                self._nodes[mac] = replace(live, offer=replace(offer, at=self._clock()))

    def withdraw(self, mac: str) -> None:
        with self._lock:
            live = self._nodes.get(mac)
            if live is not None:
                self._nodes[mac] = replace(live, offer=None)


registry = Registry()


# --- the lines -----------------------------------------------------------------


def _header(value: str | None, limit: int) -> str | None:
    cleaned = (value or "").strip()
    return cleaned[:limit] or None


def handle(
    session: Session,
    node: Node,
    body: str,
    *,
    ip: str | None = None,
    fw: str | None = None,
    chip: str | None = None,
    slot: str | None = None,
    pending: bool = False,
    hub: scale_live.Hub | None = None,
) -> dict[str, Any]:
    """Everything one post holds, and the answer to it.

    A line that is not understood is passed over, as the bridge passes over
    boot chatter: a newer node may say more than this app knows. An empty
    body is a heartbeat."""
    hub = hub or scale_live.hub
    fw, chip, slot = _header(fw, 32), _header(chip, 16), _header(slot, 16)
    about = {k: v for k, v in (("ip", ip), ("fw", fw), ("chip", chip), ("slot", slot)) if v}
    registry.heard(node, pending=pending, **about)
    if (fw and fw != node.fw) or (chip and chip != node.chip) or (ip and ip != node.last_ip):
        node.fw, node.chip, node.last_ip = fw or node.fw, chip or node.chip, ip or node.last_ip
        session.commit()
    hub.seen()

    lines = []
    for raw in body.splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            lines.append(obj)
    # The live readings in one post were taken a little apart, by the node's
    # own clock (`ts`, milliseconds since it started). The newest is now;
    # the others are that much before it.
    stamps = [_stamp(obj) for obj in lines if obj.get("type") == "live"]
    newest = max((s for s in stamps if s is not None), default=None)
    box_node = node.kind == BOX_NODE
    for obj in lines:
        if box_node:
            _take_box(session, node, obj)
            continue
        stamp = _stamp(obj)
        ago = (newest - stamp) / 1000.0 if newest is not None and stamp is not None else 0.0
        _take(session, node, obj, hub, ago)

    # The waiting host lines are the counter node's, and the box node must
    # not take them from it. It is told one thing: to photograph often for a
    # while, when the camera is being aimed (`box_live.aim`).
    answer: dict[str, Any] = {
        "commands": box_live.aim.lines(utcnow()) if box_node else counter_commands(session, hub)
    }
    live = registry.get(node.mac)
    offer = live.offer if live else None
    # Not while a feed is being weighed out: the node restarts into the new
    # image, and the scale's readings stop while it does.
    if offer is not None and offer.state == ASKED and (box_node or not feeding_in_progress()):
        answer["ota"] = offer.answer()
    return answer


def _take_box(session: Session, node: Node, obj: dict[str, Any]) -> None:
    """One of the box node's lines: its readings and photographs, and what
    it says about itself (an update starting, a rollback)."""
    from app.services import box_node

    if obj.get("type") == "status" and isinstance(obj.get("state"), str):
        state = obj["state"][:32]
        registry.said(node.mac, state, obj)
        # The box node says little, and all of it is worth a line: its camera
        # coming and going, a photograph it could not send, its sensors.
        _log.info("box node %s: %s", node.mac, state)
        if state in ("camera_ok", "camera_absent"):
            box_live.aim.camera_said(state == "camera_ok")
    else:
        box_node.take(session, node.mac, node.kind, obj, utcnow())


_log = logging.getLogger("zakvaska.nodes")
#: What each node last said of its reader, so only a change is logged.
_reader_seen: dict[str, tuple[str, Any]] = {}


def _log_reader(mac: str, obj: dict[str, Any]) -> None:
    """Write the reader's changes to the log: a state that changed, and any
    of the counts that mean it needed help (docs/feed-flow.md, table A): a
    nudge (a jar on the scale and no tag read: set up again), a cure (a tag
    read straight after one, so the reader HAD gone deaf), a stall, the
    reader lost. The minute-by-minute repeat of the same state is not logged.
    A cure is the check for the fault coming back: it is a warning."""
    state = str(obj.get("state"))[:16]
    counts = tuple(obj.get(key) for key in ("nudges", "cures", "stalls", "lost", "tx_off"))
    # A reader that is not answering counts another `lost` every ten seconds:
    # that is the same news, and is written once an hour, not once a minute
    # (1.25.1 wrote 1,100 such lines in the eighteen hours of 2026-12-22).
    if state != "ready":
        counts = (int(time.monotonic() // 3600),)
    seen = (state, counts)
    before = _reader_seen.get(mac)
    if before == seen:
        return
    _reader_seen[mac] = seen
    up = obj.get("up_s")
    up_h = f"{up / 3600:.1f} h" if isinstance(up, (int, float)) and not isinstance(up, bool) else "?"

    def grew(index: int) -> bool:
        if state != "ready" or before is None or len(before[1]) <= index:
            return False
        now, was = counts[index], before[1][index]
        return isinstance(now, int) and isinstance(was, int) and now > was

    level = logging.WARNING if state != "ready" or grew(1) or grew(2) or grew(3) or grew(4) else logging.INFO
    _log.log(
        level,
        "tag reader %s: %s (node up %s, rounds %s, polls %s, found %s, set up again %s, nudges %s, "
        "cures %s, stalls %s, lost %s, timeouts %s, bad %s, sendfail %s, tx %s, tx off %s, "
        "bus err %s sda %s scl %s, heap %s, restart reason %s, "
        "reader's address %s, tap tag addresses answering %s, power cuts %s)",
        mac, state, up_h,
        *(str(obj.get(key, "?"))[:16] for key in (
            "rounds", "polls", "found", "reinits", "nudges", "cures", "stalls", "lost",
            "timeouts", "bad", "sendfail", "tx", "tx_off", "err", "sda", "scl", "heap", "rr",
            "probe", "tap", "cuts",
        )),
    )


def _stamp(obj: dict[str, Any]) -> int | None:
    ts = obj.get("ts")
    return ts if isinstance(ts, int) and not isinstance(ts, bool) and ts >= 0 else None


def _take(
    session: Session, node: Node, obj: dict[str, Any], hub: scale_live.Hub, ago: float = 0.0
) -> None:
    kind = obj.get("type")
    try:
        if kind == "live":
            take_live(session, {"g": obj.get("g"), "stable": obj.get("stable")}, hub, ago)
        elif kind == "status" and isinstance(obj.get("state"), str):
            state = obj["state"]
            if state in SCALE_STATES:
                hub.node_state(state)
            else:
                registry.said(node.mac, state, obj)
        elif kind == "ack" and isinstance(obj.get("op"), str):
            take_live(session, {"ack": obj["op"], "ok": obj.get("ok")}, hub)
        elif kind == "food" and isinstance(obj.get("name"), str):
            take_live(session, {"food": obj["name"]}, hub)
        elif kind in ("tag", "tag_gone") and isinstance(obj.get("uid"), str):
            registry.reader_said(node.mac, tag=kind == "tag")
            take_tag(session, {"uid": obj["uid"], "present": kind == "tag"})
        elif kind in DEVICE_LINES:
            take_device_line(session, obj, node.mac)
        elif kind == "nfc" and isinstance(obj.get("state"), str):
            _log_reader(node.mac, obj)
            registry.reader_said(node.mac, state=obj["state"][:16])
            if isinstance(obj.get("transport"), str):
                registry.device_said(node.mac, transport=obj["transport"][:8])
            if obj["state"] == "absent":
                take_tag(session, {"present": False})
        elif kind in ("weight", "tare"):
            event = {"type": kind, "device": node.kind}
            if kind == "weight":
                event["g"] = obj.get("g")
                event["stable"] = bool(obj.get("stable", True))
            ts = obj.get("ts")
            if isinstance(ts, int) and not isinstance(ts, bool) and ts >= 0:
                event["ts"] = ts
            scale_service.record(session, event)
            if kind == "tare":
                hub.tared()  # a feed under way keeps its weights (`station`)
    except (LineError, scale_service.ScaleError):
        pass  # a line that does not hold up is dropped; the rest still count


# --- the weigh station's own devices ------------------------------------------

#: Lines about the node's devices other than the scale and the reader's tags.
DEVICE_LINES = frozenset({"i2c", "taptag", "leds", "sticker"})


def take_device_line(session: Session, obj: dict[str, Any], mac: str | None = None) -> None:
    """The tap tag checked or written, the LED stick, a gift sticker's
    result. `mac` is the node's when it came over Wi-Fi; a bridge's lines
    have none, and only the stick, the tag and the sticker's result matter
    from there."""
    from app.services import gift, ledbar, tap

    kind = obj.get("type")
    state = obj.get("state") if isinstance(obj.get("state"), str) else None
    if kind == "leds":
        ledbar.feed.stick(state == "ready")
    if kind == "i2c" and obj.get("device") == "st25dv64":
        tap.link_feed.tag(state in ("present", "partial"), fresh=True)
    elif kind == "taptag" and state in ("written", "same"):
        tap.link_feed.tag(True)
    if kind == "sticker":
        gift.writer.result(obj)
    elif mac is None:
        return
    elif kind == "i2c" and obj.get("device") == "st25dv64":
        registry.device_said(mac, taptag=(state or "")[:16] or None)
    elif kind == "taptag":
        url = obj.get("url") if isinstance(obj.get("url"), str) else None
        registry.device_said(mac, taptag=(state or "")[:16] or None, taptag_url=url[:300] if url else None)
    elif kind == "leds":
        registry.device_said(mac, leds=(state or "")[:16] or None)


def counter_commands(session: Session, hub: scale_live.Hub | None = None) -> list[str]:
    """Every host line waiting for the counter node: the scale's commands
    (only while it is reading), the LED stick's line, the tap tag's link,
    a gift sticker."""
    from app.services import gift, ledbar, tap

    hub = hub or scale_live.hub
    return (
        hub.take_commands() + ledbar.feed.take(session) + tap.link_feed.take(session) + gift.writer.take_lines()
    )


# --- what the older endpoints do too -------------------------------------------


def take_live(
    session: Session, payload: dict[str, Any], hub: scale_live.Hub | None = None, ago: float = 0.0
) -> None:
    """One thing for the live hub: a reading (`g`), the node's state, an
    `ack`, or a `food` chosen on the scale. Raises LineError."""
    hub = hub or scale_live.hub
    if "g" in payload:
        grams = payload["g"]
        if (
            isinstance(grams, bool)
            or not isinstance(grams, (int, float))
            or not -scale_service.MAX_GRAMS <= grams <= scale_service.MAX_GRAMS
        ):
            raise LineError('"g" must be a weight in grams.')
        hub.publish(float(grams), payload.get("stable") is True, ago)
        # The scale pressed twice at the end of a feed is its Save button,
        # and this is the first place after it with the notebook open.
        station.save_if_asked(session, now=utcnow())
        # A jar whose tag was just read, now at rest on the scale, starts
        # its own feed. Costs nothing when no tag was read.
        station.start_by_tag(session)
        # The scale is listening: if its food menu is out of date, now is
        # when it can be told. Costs nothing when there is nothing to send.
        ingredient_service.sync_if_needed(session, hub)
    elif isinstance(payload.get("ack"), str):
        ok = payload.get("ok") is True
        hub.ack(payload["ack"].lower(), ok)
        if payload["ack"].lower() == "4440":
            ingredient_service.menu_ack(session, ok, hub)
    elif isinstance(payload.get("food"), str):
        # Chosen with the scale's own keys: as good as a tap of its tag.
        chosen = ingredient_service.by_name(session, payload["food"])
        feed = station.current()
        if chosen is not None and feed is not None:
            feed.on_ingredient(chosen.id, chosen.name, "scale")
    elif isinstance(payload.get("state"), str):
        if payload["state"] in SCALE_STATES:
            hub.node_state(payload["state"])
    elif isinstance(payload.get("line"), dict) and payload["line"].get("type") in DEVICE_LINES:
        # A bridge passing on one of the node's device lines.
        take_device_line(session, payload["line"])
    else:
        raise LineError('Send "g", "state", "ack", "food" or "line".')


def take_tag(session: Session, payload: dict[str, Any]) -> jar_ident.OnReader | None:
    """A tag on the reader, or off it. Returns what is on it, or None when
    this was a tag leaving. An ingredient's tag arriving is a tap: the feed
    in progress is told. Raises LineError."""
    present = payload.get("present", True)
    if not isinstance(present, bool):
        raise LineError('"present" must be true or false.')
    uid = jar_ident.clean_uid(payload.get("uid")) if "uid" in payload else None
    if "uid" in payload and uid is None:
        raise LineError('"uid" must be 4 to 10 bytes of hex.')
    if not present:
        jar_ident.reader.left(uid)
        return None
    if uid is None:
        raise LineError('Send the tag\'s "uid".')
    tag, tapped = jar_ident.reader.arrived(session, uid)
    feed = station.current()
    if tapped and tag.kind == jar_ident.JAR and feed is not None:
        feed.see_jar(tag)  # the wrong jar stops the feed; the right one frees it
    if tapped and tag.kind == jar_ident.INGREDIENT:
        jar_ident.reader.supply_tap(tag)  # for a phone's /tap in the next half minute
    if tapped and tag.kind == jar_ident.INGREDIENT and feed is not None:
        feed.on_ingredient(tag.ingredient_id, tag.ingredient_name, "tag")
    if tapped and tag.kind == jar_ident.JAR and feed is None:
        # A jar tapped at any other time is a jar asked after: the pages
        # that are open go to it (GET /api/station/tap). If it is standing
        # on the scale, its feed starts (now, or with the reading that
        # finds it at rest).
        jar_ident.reader.tap(tag)
        station.start_by_tag(session)
    return tag
