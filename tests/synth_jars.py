"""Drawn jars: backlit frames for the rise reader, with the truth known.

There is no camera yet. These are what it should see: jars in silhouette
against a light pad, with the things that make a real jar hard to read drawn
in on purpose. Each frame comes with where every jar's box is and where its
starter's top really is, so a reading can be marked.

Deterministic for a given seed. Pillow only.
"""

from __future__ import annotations

import io
import random
from dataclasses import dataclass

from PIL import Image, ImageDraw, ImageFilter


@dataclass(frozen=True)
class Jar:
    level: float                 # the starter's top, 0 floor .. 1 rim
    band: float | None = None    # where the black feeding band is, same scale
    smear: float = 0.0           # 0 clean .. 1 walls thick with residue
    condensation: float = 0.0    # 0 dry .. 1 fogged and beaded
    bubbles: int = 12


@dataclass(frozen=True)
class Frame:
    image: Image.Image
    rois: list[tuple[float, float, float, float]]   # each jar's inside, as fractions
    jars: list[Jar]


def frame(jars: list[Jar], *, size=(1600, 1200), lit=True, seed=1, jpeg_quality=82) -> Frame:
    rng = random.Random(seed)
    width, height = size
    back = 236 if lit else 14
    image = Image.new("L", size, back)
    draw = ImageDraw.Draw(image)
    # A light pad is not even: brighter in the middle.
    for i in range(0, height, 8):
        fall = int(22 * abs(i / height - 0.5) * 2) if lit else 0
        draw.rectangle([0, i, width, i + 8], fill=back - fall)

    rois = []
    slot = width / len(jars)
    for n, jar in enumerate(jars):
        jar_w, jar_h = slot * 0.5, height * 0.62
        left = slot * n + (slot - jar_w) / 2
        top = height * 0.2
        wall = max(4, int(jar_w * 0.03))
        inner = (left + wall, top, left + jar_w - wall, top + jar_h - 3 * wall)
        in_w, in_h = inner[2] - inner[0], inner[3] - inner[1]
        glass = 222 if lit else 12
        # glass: a little dimmer than the pad, with dark walls and a thick base
        draw.rectangle([left, top, left + jar_w, top + jar_h], fill=70 if lit else 8)
        draw.rectangle(inner, fill=glass)

        surface = inner[3] - jar.level * in_h
        if lit and jar.condensation > 0:
            haze = int(40 * jar.condensation)
            draw.rectangle([inner[0], inner[1], inner[2], surface], fill=glass - haze)
            for _ in range(int(260 * jar.condensation)):
                cx = rng.uniform(inner[0], inner[2])
                cy = rng.uniform(inner[1], max(surface - 4, inner[1] + 1))
                r = rng.uniform(2, 7)
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=rng.randint(120, 175))
                draw.ellipse([cx - r * 0.5, cy - r * 0.6, cx + r * 0.2, cy - r * 0.1], fill=235)
        if lit and jar.smear > 0:
            # residue on the walls above the level, and drips running down
            for side in (inner[0], inner[2]):
                for _ in range(int(14 * jar.smear) + 2):
                    reach = rng.uniform(0.05, 0.24) * in_w * jar.smear ** 0.5
                    cy = rng.uniform(inner[1] + 0.05 * in_h, max(surface - 2, inner[1] + 0.06 * in_h))
                    ry = rng.uniform(0.02, 0.09) * in_h
                    x0, x1 = (side, side + reach) if side == inner[0] else (side - reach, side)
                    draw.ellipse([x0 - reach * 0.4, cy - ry, x1 + reach * 0.4, cy + ry],
                                 fill=rng.randint(70, 150))
            for _ in range(int(3 * jar.smear)):
                # a thin tide line where an earlier peak stood: right across, but faint
                y = rng.uniform(inner[1] + 0.05 * in_h, max(surface - 0.05 * in_h, inner[1] + 0.06 * in_h))
                draw.line([inner[0], y, inner[2], y + rng.uniform(-3, 3)], fill=175, width=2)

        if jar.level > 0:
            body = rng.randint(38, 56) if lit else 6
            dome = in_h * 0.012
            draw.rectangle([inner[0], surface + dome, inner[2], inner[3]], fill=body)
            draw.ellipse([inner[0], surface - dome, inner[2], surface + 3 * dome], fill=body)
            for _ in range(jar.bubbles if lit else 0):
                cx = rng.uniform(inner[0] + 6, inner[2] - 6)
                cy = rng.uniform(surface + 2 * dome + 4, inner[3] - 6) if inner[3] - surface > 20 else surface + 6
                r = rng.uniform(2, in_w * 0.035)
                draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=rng.randint(95, 150))

        if jar.band is not None:
            thick = in_h * 0.03
            y = inner[3] - jar.band * in_h
            draw.rectangle([left - 2, y - thick / 2, left + jar_w + 2, y + thick / 2], fill=9 if lit else 3)

        rois.append((inner[0] / width, inner[1] / height, in_w / width, in_h / height))

    image = image.filter(ImageFilter.GaussianBlur(1.1))
    noisy = image.load()
    for _ in range(width * height // 12):
        x, y = rng.randrange(width), rng.randrange(height)
        noisy[x, y] = max(0, min(255, noisy[x, y] + rng.randint(-9, 9)))
    # Through the camera's own compression, as a real frame arrives.
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, "JPEG", quality=jpeg_quality)
    return Frame(Image.open(io.BytesIO(buffer.getvalue())), rois, list(jars))


def jpeg(jars: list[Jar], **kwargs) -> tuple[bytes, Frame]:
    """The frame as the bytes the box node would post."""
    made = frame(jars, **kwargs)
    buffer = io.BytesIO()
    made.image.save(buffer, "JPEG", quality=85)
    return buffer.getvalue(), made
