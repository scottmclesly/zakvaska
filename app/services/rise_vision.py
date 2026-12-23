"""How high the starter stands in a jar, read off a photograph.

The jars sit in front of a light pad, so the camera sees them in silhouette:
bright glass where the jar is empty, and a dark column where the starter is.
The top of that column is the level. This finds it.

Done with Pillow, which the app already has for photos, and a few hundred
numbers of arithmetic. The job named OpenCV; nothing here needs it, and it
would add about a hundred megabytes and numpy to every install (the frozen
desktop app, the Docker image on a Pi) for one edge in one strip of pixels.
`read_level` is the whole interface, so swapping it for something heavier
later touches nothing else.

What makes a real jar harder than a silhouette, and what is done about each:

- **Smeared walls.** Starter clings to the glass above the level and reads as
  dark patches at the sides. Only the middle of the jar is looked at.
- **Residue.** Starter left on the glass above the level is dark blobs with
  light between them. "Starter" is what the floor looks like, dark *and*
  even; a row with much bright glass in it is not starter, so the column
  stops under the bright gap and never climbs the residue.
- **Condensation and a dim pad.** The greys are the jar's own: the floor's
  for starter, the brightest tenth for glass. No fixed number, no Otsu split
  (a black label in the box made Otsu split label from everything else).
- **Bands and labels.** A rubber band, or the wide label round the jar, is
  blacker than starter. Starter again just above it means the starter has
  risen past it. Otherwise it hides the top: a thin band's middle is taken
  as the level (it was put there at the feed), a wide label's lower edge.
- **Bubbles.** A few rows that are not starter do not end the column.
- **The light being off.** A frame with no bright glass in it says nothing,
  and nothing is what is returned.

First built against drawn jars (`tests/synth_jars.py`), then set on the
box's first week of real photographs against the baker's marks
(`services/rise_dataset.py`), 2026-12-21: within a tenth of the jar of the
marks the baker placed himself on 72-94% per jar, from 11-68% before.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageFilter

#: The strip is shrunk to this before anything is measured. Tall enough that
#: one row is under half a percent of the jar.
STRIP_W, STRIP_H = 48, 240
#: A starter row lets through little more light than the jar's floor does:
#: at most this share of its pixels more, so a clear gap under residue or a
#: ribbon ends the column even where the backlight is dim (Rye DIY, 22 Dec).
BRIGHT_LIFT = 0.25
#: How much of the jar's width is ignored at each side: walls and smears.
SIDE_INSET = 0.18
#: The starter at the floor is the bottom this share of the box.
FLOOR = 0.05
#: A row is starter when its middle grey is within this share of the way
#: from the floor's grey to the glass's...
STARTER_DARK = 0.35
#: ...and under this share of it is as bright as the glass. Residue clinging
#: above the starter is dark blobs with light between them, and fails this.
GLASS = 0.7
STARTER_BRIGHT = 0.5
#: This many rows that are not starter end the column; fewer are bubbles.
GAP_ROWS = 3
#: A row this much blacker than the floor's starter is a band or a label on
#: the outside of the glass. Sitting on the column, its lower edge is the top.
BAND_DARKER = 15
#: The glass must be this much brighter than the floor, or the jar says
#: nothing about its level.
MIN_SEPARATION = 25
#: A band is between this thin and this thick, as shares of the jar's height.
BAND_MIN, BAND_MAX = 0.008, 0.08


@dataclass(frozen=True)
class Level:
    """Where the starter's top is, as a share of the jar's box: 0 the floor,
    1 the rim."""

    level: float
    confidence: float
    band: float | None = None


def frame_is_lit(image: Image.Image) -> bool:
    """Whether the light pad is on: somewhere in the frame is bright."""
    small = image.convert("L").resize((32, 24), Image.Resampling.BOX)
    return max(small.tobytes()) >= 150


def _strip(image: Image.Image, roi: tuple[float, float, float, float]) -> list[bytes]:
    """The middle of the jar, grey, small and smoothed: rows top to bottom."""
    x, y, w, h = roi
    width, height = image.size
    left = (x + w * SIDE_INSET) * width
    right = (x + w * (1 - SIDE_INSET)) * width
    box = (round(left), round(y * height), round(right), round((y + h) * height))
    if box[2] - box[0] < 2 or box[3] - box[1] < 8:
        return []
    strip = (
        image.crop(box)
        .convert("L")
        .resize((STRIP_W, STRIP_H), Image.Resampling.BOX)
        .filter(ImageFilter.MedianFilter(5))
    )
    flat = strip.tobytes()  # one byte a pixel in mode L
    return [flat[r * STRIP_W:(r + 1) * STRIP_W] for r in range(STRIP_H)]


def read_level(image: Image.Image, roi: tuple[float, float, float, float]) -> Level | None:
    """The starter's level in the jar inside `roi` (x, y, w, h as fractions of
    the frame, the box being the inside of the jar). None when the frame
    cannot say: the light is off or the box is off the picture.

    Up from the floor: the starter is what the floor looks like, dark and
    even. The column ends at the first run of rows that are not (glass, or
    residue with light through it), or at a band blacker than the starter."""
    rows = _strip(image, roi)
    if not rows or not frame_is_lit(image):
        return None
    n = len(rows)
    middle = [sorted(row)[len(row) // 2] for row in rows]
    floor = sorted(v for row in rows[int(n * (1 - FLOOR)):] for v in row)
    starter_grey = floor[len(floor) // 2]
    # The glass is the brightest tenth of the strip; in a jar nearly full,
    # where a tenth is more than there is, the brightest row.
    every = sorted(v for row in rows for v in row)
    glass = every[int(len(every) * 0.9)]
    if glass - starter_grey < MIN_SEPARATION:
        glass = max(middle)
    separation = glass - starter_grey
    if separation < MIN_SEPARATION:
        # One look all the way up: an empty lit jar, or starter to the rim.
        return Level(0.0 if starter_grey > 150 else 1.0, 0.1)
    dark_cut = starter_grey + STARTER_DARK * separation
    bright_cut = starter_grey + GLASS * separation
    bright = [sum(1 for v in row if v > bright_cut) / len(row) for row in rows]
    band = [m < starter_grey - BAND_DARKER for m in middle]
    floor_bright = bright[int(n * (1 - FLOOR)):]
    limit = min(STARTER_BRIGHT, sum(floor_bright) / max(1, len(floor_bright)) + BRIGHT_LIFT)
    starter = [middle[r] <= dark_cut and bright[r] < limit for r in range(n)]

    top = None
    gap = 0
    capped = 0  # rows of the band that caps the column, if one does
    r = n - 1
    while r >= 0:
        if band[r] and top is not None and r < n - 5:
            # A band or label across the starter. Starter again just above it
            # means the starter has risen past it; glass means it hides the top.
            end = r
            while end >= 0 and band[end]:
                end -= 1
            above = starter[max(end - 3, 0):end + 1]
            if above and sum(above) >= 0.75 * len(above):
                top, gap, r = end, 0, end
                continue
            capped = r - end
            if capped <= n * BAND_MAX:
                # A thin band put at the level after a feed: the edge is
                # somewhere behind it, and its middle is the reading with no
                # step in it as the starter climbs out over the band.
                top = round(end + capped / 2)
            break
        if starter[r] or (band[r] and top is None):
            top, gap = r, 0
        else:
            gap += 1
            if gap > GAP_ROWS:
                break
            if top is None and r < n - 1 - 3 * GAP_ROWS:
                break  # nothing dark on the floor: the jar is empty
        r -= 1
    if top is None:
        return Level(0.0, round(min(1.0, separation / 120), 3), _band_above(band, n))
    band_at = round(1 - top / n, 4) if 0 < capped <= n * BAND_MAX else (None if capped else _band_above(band, top))
    # How clean the edge is: starter just under it, none just over.
    under = starter[top:top + 6]
    over = starter[max(top - 6, 0):top]
    sharp = sum(under) / len(under) - (sum(over) / len(over) if over else 0.0)
    if capped:
        sharp = max(sharp, 0.8)
    confidence = max(0.0, min(1.0, separation / 120)) * max(0.0, min(1.0, sharp))
    return Level(round(1 - top / n, 4), round(confidence, 3), band_at)


def _band_above(band: list[bool], top: int) -> float | None:
    """A thin black stripe above the column, apart from it: the feeding band."""
    n = len(band)
    r = top - 1
    while r >= 0:
        if band[r]:
            end = r
            while r >= 0 and band[r]:
                r -= 1
            thickness = end - r
            if n * BAND_MIN <= thickness <= n * BAND_MAX:
                return round(1 - (end - thickness / 2 + 0.5) / n, 4)
        r -= 1
    return None


def rise_percent(level: float, baseline: float) -> float | None:
    """How far the starter has risen over where it stood after the feed, as a
    percentage of that height. None without a baseline worth dividing by."""
    if baseline < 0.02:
        return None
    return round((level - baseline) / baseline * 100, 1)
