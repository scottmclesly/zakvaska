#!/usr/bin/env python3
"""Put esptool's licence and source beside the esptool an install carries.

    python scripts/esptool_notices.py <directory>

Zakvaska is MIT. esptool is GPL-2.0-or-later, and a copy of it goes out in
the desktop app (as a program of its own, `desktop/esptool-tool.spec`) and
in the Docker image (in Python's packages). The GPL asks that whoever is
handed the program is handed its licence and its source too, so this lays
both out in one directory, with the licences of the packages esptool brings
with it:

    LICENSE                    esptool's, the GNU GPL version 2
    esptool-<version>.tar.gz   its source, as its authors published it
    README.txt                 what is here, and every package by name
    THIRD-PARTY-NOTICES.md     the notices, as at the top of the repository
    licenses/<package>/        each dependency's own licence files

The source is fetched here, when an install is built, and never when one
runs. It is the sdist of exactly the version in requirements.txt, and it is
refused unless its SHA-256 is the one written below. To move to a new
esptool: change the pin in requirements.txt, then VERSION and SDIST_SHA256
here (PyPI shows the hash on the release's "Download files" page);
`tests/test_release.py` fails while the two versions disagree.

Standard library only, so the Docker build can run it as it is. It reads
package metadata and never imports esptool.
"""

from __future__ import annotations

import hashlib
import importlib.metadata as metadata
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

VERSION = "5.7.0"
SDIST = f"esptool-{VERSION}.tar.gz"
SDIST_SHA256 = "cc5e66bfa7e0e01ac814c12618abf56e2d793d92827820f65755c6c128034da5"

NOTICES = ROOT / "THIRD-PARTY-NOTICES.md"
#: Licence texts for packages whose wheels carry none. Keyed by name and
#: version, so a new version is noticed instead of shipped under old words.
KEPT_HERE = {
    ("pyserial", "3.5"): ROOT / "scripts" / "licenses" / "pyserial-3.5-LICENSE.txt",
}
_LICENCE_FILE = re.compile(r"(licen[cs]e|copying|notice|authors)", re.IGNORECASE)


class NoticesError(Exception):
    """The directory could not be laid out. The message says what to do."""


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch_sdist(dest: Path) -> Path:
    """esptool's source into `dest`, checked. One already there and right is kept."""
    target = dest / SDIST
    if target.is_file() and sha256_of(target) == SDIST_SHA256:
        return target
    with tempfile.TemporaryDirectory() as scratch:
        done = subprocess.run(
            [sys.executable, "-m", "pip", "download", "--no-deps", "--no-binary", "esptool",
             "--disable-pip-version-check", "--dest", scratch, f"esptool=={VERSION}"],
            capture_output=True, text=True,
        )
        got = Path(scratch) / SDIST
        if done.returncode != 0 or not got.is_file():
            raise NoticesError(f"esptool {VERSION}'s source could not be downloaded:\n"
                               f"{done.stdout}{done.stderr}")
        found = sha256_of(got)
        if found != SDIST_SHA256:
            raise NoticesError(f"{SDIST} is not the file this build expects.\n"
                               f"  expected sha256 {SDIST_SHA256}\n"
                               f"  found    sha256 {found}\n"
                               "Nothing was kept. See scripts/esptool_notices.py.")
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(got, target)
    return target


def _name(requirement: str) -> str:
    found = re.match(r"[A-Za-z0-9._-]+", requirement.strip())
    return re.sub(r"[-_.]+", "-", found.group(0)).lower() if found else ""


def dependencies() -> list[metadata.Distribution]:
    """Every installed package esptool needs, and what those need. A
    requirement that is only for an extra is skipped, and one that is not
    installed is not shipped, whatever the reason."""
    seen: dict[str, metadata.Distribution] = {}
    todo = ["esptool"]
    while todo:
        name = todo.pop()
        if not name or name in seen:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        seen[name] = dist
        todo += [_name(r) for r in dist.requires or [] if not re.search(r"extra\s*==", r)]
    seen.pop("esptool", None)
    return [seen[name] for name in sorted(seen)]


