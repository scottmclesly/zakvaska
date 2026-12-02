"""Reading a barcode out of a photograph.

This is the phone's way in: a phone on plain HTTP cannot open a live
camera, but it can take a picture and send it. The picture is opened by
Pillow (HEIC included, as every photo is) and read by `zxing-cpp`, which
is imported here and nowhere else, and only when a picture arrives: without
it installed, typing the digits and a USB scanner still work.
"""

from __future__ import annotations

import io

from PIL import Image, ImageOps

from app.services import photos

#: The retail codes a bag of flour carries. Nothing else is a product.
RETAIL = ("EAN13", "UPCA", "EAN8", "UPCE", "EAN-13", "UPC-A", "EAN-8", "UPC-E")
#: A phone's photo is far bigger than a barcode needs.
MAX_EDGE = 1600


class NoDecoder(RuntimeError):
    """zxing-cpp is not installed in this copy."""


def available() -> bool:
    """Whether this copy can read a picture at all. It cannot where
    zxing-cpp has no wheel (32-bit Pi OS): the page then does not offer to."""
    import importlib.util

    return importlib.util.find_spec("zxingcpp") is not None


def _open(data: bytes) -> Image.Image:
    if len(data) > photos.MAX_UPLOAD_BYTES:
        raise ValueError("That picture is too big.")
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    try:
        image = Image.open(io.BytesIO(data))
        image = ImageOps.exif_transpose(image).convert("L")
    except Exception as exc:  # noqa: BLE001 - whatever it is, it is not a picture
        raise ValueError("That file is not a picture.") from exc
    image.thumbnail((MAX_EDGE, MAX_EDGE))
    return image


def decode(data: bytes) -> str | None:
    """The digits of the first retail barcode in the picture, or None."""
    image = _open(data)
    try:
        import zxingcpp
    except ImportError as exc:
        raise NoDecoder("This copy cannot read barcodes from pictures.") from exc
    for found in zxingcpp.read_barcodes(image):
        kind = str(getattr(found.format, "name", found.format)).replace("_", "").upper()
        text = (found.text or "").strip()
        if kind.replace("-", "") in {r.replace("-", "") for r in RETAIL} and text.isdigit():
            return text
    return None
