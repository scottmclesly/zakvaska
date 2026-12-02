"""Other people's work in an install: the notices, and where esptool's
licence and source are on this machine.

Zakvaska is MIT. esptool, which it runs as a separate program to flash a
blank board, is GPL-2.0-or-later, and whoever is handed a copy is owed its
licence and its source. `THIRD-PARTY-NOTICES.md` at the top of the
repository says all of it; the builds put it, the licence and the source
where this module looks (`scripts/esptool_notices.py` lays the folder out).
Nothing here imports esptool or reads the network.
"""

from __future__ import annotations

import sys
from pathlib import Path

from app.config import PROJECT_ROOT
from app.services import node_flash

NOTICES = "THIRD-PARTY-NOTICES.md"


def text() -> str | None:
    """The notices as written, or None on an install that was built without them."""
    try:
        return (PROJECT_ROOT / NOTICES).read_text(encoding="utf-8")
    except OSError:
        return None


def esptool_folder() -> Path | None:
    """The folder holding esptool's LICENSE and source on this install: beside
    the program in the desktop app, `third-party/esptool` in the Docker
    image. None when run from source, where pip installed esptool and its
    source is the same file on PyPI."""
    if getattr(sys, "frozen", False):
        folder = node_flash.frozen_esptool().parent
    else:
        folder = PROJECT_ROOT / "third-party" / "esptool"
    return folder if (folder / "LICENSE").is_file() else None
