"""The box node's lines, when they come over Wi-Fi.

On USB a bridge reads the box node's lines and posts a reading to
`/api/sensors/box` and a photograph to `/api/sensors/box/image`. On Wi-Fi the
node posts the same lines to `/api/nodes/lines` (`services/node_lines.py`),
and this does with them what the bridge does: a `box` line is a reading
(`services/box.record_reading`), and `image`, `chunk` ... `image_end` lines
are a photograph to be put back together and kept (`services/box.store_frame`).

A photograph is about five posts of lines, so its pieces are held here, in
memory, by node, between posts. Only a photograph that is all there, the
right length and matches its checksum is kept; anything else is dropped. A
restart of the app loses the one in progress, and the next comes five
minutes later.
"""

from __future__ import annotations

import base64
import binascii
import logging
import threading
import time
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.services import box

log = logging.getLogger(__name__)

#: A photograph whose pieces stop coming for this long is given up.
STALE_S = 120.0


@dataclass
class _Photo:
    id: int
    size: int
    count: int
    parts: dict[int, bytes] = field(default_factory=dict)
    at: float = 0.0


class Assembler:
    """The photographs on their way, one per node."""

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._photos: dict[str, _Photo] = {}

    def reset(self) -> None:
        """Forget everything. For tests."""
        with self._lock:
            self._photos.clear()

    def feed(self, mac: str, obj: dict[str, Any]) -> bytes | None:
        """One `image`, `chunk` or `image_end` line. Returns the whole JPEG
        when this line completes one."""
        kind = obj.get("type")
        ident = obj.get("id")
        if not isinstance(ident, int) or isinstance(ident, bool):
            return None
        now = self._clock()
        with self._lock:
            photo = self._photos.get(mac)
            if photo is not None and now - photo.at > STALE_S:
                del self._photos[mac]
                photo = None
            if kind == "image":
                size, count = obj.get("bytes"), obj.get("chunks")
                if (
                    isinstance(size, int) and isinstance(count, int)
                    and 0 < size <= box.MAX_IMAGE_BYTES and 0 < count <= size
                ):
                    self._photos[mac] = _Photo(ident, size, count, at=now)
                else:
                    self._photos.pop(mac, None)
                return None
            if photo is None or photo.id != ident:
                return None
            if kind == "chunk":
                index = obj.get("i")
                if isinstance(index, int) and 0 <= index < photo.count:
                    try:
                        photo.parts[index] = base64.b64decode(obj.get("b64", ""), validate=True)
                    except (ValueError, TypeError, binascii.Error):
                        pass  # a damaged piece: the photograph fails its checks
                photo.at = now
                return None
            if kind != "image_end":
                return None
            del self._photos[mac]
        data = b"".join(photo.parts.get(i, b"") for i in range(photo.count))
        whole = len(photo.parts) == photo.count and len(data) == photo.size
        if whole and f"{zlib.crc32(data) & 0xFFFFFFFF:08x}" == obj.get("crc"):
            return data
        log.info("a photograph from the box node arrived incomplete and was dropped")
        return None


assembler = Assembler()

PHOTO_LINES = frozenset({"image", "chunk", "image_end"})


def take(session: Session, mac: str, device: str, obj: dict[str, Any], now: datetime) -> None:
    """One of the box node's lines. A line that does not hold up is dropped."""
    kind = obj.get("type")
    try:
        if kind == "box":
            body = {k: obj[k] for k in ("ts", "air_c", "rh", "probes") if k in obj}
            if "air_c" in body or body.get("probes") or "rh" in body:
                box.record_reading(session, {**body, "device": device}, now)
        elif kind in PHOTO_LINES:
            data = assembler.feed(mac, obj)
            if data is not None:
                box.store_frame(session, data, now, device)
    except box.BoxError as exc:
        session.rollback()
        log.info("a line from the box node was dropped: %s", exc)
