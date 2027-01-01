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
(`tests/synth_tubes.py`), then the first real ones (1.40.1,
`tests/fixtures/box-tubes-empty.jpg`): rings drawn with a marker pen. Those
taught two things. A drawn ring is thin and lets light through, so a band is
looked for as a *dip* in the light (`FAINT`) and not as something as dark as
dough. And a tube's lit strip is a dozen pixels wide, less than the camera's
shift is known to, so a reading that finds no band is tried a few pixels to
each side (`find`).

Then the first real dough (1.44.0), and a box drawn over a tube that already
had dough in it. A tube need not be seen empty to be read: its upper band is
still in sight over the dough, and the lower one is either the top of the
dark (dough at the fill line or under it) or a known distance below the
upper (`spacing`: this tube's own bands before its box was redrawn, else
another tube's). Marks made that way are a guess (`Seen.guessed`): they are
read by, and are learnt properly the next time the tube stands empty.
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
#: A row is dough when its middle grey is under this share of the light's.
DARK = 0.75
#: A row is a band when it is under this share: a ring drawn with a marker
#: read at 0.5 to 0.76 of the light on the first real tubes.
FAINT = 0.88
#: A strip with little light left in it is held to this share of the pad's.
PAD_SHARE = 0.97
#: How far to each side a tube is looked for, in pixels of the photograph.
SIDE_STEPS = (-3, 3, -6, 6)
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
#: Guessing the bands over dough (`_guess`). The upper band is the darkest
#: stripe above the dough; another stripe counts beside it only when it is
#: within this of as dark, as a share of the light.
AS_DARK = 0.15
#: The dark up from the floor is dough, and not the tube's foot, once it is
#: this much of the box.
DOUGH_FROM = 0.12
#: The top of the dark is the lower band's own edge when it is this near
#: where a known spacing puts it, as a share of the spacing.
EDGE_NEAR = 0.2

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
    #: Both bands were measured in this photograph, or, when `guessed`,
    #: worked out from the upper band over dough.
    marks: Marks | None = None
    guessed: bool = False
    #: For a sample: the two edges its level was measured between, where
    #: they stand on *this* photograph (shares of the box from its top). The
    #: tube's marks moved by however far the upper band is from where it was
    #: learnt, so they are what to draw, and the marks are not.
    zero: float | None = None
    full: float | None = None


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


def _pad(image: Image.Image) -> int:
    """How bright the light pad is in this photograph."""
    small = image.convert("L").resize((64, 48), Image.Resampling.BOX)
    return sorted(small.tobytes())[int(64 * 48 * 0.97)]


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


def _same(seen: Marks, marks: Marks) -> bool:
    """These two stripes are the tube's own bands: as far apart, and about
    where they stood."""
    return (
        abs((seen.zero - seen.full) - (marks.zero - marks.full)) <= 0.2 * (marks.zero - marks.full)
        and abs(seen.full - marks.full) <= BAND_REACH
    )


def find(
    image: Image.Image, roi: Roi, marks: Marks | None = None, *,
    spacing: float | None = None, sure: bool = True,
) -> Seen | None:
    """`read`, and when that finds no band, the same a few pixels to each
    side: the lit part of a tube is narrower than the camera's shift is
    known to. The first place a band is found is the tube."""
    seen = read(image, roi, marks, spacing=spacing, sure=sure)
    if seen is not None and seen.confidence >= 0.8:
        return seen
    x, y, w, h = roi
    tried = [seen]
    for step in SIDE_STEPS:
        beside = read(image, (x + step / image.size[0], y, w, h), marks, spacing=spacing, sure=sure)
        if beside is not None and beside.confidence >= 0.8:
            return beside
        tried.append(beside)
    # Nothing certain anywhere: a guess over dough, nearest the box first.
    return next((one for one in tried if one is not None and one.guessed), seen)


def _guess(
    rows: list[int], light: int, floor: tuple[int, int] | None, bands: list[tuple[int, int]],
    spacing: float | None,
) -> Seen | None:
    """A tube with dough in it whose bands were never learnt: the upper band
    is in sight over the dough, and the fill line is the top of the dark, or
    `spacing` (a share of the box) under the upper band when that is known
    and the dough has left it. None when that cannot be made out."""
    n = len(rows)
    if floor is None or n - floor[0] < n * DOUGH_FROM:
        return None
    over = [b for b in bands if b[1] < floor[0]]
    if not over:
        return None
    depth = {b: min(rows[b[0]:b[1] + 1]) / light for b in over}
    darkest = min(depth.values())
    if darkest >= DARK:
        return None  # a smear or a bubble, not a band: a band has a dark heart
    strong = [b for b in over if depth[b] <= darkest + AS_DARK]
    if len(strong) > 2:
        return None  # stripes all alike: graduations, not two bands
    upper = strong[0]
    full, thick = upper[1] + 1, upper[1] - upper[0] + 1
    if len(strong) == 2:
        # Both bands clear of the dough: it was filled short of the line.
        zero = strong[1][0]
    elif spacing:
        zero = full + spacing * n
        if abs(floor[0] - zero) <= EDGE_NEAR * spacing * n:
            zero = floor[0]  # the lower band itself, seen: better than a borrowed distance
    else:
        zero = floor[0]
    span = zero - full
    if span < n * BANDS_APART / 2 or zero > n:
        return None
    level = (zero - floor[0]) / span
    if level < -SAMPLE_FROM:
        return None
    return Seen(
        SAMPLE, round(level, 4), 0.6,
        Marks(zero=round(zero / n, 4), full=round(full / n, 4), thick=round(thick / n, 4)), guessed=True,
        zero=round(zero / n, 4), full=round(full / n, 4),
    )


def read(
    image: Image.Image, roi: Roi, marks: Marks | None = None, *,
    spacing: float | None = None, sure: bool = True,
) -> Seen | None:
    """What the tube in `roi` shows. `marks` are the tube's own; `sure` says
    they were learnt off the empty tube, and not guessed or carried over from
    a box since redrawn, which are read by but give way to the first pair of
    bands the empty tube shows. Without marks an empty tube gives them, a
    tube with dough in it has them guessed (`_guess`, `spacing` being how far
    apart bands are known to stand, as a share of this box), bare light is a
    tube gone, and anything else is `UNMARKED`: something is there that
    cannot be read. None when the photograph cannot say: the light is off,
    or the box is off the picture."""
    rows = _rows(image, roi)
    if not rows or not frame_is_lit(image):
        return None
    n = len(rows)
    # The light is the strip's own, or the pad's when dough has climbed so
    # far that little of the strip is still lit.
    light = max(sorted(rows)[int(n * 0.9)], round(_pad(image) * PAD_SHARE))
    if light < MIN_LIGHT:
        # Nothing bright anywhere up the tube: dough to the top, or no light
        # behind this place. Only a tube known to be there can be the first.
        if marks is not None and max(rows) < MIN_LIGHT * 0.6:
            return Seen(SAMPLE, 1.5, 0.1, zero=marks.zero, full=marks.full)
        return None
    runs = _runs([v < light * DARK for v in rows])
    floor = runs[-1] if runs and runs[-1][1] >= n - 3 else None
    # A band is a dip in the light that is not the dough or the tube's foot.
    # Nor is a stripe the top of the box cuts through: the dark over the light
    # pad, of which the box shows only an edge.
    bands = [
        run for run in _runs([v < light * FAINT for v in rows])
        if run[0] > 2 and run[1] < n - 3 and _thin(run, n)
    ]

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
        short = floor is not None and floor[0] <= lower[1] + (n - lower[1]) * (1 - SAMPLE_FROM)
        if not short:
            # A tube whose bands are known keeps them unless these two stripes
            # are its bands, a little off: printed graduations and a smear
            # make stripes too. A box drawn again forgets the bands, and
            # learns whatever pair it sees.
            # Bands that are only a guess give way to the pair the empty
            # tube shows, but not with dough standing in it: stripes over
            # dough are not to be learnt from.
            dough = floor is not None and n - floor[0] >= n * DOUGH_FROM
            if marks is None or _same(seen, marks) or (not sure and not dough):
                return Seen(EMPTY, None, 0.9, seen)
            if floor is None:
                return Seen(EMPTY, None, 0.5)
        if marks is not None and _same(seen, marks):
            # Filled short: the dough's top is under the lower band. The marks
            # are not learnt from it: a smear over dough can pass for a band.
            return Seen(SAMPLE, round((lower[0] - floor[0]) / span, 4), 0.8, zero=seen.zero, full=seen.full)
    if marks is None:
        guess = _guess(rows, light, floor, bands, spacing)
        if guess is not None:
            return guess
        if floor is None and not bands and not runs:
            return Seen(ABSENT, None, 0.7)  # light from top to bottom: nothing stands here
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
        return Seen(
            SAMPLE, round(level, 4), 0.9, zero=round((zero + shift) / n, 4), full=round((full + shift) / n, 4),
        )
    # No upper band apart from the dough: the dough has reached it, or this
    # is not the tube at all.
    level = (zero - floor[0]) / span
    hidden = (marks.thick * n + BRIDGE + 1) / span
    if level >= 1 - hidden:
        # Behind the band it is at the band's edge, for all anyone can see.
        return Seen(
            SAMPLE, 1.0 if level <= 1 + hidden else round(level, 4), 0.6, zero=marks.zero, full=marks.full,
        )
    return Seen(ABSENT, None, 0.4)


def rise_percent(level: float, base: float) -> float:
    """How much the sample has grown over where it stood when it went in.

    The fill line is one volume and the upper band two, whatever the shape
    of the tube's foot, so a level is 1 + level volumes; a sample filled a
    little short or over is still measured against itself."""
    return round(((1 + level) / max(1 + base, 0.2) - 1) * 100, 1)
