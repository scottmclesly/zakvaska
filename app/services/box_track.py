"""Where the jars are in this photograph, and whether the box looks normal.

The jars' boxes are drawn once, on one photograph (`JarRoi.frame_id`). After
that the camera gets nudged (it hangs on tape) and the jars come out at every
feed and go back a little off. This follows both, and says when it cannot:

- **The camera's shift.** The middle of the photograph, jars' insides left
  out, is matched against the photograph the boxes were drawn on, within
  `CAMERA_X`/`CAMERA_Y` of where it was last. Every box moves with it.
- **A jar's nudge.** Then each jar on its own, within `NUDGE_X`/`NUDGE_Y` of
  the camera's shift, matched by the ring round its box (walls, lid, base):
  the inside is left out, because the starter in it is what changes.
- **Normal or not** (`Look.unusual`). The light off is "dark". A view the
  shift cannot make match is "moved": the camera was re-aimed or the jars
  were set out differently, and the boxes need drawing again. A view that
  matches but has a lot of new things round the jars is "busy": a proofing
  basket, a hand, another jar. Photographs that are not normal are read for
  nothing and kept out of the training set; the baker can say otherwise.

Pillow only, at a quarter of the photograph's size: one photograph takes a
few tens of milliseconds. The thresholds were set on the box's first week of
real photographs (scores of 10-20 for a matching view, 25 and up once the
camera had been re-aimed); they are first settings, like the reader's.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageStat

from app.services import rise_vision

Roi = tuple[float, float, float, float]

#: Everything is matched at this size.
W, H = 160, 120
#: How far the camera may have moved since the last photograph, as shares.
CAMERA_X, CAMERA_Y = 0.15, 0.10
#: How far a jar may sit from where the camera's shift puts it.
NUDGE_X, NUDGE_Y = 0.05, 0.04
#: The ring round a jar's box that is matched, as a share of the box.
RING = 0.25
#: A view matches the boxes' photograph when it scores this or less.
CAMERA_OK = 26.0
#: A jar's own position wins over the camera's only when better by this.
NUDGE_GAIN = 2.0
#: A cell round the jars has changed when it differs by more than this.
CELL, CELL_CHANGED = 10, 45.0
#: The box is busy when this share of the cells round the jars has changed.
BUSY = 0.12

DARK, MOVED, BUSY_REASON, BAKER = "dark", "moved", "busy", "baker"
REASONS = {
    DARK: "the light was off",
    MOVED: "the view no longer matches the jar boxes",
    BUSY_REASON: "something else was in the box",
    BAKER: "you said it was not normal",
}


def small(image: Image.Image) -> Image.Image:
    return image.convert("L").resize((W, H), Image.Resampling.BOX).filter(ImageFilter.GaussianBlur(1))


def _even(image: Image.Image) -> Image.Image:
    """The same picture whatever the exposure: the camera adjusts its own."""
    return ImageOps.autocontrast(image, cutoff=2)


def _clip(b: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    return (max(b[0], 0), max(b[1], 0), min(b[2], W), min(b[3], H))


def _px(roi: Roi) -> tuple[int, int, int, int]:
    x, y, w, h = roi
    return (round(x * W), round(y * H), round((x + w) * W), round((y + h) * H))


def _ring_box(roi: Roi) -> tuple[int, int, int, int]:
    x, y, w, h = roi
    return _clip((
        round((x - w * RING) * W), round((y - h * RING) * H),
        round((x + w * (1 + RING)) * W), round((y + h * (1 + RING)) * H),
    ))


def _search(template, mask, current, box, around, reach) -> tuple[float, int, int] | None:
    best = None
    for dy in range(around[1] - reach[1], around[1] + reach[1] + 1):
        for dx in range(around[0] - reach[0], around[0] + reach[0] + 1):
            c = (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy)
            if c[0] < 0 or c[1] < 0 or c[2] > W or c[3] > H:
                continue
            score = ImageStat.Stat(ImageChops.difference(template, _even(current.crop(c))), mask).mean[0]
            if best is None or score < best[0]:
                best = (score, dx, dy)
    return best


def _camera(ref: Image.Image, cur: Image.Image, rois: list[Roi], last: tuple[float, float]):
    box = (round(W * 0.15), round(H * 0.12), round(W * 0.85), round(H * 0.75))
    mask = Image.new("L", (box[2] - box[0], box[3] - box[1]), 255)
    draw = ImageDraw.Draw(mask)
    for roi in rois:  # the starter inside a jar moves on its own
        p = _px(roi)
        draw.rectangle([p[0] - box[0], p[1] - box[1], p[2] - box[0], p[3] - box[1]], fill=0)
    found = _search(
        _even(ref.crop(box)), mask, cur, box,
        (round(last[0] * W), round(last[1] * H)), (round(CAMERA_X * W), round(CAMERA_Y * H)),
    )
    return None if found is None else (found[1] / W, found[2] / H, found[0])


def _jar(ref: Image.Image, cur: Image.Image, roi: Roi, around: tuple[float, float]):
    box = _ring_box(roi)
    mask = Image.new("L", (box[2] - box[0], box[3] - box[1]), 255)
    p = _px(roi)
    ImageDraw.Draw(mask).rectangle(
        [p[0] - box[0] + 2, p[1] - box[1] + 1, p[2] - box[0] - 2, p[3] - box[1] - 1], fill=0
    )
    template = _even(ref.crop(box))
    centre = (round(around[0] * W), round(around[1] * H))
    here = _search(template, mask, cur, box, centre, (0, 0))
    best = _search(template, mask, cur, box, centre, (round(NUDGE_X * W), round(NUDGE_Y * H)))
    if best is None:
        return around
    if here is not None and best[0] > here[0] - NUDGE_GAIN:
        return around
    return (best[1] / W, best[2] / H)


def _busy(ref: Image.Image, cur: Image.Image, rois: list[Roi], shift: tuple[float, float]) -> float:
    """The share of the cells round the jars that look different."""
    dx, dy = round(shift[0] * W), round(shift[1] * H)
    a, b = _even(ref), _even(cur)
    jars = [_ring_box(r) for r in rois]
    changed = total = 0
    for y in range(0, H - CELL + 1, CELL):
        for x in range(0, W - CELL + 1, CELL):
            if any(x + CELL > j[0] and x < j[2] and y + CELL > j[1] and y < j[3] for j in jars):
                continue
            if not (0 <= x + dx and x + dx + CELL <= W and 0 <= y + dy and y + dy + CELL <= H):
                continue
            total += 1
            cell = ImageChops.difference(
                a.crop((x, y, x + CELL, y + CELL)), b.crop((x + dx, y + dy, x + dx + CELL, y + dy + CELL))
            )
            if ImageStat.Stat(cell).mean[0] > CELL_CHANGED:
                changed += 1
    return changed / total if total else 1.0


def _moved(roi: Roi, shift: tuple[float, float]) -> Roi | None:
    x, y, w, h = roi[0] + shift[0], roi[1] + shift[1], roi[2], roi[3]
    if x < 0 or y < 0 or x + w > 1.0001 or y + h > 1.0001:
        return None
    return (round(x, 4), round(y, 4), w, h)


@dataclass
class Look:
    """What one photograph showed."""

    boxes: dict[int, Roi] = field(default_factory=dict)
    unusual: str | None = None
    camera: tuple[float, float] = (0.0, 0.0)
    score: float | None = None
    busy: float | None = None

    def track(self) -> dict:
        return {"camera": [round(self.camera[0], 4), round(self.camera[1], 4)],
                "score": None if self.score is None else round(self.score, 1),
                "busy": None if self.busy is None else round(self.busy, 3)}


def look(
    image: Image.Image,
    drawn: dict[int, Roi],
    reference: Image.Image | None,
    last_camera: tuple[float, float] = (0.0, 0.0),
) -> Look:
    """Find the jars in `image`, whose boxes `drawn` were drawn on `reference`
    (both already through `small`, `image` not). With no reference the boxes
    are taken as they are."""
    if not rise_vision.frame_is_lit(image):
        return Look(boxes=dict(drawn), unusual=DARK)
    if reference is None or not drawn:
        return Look(boxes=dict(drawn))
    cur = small(image)
    rois = list(drawn.values())
    cam = _camera(reference, cur, rois, last_camera)
    if cam is None:
        return Look(boxes=dict(drawn), unusual=MOVED)
    shift, score = (cam[0], cam[1]), cam[2]
    boxes = {}
    for jar_id, roi in drawn.items():
        moved = _moved(roi, _jar(reference, cur, roi, shift))
        if moved is not None:
            boxes[jar_id] = moved
    found = Look(boxes=boxes, camera=shift, score=score)
    if score > CAMERA_OK:
        found.unusual = MOVED
        return found
    found.busy = _busy(reference, cur, rois, shift)
    if found.busy > BUSY:
        found.unusual = BUSY_REASON
    return found
