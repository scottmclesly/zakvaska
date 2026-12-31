"""Drawn sample tubes: backlit frames for the tube reader, with the truth
known. What the box's camera should see of a banded tube standing in the gap
between two jars: a bright strip, two black bands across it, and a grey
column of dough up from the floor. Pillow only."""

from __future__ import annotations

import io

from PIL import Image, ImageDraw

SIZE = (640, 480)
#: The tube's inside: left, right, its floor and its open top, in pixels.
LEFT, RIGHT, FLOOR, TOP = 300, 330, 320, 96
#: The top edge of the lower band and the bottom edge of the upper one.
ZERO, FULL = 250, 180
BAND = 5
#: The box a baker would draw: the lit middle, floor to above the upper band.
ROI = ((LEFT + 3) / 640, 120 / 480, (RIGHT - LEFT - 6) / 640, (FLOOR - 120) / 480)


def frame(
    level: float | None = None, *, tube: bool = True, bands: bool = True, lit: bool = True,
    dx: int = 0, dy: int = 0, dough: int = 112,
) -> Image.Image:
    """One photograph. `level` is the dough's top in band units (0 the fill
    line, 1 double), None for an empty tube; `tube=False` is the bare gap.
    `dx`, `dy` put the tube back a little off."""
    image = Image.new("L", SIZE, 240 if lit else 12)
    draw = ImageDraw.Draw(image)
    # The jars either side: dark, as starter and lids are against the light.
    draw.rectangle([120, 90, LEFT - 14, 340], fill=70 if lit else 8)
    draw.rectangle([RIGHT + 14, 90, 520, 340], fill=64 if lit else 8)
    draw.rectangle([0, 340, 640, 480], fill=48 if lit else 6)
    if tube and lit:
        left, right, floor, top = LEFT + dx, RIGHT + dx, FLOOR + dy, TOP + dy
        draw.line([left, top, left, floor], fill=150, width=2)
        draw.line([right, top, right, floor], fill=150, width=2)
        draw.rectangle([left - 8, floor, right + 8, floor + 16], fill=96)   # its foot
        if level is not None:
            y = ZERO + dy - level * (ZERO - FULL)
            draw.rectangle([left + 1, y, right - 1, floor], fill=dough)
        if bands:
            draw.rectangle([left - 1, ZERO + dy, right + 1, ZERO + dy + BAND], fill=16)
            draw.rectangle([left - 1, FULL + dy - BAND, right + 1, FULL + dy], fill=16)
    return image


def jpeg(*args, **kwargs) -> bytes:
    buffer = io.BytesIO()
    frame(*args, **kwargs).convert("RGB").save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


# --- two places -------------------------------------------------------------------

#: Two gaps between three jars, a tube's place in each. What stands in a
#: place is None (nothing), "empty" (a banded tube) or a level in band units.
LEFTS = (210, 400)
ROIS = tuple(((left + 3) / 640, 120 / 480, (RIGHT - LEFT - 6) / 640, (FLOOR - 120) / 480) for left in LEFTS)


def pair(first=None, second=None, *, bands: bool = True, dough: int = 112) -> Image.Image:
    """One photograph of both places."""
    image = Image.new("L", SIZE, 240)
    draw = ImageDraw.Draw(image)
    for a, b in ((60, 196), (254, 386), (444, 580)):
        draw.rectangle([a, 90, b, 340], fill=68)
    draw.rectangle([0, 340, 640, 480], fill=48)
    width = RIGHT - LEFT
    for left, what in zip(LEFTS, (first, second)):
        if what is None:
            continue
        right = left + width
        draw.line([left, TOP, left, FLOOR], fill=150, width=2)
        draw.line([right, TOP, right, FLOOR], fill=150, width=2)
        draw.rectangle([left - 8, FLOOR, right + 8, FLOOR + 16], fill=96)
        if what != "empty":
            draw.rectangle([left + 1, ZERO - what * (ZERO - FULL), right - 1, FLOOR], fill=dough)
        if bands:
            draw.rectangle([left - 1, ZERO, right + 1, ZERO + BAND], fill=16)
            draw.rectangle([left - 1, FULL - BAND, right + 1, FULL], fill=16)
    return image


def pair_jpeg(*args, **kwargs) -> bytes:
    buffer = io.BytesIO()
    pair(*args, **kwargs).convert("RGB").save(buffer, "JPEG", quality=85)
    return buffer.getvalue()
