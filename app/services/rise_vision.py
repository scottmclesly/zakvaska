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
  dark patches at the sides. Only the middle of the jar is looked at, and a
  row counts as starter when most of it is dark, not some of it.
- **Condensation.** Droplets and haze above the level dim the glass and
  speckle it. The strip is smoothed first, and "dark" is decided by where
  the picture's own two populations split (Otsu), not by a fixed number.
- **The black feeding band.** A rubber band on the outside marks the level
  at the last feed. Above the starter it is a separate dark stripe and is
  reported, not mistaken for starter. Sitting right on top of the starter it
  merges with the column; it is told apart by being blacker and flatter
  than starter, and the level is taken as its lower edge.
- **Bubbles.** A hole against the glass is a bright speck inside the column.
  A few bright rows do not end the column.
- **The light being off.** A frame with no bright glass in it says nothing,
  and nothing is what is returned.

All of this was built against drawn jars (`tests/synth_jars.py`), because
the camera was not mounted yet. The numbers below are first guesses to be
tuned on real frames.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageFilter

#: The strip is shrunk to this before anything is measured. Tall enough that
#: one row is under half a percent of the jar.
STRIP_W, STRIP_H = 48, 240
#: How much of the jar's width is ignored at each side: walls and smears.
SIDE_INSET = 0.18
#: A row is starter when at least this share of it is dark.
ROW_DARK = 0.6
#: This many bright rows in a row end the column; fewer are bubbles.
GAP_ROWS = 4
#: The brightest row must reach this, or the light is off.
MIN_LIGHT = 90
#: The dark and the bright must differ by this share of full scale.
MIN_SEPARATION = 0.15
#: A band is between this thin and this thick, as shares of the jar's height.
BAND_MIN, BAND_MAX = 0.008, 0.08
#: A band is at least this much blacker than the starter under it (0..255).
BAND_DARKER = 14


@dataclass(frozen=True)
class Level:
    """Where the starter's top is, as a share of the jar's box: 0 the floor,
    1 the rim."""

    level: float
    confidence: float
    band: float | None = None


def _otsu(pixels: list[int]) -> tuple[int, float, float]:
    """Where two populations of grey split best: (threshold, mean of the
    dark side, mean of the bright side)."""
    histogram = [0] * 256
    for value in pixels:
        histogram[value] += 1
    total = len(pixels)
    sum_all = sum(i * n for i, n in enumerate(histogram))
    best, best_between = 127, -1.0
    weight_dark = sum_dark = 0
    for t in range(256):
        weight_dark += histogram[t]
        if weight_dark == 0:
            continue
        weight_bright = total - weight_dark
        if weight_bright == 0:
            break
        sum_dark += t * histogram[t]
        mean_dark = sum_dark / weight_dark
        mean_bright = (sum_all - sum_dark) / weight_bright
        between = weight_dark * weight_bright * (mean_dark - mean_bright) ** 2
        if between > best_between:
            best, best_between = t, between
    dark = [v for v in pixels if v <= best]
    bright = [v for v in pixels if v > best]
    mean = lambda values: sum(values) / len(values) if values else 0.0  # noqa: E731
    return best, mean(dark), mean(bright)


def frame_is_lit(image: Image.Image) -> bool:
    """Whether the light pad is on: somewhere in the frame is bright."""
    small = image.convert("L").resize((32, 24), Image.Resampling.BOX)
    return max(small.tobytes()) >= 150


def _strip(image: Image.Image, roi: tuple[float, float, float, float]) -> list[list[int]]:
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
    cannot say: the light is off, the box is off the picture, or there is no
    dark-and-bright to tell apart."""
    rows = _strip(image, roi)
    if not rows:
        return None
    row_mean = [sum(row) / STRIP_W for row in rows]
    if max(row_mean) < MIN_LIGHT:
        # No bright glass in this jar. Either it is full to the rim, or the
        # light is off; the rest of the frame says which.
        return Level(1.0, 0.3) if frame_is_lit(image) else None
    threshold, mean_dark, mean_bright = _otsu([v for row in rows for v in row])
    separation = (mean_bright - mean_dark) / 255
    if separation < MIN_SEPARATION:
        # One population: an empty lit jar, or one so full it is all starter.
        full = row_mean[STRIP_H // 2] < MIN_LIGHT
        return Level(1.0 if full else 0.0, 0.3)

    dark = [sum(1 for v in row if v <= threshold) / STRIP_W for row in rows]
    is_starter = [share >= ROW_DARK for share in dark]

    # Up from the floor: the column is the dark run that starts at the bottom.
    top = None
    gap = 0
    for r in range(STRIP_H - 1, -1, -1):
        if is_starter[r]:
            top, gap = r, 0
        else:
            gap += 1
            if gap > GAP_ROWS:
                break
            if top is None and r < STRIP_H - 1 - 3 * GAP_ROWS:
                break  # nothing dark on the floor: the jar is empty
    if top is None:
        return Level(0.0, min(1.0, separation * 1.3), _band_above(is_starter, STRIP_H))

    band = None
    edge = None
    # A band sitting on the starter: the top of the column is blacker and
    # flatter than the body under it.
    body = row_mean[min(top + round(STRIP_H * BAND_MAX) + 2, STRIP_H - 1):]
    body_mean = sum(body) / len(body) if body else mean_dark
    # The very top row or two are the blurred edge, neither one thing nor
    # the other: the band, if there is one, starts just under them.
    start = next(
        (r for r in range(top, min(top + 3, STRIP_H)) if row_mean[r] < body_mean - BAND_DARKER),
        None,
    )
    cap = 0
    while start is not None and start + cap < STRIP_H and row_mean[start + cap] < body_mean - BAND_DARKER:
        cap += 1
    if start is not None and STRIP_H * BAND_MIN <= cap <= STRIP_H * BAND_MAX and start + cap < STRIP_H - 2:
        band = round(1 - (start + cap / 2) / STRIP_H, 4)
        top = start + cap
        # The band is put where the starter's top is, so a band capping the
        # column hides the edge somewhere inside itself: its middle is the
        # best reading, and the one with no step in it when the starter
        # climbs out over the band.
        edge = start + cap / 2
    else:
        band = _band_above(is_starter, top)

    # How clean the edge is: all dark just under it, all bright just over.
    under = dark[top:top + 6]
    over = dark[max(top - 6 - (cap if band is not None and cap else 0), 0):max(top - (cap or 0), 1)]
    sharp = (sum(under) / len(under)) - (sum(over) / len(over) if over else 0.0)
    confidence = max(0.0, min(1.0, separation * 1.3)) * max(0.0, min(1.0, sharp))
    return Level(round(1 - (top if edge is None else edge) / STRIP_H, 4), round(confidence, 3), band)


def _band_above(is_starter: list[bool], top: int) -> float | None:
    """A thin dark stripe above the column, apart from it: the feeding band."""
    r = top - GAP_ROWS - 1
    while r >= 0:
        if is_starter[r]:
            end = r
            while r >= 0 and is_starter[r]:
                r -= 1
            thickness = end - r
            if STRIP_H * BAND_MIN <= thickness <= STRIP_H * BAND_MAX:
                return round(1 - (end - thickness / 2 + 0.5) / STRIP_H, 4)
        r -= 1
    return None


def rise_percent(level: float, baseline: float) -> float | None:
    """How far the starter has risen over where it stood after the feed, as a
    percentage of that height. None without a baseline worth dividing by."""
    if baseline < 0.02:
        return None
    return round((level - baseline) / baseline * 100, 1)
