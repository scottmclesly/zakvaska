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
- **After a feed the view is a new one**, and that is not a fault to wait
  out: the jars went back a little off, a fob hangs somewhere else. Once two
  photographs running show the same view (`still`), `box._settled_after_feed`
  takes it as the normal one from there. Finding a moved jar again by its
  ring or by its band was tried on the feeds of 28 to 31 Dec 2026 and put
  boxes a tenth of the frame off: the boxes stay where they stood.
- **The right jar in each box** (`misplaced`). A jar given a colour (its
  silicone band, `Jar.cap_color`) is looked for at the foot of every box
  (`bands`), and the jar stands where its colour is clearly strongest. When
  that is another jar's box, the jars were put back in each other's places:
  "misplaced", so no reading goes to the wrong jar. A faint colour, or one as
  strong in two places, says nothing, and neither does a grey band.

Pillow only, at a quarter of the photograph's size: one photograph takes a
few tens of milliseconds. The thresholds were set on the box's first week of
real photographs (scores of 10-20 for a matching view, 25 and up once the
camera had been re-aimed); they are first settings, like the reader's.
"""

from __future__ import annotations

import math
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

#: A jar's band is looked for this far above and below the foot of its box, as
#: a share of the frame: a box may be drawn down over the band. Further down is
#: the floor of the box, whose dark noise once passed for a blue band (26 Dec
#: 2026: Rye DIY and Wheat DIY, which had not moved, swapped names).
BASE_REACH = 0.05
#: A band under another jar's box has to be this strong (chroma over
#: brightness) to say its jar is there, and one under its own box this strong
#: to say it is at home; everywhere else it must be under BASE_SHARE of that.
#: A hue counts within BASE_HUE degrees of the jar's. Set on the photographs of
#: 13 to 26 Dec 2026: bands 0.18-0.37, noise to 0.21. Of 1,611 with the right
#: names 1 was flagged (its boxes were off the jars); of 271 since 21 Dec given
#: wrong names, every way round, none was followed to a wrong place.
BASE_STRONG, BASE_HOME, BASE_SHARE, BASE_HUE = 0.2, 0.12, 0.6, 30.0
#: A jar's own colour counts as a colour from this strength (grey does not).
COLOUR_STRONG = 0.3

#: Two photographs show the same view when they differ by no more than this
#: (`still`). On the real box two running of a view nobody touched differ by
#: 0.5 to 1.3, and by 25 and up when a jar went in or out between them.
STILL = 4.0

DARK, MOVED, BUSY_REASON, BAKER, MISPLACED = "dark", "moved", "busy", "baker", "misplaced"
REASONS = {
    DARK: "the light was off",
    MISPLACED: "a jar is in another jar's place",
    MOVED: "the view no longer matches the jar boxes",
    BUSY_REASON: "something else was in the box",
    BAKER: "you said it was not normal",
}


def small(image: Image.Image) -> Image.Image:
    return image.convert("L").resize((W, H), Image.Resampling.BOX).filter(ImageFilter.GaussianBlur(1))


def still(before: Image.Image, now: Image.Image) -> bool:
    """Whether two photographs, both through `small`, show the same view:
    nothing was put in, taken out or moved between them."""
    return ImageStat.Stat(ImageChops.difference(_even(before), _even(now))).mean[0] <= STILL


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


def _camera(ref: Image.Image, cur: Image.Image, rois: list[Roi], last: tuple[float, float], ignore: list[Roi] = ()):
    box = (round(W * 0.15), round(H * 0.12), round(W * 0.85), round(H * 0.75))
    mask = Image.new("L", (box[2] - box[0], box[3] - box[1]), 255)
    draw = ImageDraw.Draw(mask)
    for roi in [*rois, *(_wide(r) for r in ignore)]:  # the starter inside a jar moves on its own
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


def _wide(roi: Roi) -> Roi:
    """A sample tube's place with the whole tube in it: the box is drawn
    over its lit middle, and the tube has walls, a foot and a cap."""
    x, y, w, h = roi
    return (x - w * 0.75, y - h * 0.12, w * 2.5, h * 1.3)


def _busy(
    ref: Image.Image, cur: Image.Image, rois: list[Roi], shift: tuple[float, float], ignore: list[Roi] = (),
) -> float:
    """The share of the cells round the jars that look different. Where a
    sample tube stands is not counted: tubes come and go, and are meant to."""
    dx, dy = round(shift[0] * W), round(shift[1] * H)
    a, b = _even(ref), _even(cur)
    jars = [_ring_box(r) for r in rois] + [_clip(_px(_wide(r))) for r in ignore]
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
    #: box's jar -> the jar whose colour is under it instead
    misplaced: dict[int, int] = field(default_factory=dict)
    #: a jar with a colour -> the jar whose box it stands in, None when unsure
    bands: dict[int, int | None] = field(default_factory=dict)
    #: a swap the boxes followed: box's jar -> the jar that stands there now
    followed: dict[int, int] = field(default_factory=dict)
    #: the view as it settled after a feed, taken as the normal one from here
    settled: bool = False

    def track(self) -> dict:
        out = {"camera": [round(self.camera[0], 4), round(self.camera[1], 4)],
               "score": None if self.score is None else round(self.score, 1),
               "busy": None if self.busy is None else round(self.busy, 3)}
        if self.misplaced:
            out["misplaced"] = {str(k): v for k, v in sorted(self.misplaced.items())}
        if self.followed:
            out["followed"] = {str(k): v for k, v in sorted(self.followed.items())}
        if self.settled:
            out["settled"] = True
        return out


def _chroma(rgb: tuple[float, ...]) -> tuple[float, float]:
    r, g, b = rgb[:3]
    return ((2 * r - g - b) / 2, math.sqrt(3) / 2 * (g - b))


def _hue_apart(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


def colour_hue(colour: str | None) -> float | None:
    """The hue of a jar's colour ("#rrggbb"), or None for none or a grey."""
    if not colour or len(colour) != 7:
        return None
    try:
        rgb = tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))
    except ValueError:
        return None
    a, b = _chroma(rgb)
    if math.hypot(a, b) / max(1.0, sum(rgb) / 3) < COLOUR_STRONG:
        return None
    return math.degrees(math.atan2(b, a)) % 360


