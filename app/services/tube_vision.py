"""How far the dough in a sample tube has risen, read off a photograph.

A sample tube is a narrow clear tube with a pinch of the dough (or the
levain) in it, stood in the proofing box against the light. The baker puts
two black bands round it:

- the **top edge of the lower band** is where the tube is filled to: 0%;
- the **bottom edge of the upper band** is twice that volume: 100%.

The bands are the scale. That is the opposite of a jar (`rise_vision`), where
a band hides the level: here the dough's top is measured in the gap between
the two, so a reading needs no floor, no baseline frame and no idea of how
big the tube is in the picture. A level is in *band units*: 0 at the fill
line, 1 at double, less than 0 for a tube filled short, more than 1 once the
dough has passed the upper band.

What the camera can and cannot tell:

- **Empty, with both bands in sight**: two thin dark stripes with light
  between and below. This is the only time both edges can be measured, so it
  is when the tube's marks are learnt (`Marks`), and they are kept.
- **A sample in it**: dark from the floor up. The lower band is part of that
  dark, so its edge comes from the marks learnt when the tube was empty,
  moved by however far the upper band now stands from where it stood then
  (a tube put back a little higher or lower reads the same).
- **Gone**: no band where one was and nothing dark on the floor.
- **Behind a band** the dough's top cannot be seen: it reads as the band's
  far edge. So the two edges that matter are the ones facing the gap.

Pillow only, like the jar reader, and for the same reason. Drawn tubes first
(`tests/synth_tubes.py`); no real banded tube has been read yet, so every
number here is a first setting.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image, ImageFilter

from app.services.rise_vision import frame_is_lit

Roi = tuple[float, float, float, float]

STRIP_W, STRIP_H = 12, 240
#: The middle of the tube's box is read; its walls and what stands beside it
#: are not.
SIDE_INSET = 0.2
#: A row is dark when its middle grey is under this share of the light's.
DARK = 0.6
#: The light behind the tube must be at least this bright to say anything.
MIN_LIGHT = 140
#: Rows of light inside a dark run that do not end it: a bubble, a glint.
BRIDGE = 2
#: A band is between this thin and this thick, as shares of the box's height.
BAND_MIN, BAND_MAX = 0.012, 0.09
#: The two bands stand at least this far apart.
BANDS_APART = 0.12
#: The upper band is looked for this far from where it stood when learnt.
BAND_REACH = 0.1
#: Dark on the floor is a sample once it comes this far up towards the fill
#: line; less is the tube's own foot showing in the box.
SAMPLE_FROM = 0.5

EMPTY, SAMPLE, ABSENT, UNMARKED = "empty", "sample", "absent", "unmarked"


@dataclass(frozen=True)
class Marks:
    """Where the two edges are, as shares of the tube's box from its top:
    `zero` the lower band's top edge, `full` the upper band's bottom edge."""

    zero: float
    full: float
    #: How thick the upper band is, on the same scale: how far the dough can
    #: climb behind it unseen.
    thick: float = 0.03


@dataclass(frozen=True)
class Seen:
    state: str
    #: In band units, for a sample; None otherwise.
    level: float | None = None
    confidence: float = 0.0
    #: Both bands were measured in this photograph.
    marks: Marks | None = None


def _rows(image: Image.Image, roi: Roi) -> list[int]:
    """The middle of the tube, top to bottom: one grey a row."""
    x, y, w, h = roi
    width, height = image.size
    box = (
        round((x + w * SIDE_INSET) * width), round(y * height),
        round((x + w * (1 - SIDE_INSET)) * width), round((y + h) * height),
    )
    if box[2] - box[0] < 2 or box[3] - box[1] < 20 or box[0] < 0 or box[1] < 0 or box[2] > width or box[3] > height:
        return []
    strip = (
        image.crop(box).convert("L")
        .resize((STRIP_W, STRIP_H), Image.Resampling.BOX)
        .filter(ImageFilter.MedianFilter(3))
    )
    flat = strip.tobytes()
    return [sorted(flat[r * STRIP_W:(r + 1) * STRIP_W])[STRIP_W // 2] for r in range(STRIP_H)]


def _runs(dark: list[bool]) -> list[tuple[int, int]]:
    """Dark runs as (first row, last row), a few light rows inside bridged."""
    runs: list[tuple[int, int]] = []
    start = None
    for r, is_dark in enumerate(dark + [False]):
        if is_dark and start is None:
            start = r
        elif not is_dark and start is not None:
            if runs and start - runs[-1][1] - 1 <= BRIDGE:
                runs[-1] = (runs[-1][0], r - 1)
            else:
                runs.append((start, r - 1))
            start = None
    return runs


def _thin(run: tuple[int, int], n: int) -> bool:
    return n * BAND_MIN <= run[1] - run[0] + 1 <= n * BAND_MAX


def read(image: Image.Image, roi: Roi, marks: Marks | None = None) -> Seen | None:
    """What the tube in `roi` shows. `marks` are the tube's own, learnt when
    it stood empty; without them only an empty tube can be made sense of.
    None when the photograph cannot say: the light is off, or the box is off
    the picture."""
    rows = _rows(image, roi)
    if not rows or not frame_is_lit(image):
        return None
    n = len(rows)
    light = sorted(rows)[int(n * 0.9)]
    if light < MIN_LIGHT:
        # Nothing bright anywhere up the tube: dough to the top, or no light
        # behind this place. Only a tube known to be there can be the first.
        return Seen(SAMPLE, 1.5, 0.1) if marks is not None and max(rows) < MIN_LIGHT * 0.6 else None
    runs = _runs([v < light * DARK for v in rows])
    floor = runs[-1] if runs and runs[-1][1] >= n - 3 else None
    bands = [run for run in runs if run is not floor and _thin(run, n)]

    # Both bands in sight: the lowest thin stripe and the next one well above.
    lower = bands[-1] if bands else None
    upper = next(
        (b for b in reversed(bands[:-1]) if lower[0] - b[1] >= n * BANDS_APART), None
    ) if lower else None
    if lower and upper:
        seen = Marks(
            zero=round(lower[0] / n, 4), full=round((upper[1] + 1) / n, 4),
            thick=round((upper[1] - upper[0] + 1) / n, 4),
        )
        span = lower[0] - (upper[1] + 1)
        if floor is not None and floor[0] <= lower[1] + (n - lower[1]) * (1 - SAMPLE_FROM):
            # Filled short: the dough's top is under the lower band.
            return Seen(SAMPLE, round((lower[0] - floor[0]) / span, 4), 0.8, seen)
        return Seen(EMPTY, None, 0.9, seen)

    if marks is None:
        return Seen(UNMARKED)
    zero, full = marks.zero * n, marks.full * n
    span = zero - full
    if span < n * BANDS_APART / 2:
        return Seen(UNMARKED)
    if floor is None:
        return Seen(ABSENT, None, 0.7)
    # The upper band, near where it stood: how far the tube sits from there.
    near = [b for b in bands if abs((b[1] + 1) - full) <= n * BAND_REACH]
    if near:
        band = min(near, key=lambda b: abs((b[1] + 1) - full))
        shift = (band[1] + 1) - full
        level = (zero + shift - floor[0]) / span
        if level < -SAMPLE_FROM:
            return Seen(ABSENT, None, 0.4)  # a band, and nothing like a sample under it
        return Seen(SAMPLE, round(level, 4), 0.9)
    # No upper band apart from the dough: the dough has reached it, or this
    # is not the tube at all.
    level = (zero - floor[0]) / span
    hidden = (marks.thick * n + BRIDGE + 1) / span
    if level >= 1 - hidden:
        # Behind the band it is at the band's edge, for all anyone can see.
        return Seen(SAMPLE, 1.0 if level <= 1 + hidden else round(level, 4), 0.6)
    return Seen(ABSENT, None, 0.4)


def rise_percent(level: float, base: float) -> float:
    """How much the sample has grown over where it stood when it went in.

    The fill line is one volume and the upper band two, whatever the shape
    of the tube's foot, so a level is 1 + level volumes; a sample filled a
    little short or over is still measured against itself."""
    return round(((1 + level) / max(1 + base, 0.2) - 1) * 100, 1)
