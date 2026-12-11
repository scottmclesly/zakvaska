#!/usr/bin/env python3
"""Freeze what the desktop app carries. Same command on macOS and Windows.

    python desktop/build_server.py [--dist DIR] [--work DIR]

Needs requirements.txt and desktop/requirements-build.txt installed in the
Python that runs it, and the network once, for esptool's source. Writes two
folders, which the Tauri build (desktop/src-tauri/tauri.conf.json) copies
into the app side by side:

    desktop/dist/zakvaska-server/   the server            -> server/
    desktop/dist/esptool/           esptool, on its own   -> esptool/

They are two programs on purpose. Zakvaska is MIT; esptool is
GPL-2.0-or-later and stays a separate program that the server starts, with
its licence and its source in its own folder (scripts/esptool_notices.py).
The build is not done until the server has been read back and found to hold
none of esptool, and the esptool beside it has said its version.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: Top-level modules that only esptool needs. The server's recipe excludes
#: them and `esptool_inside` looks for them. click, serial and
#: typing_extensions are not here: the server needs those for itself. Nor,
#: since the AI assistant endpoint (1.17.0), are cryptography, cffi and
#: pycparser: the MCP SDK imports cryptography, so the server carries them
#: as its own, under their own permissive licences (THIRD-PARTY-NOTICES.md).
ESPTOOL_ONLY = [
    "esptool", "espefuse", "espsecure", "esp_rfc2217_server", "esp_pylib",
    "intelhex", "reedsolo", "yaml", "_yaml",
    "rich", "rich_click", "pygments", "markdown_it", "mdurl",
]
#: Every module in the esptool program that is not Python's own. Each has its
#: licence in the folder beside the program and a line in
#: THIRD-PARTY-NOTICES.md; anything else turning up stops the build, so that
#: nothing ships there without its notice.
ESPTOOL_HOLDS = {
    "esptool", "esp_pylib", "click", "intelhex", "markdown_it", "mdurl",
    "pygments", "rich", "rich_click", "serial", "typing_extensions",
    # click needs it on Windows only, to colour a console.
    "colorama",
}

#: The same packages where the name on the folder is not the module's.
_DIST_NAMES = {"pyyaml", "markdown_it_py"}


def program(folder: Path) -> Path:
    return folder / (folder.name + (".exe" if sys.platform == "win32" else ""))


def _freeze(spec: str, dist: Path, work: Path) -> int:
    return subprocess.run(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
         "--distpath", str(dist), "--workpath", str(work), str(HERE / spec)],
        cwd=HERE.parent,
    ).returncode


def esptool_inside(server: Path) -> list[str]:
    """Everything in a frozen server that is esptool's: modules in the
    program's own archive, and files and folders beside it. Empty is right."""
    from PyInstaller.archive.readers import CArchiveReader

    names = set(ESPTOOL_ONLY)
    found: list[str] = []
    archive = CArchiveReader(str(program(server)))
    for entry in archive.toc:
        if entry.split(".")[0] in names:
            found.append(f"{entry} (in the program)")
        if entry.endswith(".pyz"):
            modules = archive.open_embedded_archive(entry).toc
            found += [f"{m} (module)" for m in modules if m.split(".")[0] in names]
    for path in server.rglob("*"):
        # "rich", "rich.py", "_yaml.cpython-312-darwin.so", "esp_pylib-1.2.1.dist-info"
        base = re.split(r"\.|-\d", path.name)[0].replace("-", "_").lower()
        if base in names or base in _DIST_NAMES:
            found.append(str(path.relative_to(server)))
    return sorted(set(found))


def _modules(exe: Path) -> set[str]:
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(exe))
    found: set[str] = set()
    for entry in archive.toc:
        if entry.endswith(".pyz"):
            found |= {m.split(".")[0] for m in archive.open_embedded_archive(entry).toc}
    return found


def strangers(tool: Path) -> list[str]:
    """What is in the esptool program that nobody has written a notice for:
    modules that are not Python's and not in ESPTOOL_HOLDS, and compiled
    libraries that came with a package and not with Python."""
    ours = {m for m in _modules(program(tool))
            if m not in sys.stdlib_module_names and not m.startswith("_")}
    inside = tool / "_internal"
    for path in inside.rglob("*"):
        owner = compiled_owner(path.relative_to(inside))
        if owner:
            ours.add(owner)
    return sorted(ours - ESPTOOL_HOLDS)


def compiled_owner(path: Path) -> str | None:
    """The package a compiled library in the program came with, or None
    when it is not a compiled library or it is Python's own.

    Python's own sit in `lib-dynload` on macOS and Linux, but loose beside
    everything else on Windows (`_ssl.pyd`, `select.pyd`), so they are known
    by name too, the same rule the modules go by."""
    if path.suffix not in (".so", ".pyd") or "lib-dynload" in path.parts:
        return None
    top = path.parts[0].split(".")[0]
    if len(path.parts) == 1 and (top in sys.stdlib_module_names or top.startswith("_")):
        return None
    return top


def tls_roots(server: Path) -> tuple[bool, str]:
    """Whether the frozen server can check an https server's certificate
    (ntfy, the barcode lookups) on a machine that is not this one.

    Python looks for certificate authorities where the build machine keeps
    them, a place no user's machine has, so that place is pointed at
    nothing here and the server must find the system's own
    (app/services/tls.py). On Windows it reads the system store anyway."""
    nowhere = str(HERE / "build" / "no-such-ca-bundle")
    env = {**os.environ, "SSL_CERT_FILE": nowhere, "SSL_CERT_DIR": nowhere}
    try:
        said = subprocess.run([str(program(server)), "--tls-check"], env=env,
                              capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    return said.returncode == 0, (said.stdout + said.stderr).strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dist", type=Path, default=HERE / "dist")
    parser.add_argument("--work", type=Path, default=HERE / "build")
    args = parser.parse_args()
    dist, work = args.dist.resolve(), args.work.resolve()
    server, tool = dist / "zakvaska-server", dist / "esptool"

    for spec in ("zakvaska-server.spec", "esptool-tool.spec"):
        code = _freeze(spec, dist, work)
        if code != 0:
            return code

    code = subprocess.run(
        [sys.executable, str(HERE.parent / "scripts" / "esptool_notices.py"), str(tool)]
    ).returncode
    if code != 0:
        return code

    inside = esptool_inside(server)
    if inside:
        print("\nbuild_server: the server has esptool's code inside it, and must not:",
              *inside[:40], sep="\n  ", file=sys.stderr)
        return 1

    tls_ok, tls_said = tls_roots(server)
    if not tls_ok:
        print("\nbuild_server: the server cannot check an https certificate, so "
              f"phone push and barcode lookups would fail:\n  {tls_said}",
              file=sys.stderr)
        return 1

    unknown = strangers(tool)
    if unknown:
        print("\nbuild_server: the esptool program holds packages with no notice written "
              "for them (THIRD-PARTY-NOTICES.md, ESPTOOL_HOLDS):", *unknown,
              sep="\n  ", file=sys.stderr)
        return 1

    # Its version, and nothing else: this goes nowhere near a port.
    said = subprocess.run([str(program(tool)), "version"], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=120)
    if said.returncode != 0 or "esptool" not in said.stdout.lower():
        print(f"\nbuild_server: {program(tool)} does not run:\n{said.stdout}{said.stderr}",
              file=sys.stderr)
        return 1

    print(f"\nServer frozen into {server} ({tls_said})")
    print(f"esptool, apart from it, in {tool}: {said.stdout.strip().splitlines()[-1]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
