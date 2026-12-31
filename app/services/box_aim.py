"""Aiming the box's camera: what the newest photograph shows, said at once.

Placing jars and tubes and turning the lens are done by looking, and a
photograph every five minutes is no way to look. While the camera is being
aimed (`box_live.aim`) the node sends one every few seconds; this says of
the newest how sharp it is and what each tube's place shows, for the page
(`/box/aim`) to draw. Nothing here is kept: not the photographs, not what
was read off them.

**Sharpness** is how much edge there is in the middle of the picture: the
spread of a Laplacian of the grey image. It has no unit and no right value;
it only goes up as the lens comes into focus, so the page shows it beside
the best seen since Start. Moving a jar changes it too.
"""

from __future__ import annotations

import io
import threading
from datetime import datetime
from typing import Any

from PIL import Image, ImageFilter, ImageStat
from sqlalchemy.orm import Session

from app.services import box_live, tube_vision, tubes

#: The part of the picture the sharpness is taken over, as fractions: the
#: shelf the jars stand on, not the lit ceiling or the rack below.
MIDDLE = (0.05, 0.15, 0.95, 0.72)
#: Aiming with no photograph for this long is worth a word.
QUIET_S = 40

_lock = threading.Lock()
_seen: dict[str, Any] = {"seq": -1, "sharp": None, "tubes": [], "best": 0.0}


def forget_best() -> None:
    with _lock:
        _seen["best"] = 0.0


def reset() -> None:
    """Forget everything. For tests."""
    with _lock:
        _seen.update(seq=-1, sharp=None, tubes=[], best=0.0)


def sharpness(image: Image.Image) -> float:
    width, height = image.size
    box = (
        round(MIDDLE[0] * width), round(MIDDLE[1] * height),
        round(MIDDLE[2] * width), round(MIDDLE[3] * height),
    )
    edges = image.convert("L").crop(box).filter(
        ImageFilter.Kernel((3, 3), (0, 1, 0, 1, -4, 1, 0, 1, 0), scale=1, offset=128)
    )
    # The filter's own border row is not a reading.
    edges = edges.crop((1, 1, edges.size[0] - 1, edges.size[1] - 1))
    return round(ImageStat.Stat(edges).var[0], 1)


def _tube_words(image: Image.Image, tube) -> str:
    roi = (tube.x, tube.y, tube.w, tube.h)
    fresh = tube_vision.find(image, roi)
    if fresh is None:
        return "no light behind it"
    if fresh.state == tube_vision.EMPTY:
        return "empty, both bands seen"
    marks = (
        tube_vision.Marks(tube.zero, tube.full, tube.thick or 0.03)
        if tube.zero is not None and tube.full is not None else None
    )
    # With no bands learnt, a tube with dough in it is still read (a guess
    # over the dough), and bare light is a tube gone.
    known = tube_vision.find(image, roi, marks) if marks else fresh
    if known is not None and known.state == tube_vision.SAMPLE:
        return f"a sample, {known.level * 100:.0f}% of the way between the bands"
    if known is not None and known.state == tube_vision.ABSENT:
        return "not in its place"
    return "bands not seen"


def state(session: Session, now: datetime) -> dict[str, Any]:
    """What the aiming page shows: whether it is aiming, how old the newest
    photograph is, how sharp, and what each tube's place shows."""
    data, at, seq = box_live.view.get()
    with _lock:
        if data is not None and seq != _seen["seq"]:
            try:
                image = Image.open(io.BytesIO(data))
                image.load()
                _seen["sharp"] = sharpness(image)
                _seen["tubes"] = [
                    {"id": tube.id, "name": tube.name, "words": _tube_words(image, tube)}
                    for tube in tubes.tubes(session)
                ]
                _seen["best"] = max(_seen["best"], _seen["sharp"])
            except Exception:  # noqa: BLE001 - a photograph Pillow cannot open says nothing
                _seen["sharp"], _seen["tubes"] = None, []
            _seen["seq"] = seq
        age = int((now - at).total_seconds()) if at is not None else None
        on = box_live.aim.on(now)
        # Aiming, and nothing has come for a while: say so, and why if known.
        quiet = on and box_live.aim.waited(now) >= QUIET_S and (age is None or age >= QUIET_S)
        return {
            "trouble": (
                None if not quiet
                else "The node says its camera is not answering. Unplug the box's power, plug it back in, and press Start again."
                if box_live.aim.camera is False
                else "No photograph has come for a while. If none comes in the next minute, unplug the box's power, "
                     "plug it back in, and press Start again."
            ),
            "on": on,
            "left_s": box_live.aim.left(now),
            "seq": seq if data is not None else 0,
            "age_s": age,
            "sharp": _seen["sharp"] if data is not None else None,
            "best": _seen["best"],
            "tubes": _seen["tubes"] if data is not None else [],
        }
