# PyInstaller recipe for the server inside the desktop app.
#
#     python desktop/build_server.py        (which runs this)
#
# One folder, not one file: a one-file build unpacks itself to a temp
# directory on every start, which is slow, and on Windows leaves the real
# server running when its launcher is stopped.
#
# app/config.py finds alembic.ini, migrations/, templates and static files
# relative to its own location, so they are laid out here exactly as they
# are in the repository and nothing in app/ needs to know it is frozen.
import sys
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_all,
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

ROOT = Path(SPECPATH).parent

datas = [
    (str(ROOT / "alembic.ini"), "."),
    (str(ROOT / "migrations"), "migrations"),
    (str(ROOT / "app" / "templates"), "app/templates"),
    (str(ROOT / "app" / "static"), "app/static"),
    # The Claude Desktop extension's relay, zipped up on request.
    (str(ROOT / "app" / "mcpb"), "app/mcpb"),
]
binaries = []
hiddenimports = []

# Time zones: Windows has no zone database of its own.
datas += collect_data_files("tzdata")
# APScheduler finds its triggers and executors through package metadata.
datas += copy_metadata("apscheduler")
hiddenimports += collect_submodules("apscheduler")
# Uvicorn picks its loop and protocol classes by name at run time.
hiddenimports += collect_submodules("uvicorn")
# Alembic loads migrations/env.py from disk, which imports these.
hiddenimports += collect_submodules("app")
hiddenimports += ["logging.config"]
# Read out of a photographed barcode; imported inside a function, by name.
hiddenimports += ["zxingcpp"]
# HEIC decoding ships as a compiled library beside the package.
for package in ("pillow_heif",):
    more_datas, more_binaries, more_hidden = collect_all(package)
    datas += more_datas
    binaries += more_binaries
    hiddenimports += more_hidden

# The nodes' firmware, when it has been built (scripts/build_node_firmware.py).
# Without it the server still freezes and runs; it only has no firmware to offer.
firmware_bundle = ROOT / "app" / "firmware_bundle"
if firmware_bundle.is_dir():
    datas.append((str(firmware_bundle), "app/firmware_bundle"))
else:
    print("zakvaska-server.spec: no app/firmware_bundle; freezing without node firmware")
# The AI assistant endpoint (app/routes/mcp.py): the MCP SDK and its types,
# whose protocol eras and transports are picked by name at run time.
hiddenimports += collect_submodules("mcp.server") + collect_submodules("mcp_types")
# Serial ports: pyserial picks its implementation by the system at run time.
hiddenimports += collect_submodules("serial")
# Other people's work, named: the page About links to reads this file.
datas.append((str(ROOT / "THIRD-PARTY-NOTICES.md"), "."))

# esptool is NOT in here, and must not be. Zakvaska is MIT and esptool is
# GPL-2.0-or-later, so it ships as a program of its own in its own folder
# (esptool-tool.spec) and the server starts it like any other program
# (app/services/node_flash.py). Nothing under app/ imports it, so PyInstaller
# would not find it anyway; the names are excluded so that a stray import
# cannot bring it in unnoticed, and build_server.py reads the finished server
# and stops the build if any of them is inside.
sys.path.insert(0, SPECPATH)
from build_server import ESPTOOL_ONLY  # noqa: E402

a = Analysis(
    [str(ROOT / "desktop" / "server.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # httpx2 is not excluded any more: the MCP SDK imports it at start-up.
    excludes=["pytest", "tkinter", *ESPTOOL_ONLY],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    # Python's UTF-8 mode: every file is read as UTF-8 whatever the system's
    # code page says, as it is on the Mac and in the container.
    [("X utf8", None, "OPTION")],
    exclude_binaries=True,
    name="zakvaska-server",
    # A console program on purpose: the shell starts it with no window and
    # sends its output to a log file. Built windowless, Python would have
    # no stdout at all and uvicorn's logging would fail on start.
    console=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="zakvaska-server", upx=False)
