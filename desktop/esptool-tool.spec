# PyInstaller recipe for esptool as the desktop app carries it: a program of
# its own, in its own folder, beside the server and never inside it.
#
#     python desktop/build_server.py        (which runs this after the server's)
#
# Zakvaska is MIT and esptool is GPL-2.0-or-later, so the two are kept apart
# the whole way down: this program is esptool and what esptool needs, and
# nothing of Zakvaska's. Its entry point is esptool's own `__main__.py`, the
# file `python -m esptool` runs, taken as it is from the installed package.
# The server starts it as any program is started (app/services/node_flash.py)
# and reads what it prints.
#
# build_server.py then puts esptool's LICENSE, its source and the licences of
# its dependencies in the same folder (scripts/esptool_notices.py).
from importlib.util import find_spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

package = find_spec("esptool")
if package is None or not package.submodule_search_locations:
    raise SystemExit("esptool-tool.spec: esptool is not installed (requirements.txt)")
entry = Path(list(package.submodule_search_locations)[0]) / "__main__.py"

datas = []
binaries = []
hiddenimports = []
# esptool finds its flasher stubs (targets/stub_flasher/*/*.json) beside its
# own files on disk, so the code and the data are collected whole. esp_pylib
# is where its reset sequences and logging live.
for name in ("esptool", "esp_pylib"):
    more_datas, more_binaries, more_hidden = collect_all(name)
    datas += more_datas
    binaries += more_binaries
    hiddenimports += more_hidden

a = Analysis(
    [str(entry)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    # Pillow and websockets are not esptool's: Pygments can draw pictures
    # with one and esp_pylib can talk to a socket with the other, and esptool
    # asks for neither. attrs is the server's (the MCP SDK brings it, 1.17.0);
    # rich only pretty-prints attrs classes if it finds it. Left out, so that
    # what is inside is what THIRD-PARTY-NOTICES.md says is inside;
    # build_server.py checks.
    excludes=["pytest", "tkinter", "PIL", "websockets", "attr", "attrs"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    # Unbuffered, so each line of progress arrives as it is said: the server
    # reads them one by one. And UTF-8 whatever the system's code page is.
    [("u", None, "OPTION"), ("X utf8", None, "OPTION")],
    exclude_binaries=True,
    name="esptool",
    console=True,
    upx=False,
)
coll = COLLECT(exe, a.binaries, a.datas, name="esptool", upx=False)