def licence_name(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    said = meta.get("License-Expression")
    if said:
        return said
    classed = [c.rsplit("::", 1)[-1].strip() for c in meta.get_all("Classifier") or []
               if c.startswith("License ::")]
    if classed:
        return " / ".join(classed)
    said = (meta.get("License") or "").strip()
    return said.splitlines()[0] if said else "see its licence file"


def licence_files(dist: metadata.Distribution) -> list[Path]:
    name, version = _name(dist.metadata["Name"]), dist.version
    found = [Path(str(dist.locate_file(f))) for f in dist.files or []
             if ".dist-info" in str(f) and _LICENCE_FILE.search(Path(str(f)).name)]
    found = [path for path in found if path.is_file()]
    if not found and (name, version) in KEPT_HERE:
        found = [KEPT_HERE[(name, version)]]
    return found


def _readme(parts: list[tuple[str, str, str, list[str]]]) -> str:
    lines = [
        "esptool, as Zakvaska carries it",
        "===============================",
        "",
        f"esptool {VERSION} is the program Zakvaska runs to write firmware to a blank",
        "board. It is not part of Zakvaska and Zakvaska's licence (MIT) does not cover",
        "it: it is a separate program under the GNU General Public License, version 2",
        "or (at your option) any later version. It is here unmodified.",
        "",
        "  LICENSE                   esptool's licence",
        f"  {SDIST}      esptool's complete source, as published on PyPI",
        f"                            sha256 {SDIST_SHA256}",
        "  THIRD-PARTY-NOTICES.md    the notices in full, with how to ask for the source",
        "  licenses/                 the licences of the packages below",
        "",
        "Packages esptool needs, which travel with it:",
        "",
    ]
    for name, version, licence, files in parts:
        where = f"licenses/{name}-{version}/" if files else "no licence file found"
        lines.append(f"  {name} {version}: {licence} ({where})")
    lines += [
        "",
        "That is everything the esptool package says it needs. The desktop app's",
        "esptool program holds only what the esptool command itself uses; cffi,",
        "cryptography, pycparser, PyYAML and reedsolo are for espefuse and",
        "espsecure, which the desktop app does not carry. In Docker all of them",
        "are installed.",
        "",
        "Python itself and the PyInstaller bootloader are not in this list.",
        "",
    ]
    return "\n".join(lines)


def lay_out(dest: Path) -> list[str]:
    """Write everything into `dest` and return the packages with no licence text."""
    try:
        esptool = metadata.distribution("esptool")
    except metadata.PackageNotFoundError as exc:
        raise NoticesError("esptool is not installed in this Python") from exc
    if esptool.version != VERSION:
        raise NoticesError(f"esptool {esptool.version} is installed, but the source pinned in "
                           f"scripts/esptool_notices.py is for {VERSION}")
    own = licence_files(esptool)
    if not own:
        raise NoticesError("the installed esptool has no LICENSE file to ship")
    if not NOTICES.is_file():
        raise NoticesError(f"{NOTICES.name} is missing")

    dest.mkdir(parents=True, exist_ok=True)
    fetch_sdist(dest)
    shutil.copyfile(own[0], dest / "LICENSE")
    shutil.copyfile(NOTICES, dest / NOTICES.name)

    licences = dest / "licenses"
    if licences.exists():
        shutil.rmtree(licences)
    parts, bare = [], []
    for dist in dependencies():
        name, version = _name(dist.metadata["Name"]), dist.version
        files = licence_files(dist)
        for path in files:
            into = licences / f"{name}-{version}"
            into.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, into / path.name)
        if not files:
            bare.append(f"{name} {version}")
        parts.append((name, version, licence_name(dist), [p.name for p in files]))
    (dest / "README.txt").write_text(_readme(parts), encoding="utf-8")
    return bare


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    dest = Path(argv[0]).resolve()
    try:
        bare = lay_out(dest)
    except NoticesError as exc:
        print(f"esptool_notices: {exc}", file=sys.stderr)
        return 1
    print(f"esptool {VERSION}: licence, source and notices are in {dest}")
    if bare:
        # A package whose wheel has no licence file needs its text kept in
        # scripts/licenses/ (KEPT_HERE). Not shipping one is not an option.
        print("esptool_notices: no licence text for: " + ", ".join(bare), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