def base_colours(image: Image.Image, roi: Roi, hues: dict[int, float]) -> dict[int, float]:
    """How strongly each hue shows round the foot of a jar's box, against the
    cast of the bottom of the picture: the camera sees everything a little
    warm."""
    rgb = image.convert("RGB")
    w_px, h_px = rgb.size
    cast = _chroma(ImageStat.Stat(rgb.crop((0, int(0.55 * h_px), w_px, int(0.9 * h_px)))).mean)
    x, y, w, h = roi
    left, right = int((x + w * 0.15) * w_px), int((x + w * 0.85) * w_px)
    found = dict.fromkeys(hues, 0.0)
    step = 0.005
    reach = round(BASE_REACH / step)
    for k in range(-reach, reach):
        top = int((y + h + k * step) * h_px)
        if top + 3 > h_px or right <= left:
            break
        mean = ImageStat.Stat(rgb.crop((left, top, right, top + 3))).mean
        a, b = _chroma(mean)
        a, b = a - cast[0], b - cast[1]
        strength = math.hypot(a, b) / max(1.0, sum(mean) / 3)
        hue = math.degrees(math.atan2(b, a)) % 360
        for jar_id, own in hues.items():
            if _hue_apart(hue, own) <= BASE_HUE:
                found[jar_id] = max(found[jar_id], strength)
    return found


def bands(image: Image.Image, boxes: dict[int, Roi], colours: dict[int, str | None]) -> dict[int, int | None]:
    """Whose box each jar with a colour stands in: where its colour is
    clearly the strongest, or None when no box has it clearly."""
    hues = {j: h for j, c in colours.items() if (h := colour_hue(c)) is not None}
    if not hues or len(boxes) < 2:
        return {}
    shows = {box: base_colours(image, roi, hues) for box, roi in boxes.items()}
    found: dict[int, int | None] = {}
    for jar_id in hues:
        ranked = sorted(boxes, key=lambda box: shows[box][jar_id], reverse=True)
        best, second = shows[ranked[0]][jar_id], shows[ranked[1]][jar_id]
        enough = BASE_HOME if ranked[0] == jar_id else BASE_STRONG
        found[jar_id] = ranked[0] if best >= enough and second < BASE_SHARE * best else None
    return found


def misplaced(standing: dict[int, int | None]) -> dict[int, int]:
    """Which boxes hold another jar: box's jar -> the jar standing there."""
    return {box: jar_id for jar_id, box in standing.items() if box is not None and box != jar_id}


def swap_of(
    misplaced: dict[int, int], colours: dict[int, str | None], standing: dict[int, int | None] | None = None,
) -> dict[int, int] | None:
    """The whole swap a colour check found, as box's jar -> the jar standing
    there, when every jar involved is accounted for once; else None. One jar
    with no colour of its own may be the one left over: a coloured jar in its
    place means it stands in the coloured jar's, as long as every other jar
    with a colour was seen (`standing`, from `bands`)."""
    if not misplaced:
        return None
    swap = dict(misplaced)
    if len(set(swap.values())) != len(swap):
        return None  # two boxes cannot hold the same jar
    places, moved = set(swap), set(swap.values())
    left_place, left_jar = moved - places, places - moved
    if left_place or left_jar:
        if len(left_place) != 1 or len(left_jar) != 1:
            return None
        (place,), (jar,) = left_place, left_jar
        if colour_hue(colours.get(jar)) is not None:
            return None  # a coloured jar would have shown under the box it is in
        if standing and None in standing.values():
            return None  # it may be the jar not seen that stands there
        swap[place] = jar
    return swap


def look(
    image: Image.Image,
    drawn: dict[int, Roi],
    reference: Image.Image | None,
    last_camera: tuple[float, float] = (0.0, 0.0),
    colours: dict[int, str | None] | None = None,
    ignore: list[Roi] = (),
) -> Look:
    """Find the jars in `image`, whose boxes `drawn` were drawn on `reference`
    (both already through `small`, `image` not). With no reference the boxes
    are taken as they are. `colours` are the jars' own, to check each box
    holds its jar."""
    if not rise_vision.frame_is_lit(image):
        return Look(boxes=dict(drawn), unusual=DARK)
    found = Look(boxes=dict(drawn))
    if reference is not None and drawn:
        cur = small(image)
        rois = list(drawn.values())
        cam = _camera(reference, cur, rois, last_camera, ignore)
        if cam is None:
            found.unusual = MOVED
        else:
            shift, score = (cam[0], cam[1]), cam[2]
            boxes = {}
            for jar_id, roi in drawn.items():
                moved = _moved(roi, _jar(reference, cur, roi, shift))
                if moved is not None:
                    boxes[jar_id] = moved
            found = Look(boxes=boxes, camera=shift, score=score)
            if score > CAMERA_OK:
                found.unusual = MOVED
            else:
                found.busy = _busy(reference, cur, rois, shift, ignore)
                if found.busy > BUSY:
                    found.unusual = BUSY_REASON
    found.bands = bands(image, found.boxes, colours or {})
    found.misplaced = misplaced(found.bands)
    if found.misplaced:
        found.unusual = MISPLACED
    return found
