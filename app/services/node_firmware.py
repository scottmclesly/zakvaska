"""The firmware a release carries for its nodes.

`app/firmware_bundle/<node>/<chip>/` holds four images and a `manifest.json`
(`docs/node-protocol.md`, section 5), written by
`scripts/build_node_firmware.py` before a release is packaged. The directory
is not in git and nothing is fetched at run time: a checkout or a release
without it simply has no firmware to offer, and `bundle()` says None.

A bundle is believed only whole. Every file's size and SHA-256 are checked
against the manifest each time it is loaded, and a manifest that would write
over the node's stored networks (the NVS partition) is not a bundle at all.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

BUNDLE_DIR = Path(__file__).resolve().parent.parent / "firmware_bundle"

#: Where the node keeps its networks and its token. The same in every
#: partition table a node has had; no update of any kind writes here.
NVS_START, NVS_END = 0x9000, 0xE000

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\.bin$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_FLASH_SIZE = re.compile(r"^(\d{1,3})MB$")
_FLASH_MODES = ("qio", "qout", "dio", "dout")
_FLASH_FREQ = re.compile(r"^\d{1,3}m$")
_VERSION = re.compile(r"^\d+(?:\.\d+){0,3}")


@dataclass(frozen=True)
class Bundle:
    node: str
    chip: str
    version: str
    app_path: Path
    app_size: int
    app_sha256: str
    flash_args: list[tuple[int, Path]]
    flash_size: str
    flash_mode: str
    flash_freq: str


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            digest.update(block)
    return digest.hexdigest()


def touches_nvs(offset: int, size: int) -> bool:
    return offset < NVS_END and offset + size > NVS_START


def read_manifest(directory: Path, node: str, chip: str) -> Bundle:
    """The bundle in `directory`, or ValueError saying what is wrong with it."""
    try:
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"no readable manifest: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ValueError("the manifest is not an object")
    if manifest.get("node") != node or manifest.get("chip") != chip:
        raise ValueError("the manifest is for another node or chip")
    version = manifest.get("version")
    if not isinstance(version, str) or not _VERSION.match(version):
        raise ValueError("no version")
    size, mode, freq = (manifest.get(k) for k in ("flash_size", "flash_mode", "flash_freq"))
    if not (isinstance(size, str) and _FLASH_SIZE.match(size)
            and mode in _FLASH_MODES and isinstance(freq, str) and _FLASH_FREQ.match(freq)):
        raise ValueError("flash size, mode or frequency missing")
    flash_bytes = int(_FLASH_SIZE.match(size).group(1)) * 1024 * 1024

    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("no files")
    checked: dict[str, tuple[int, Path, int, str]] = {}
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError("a file entry is not an object")
        name, digest, length = entry.get("name"), entry.get("sha256"), entry.get("size")
        if not isinstance(name, str) or not _FILE.match(name) or name in checked:
            raise ValueError(f"bad file name: {name!r}")
        try:
            offset = int(entry.get("offset"), 16)
        except (TypeError, ValueError):
            raise ValueError(f"{name}: bad offset") from None
        if isinstance(length, bool) or not isinstance(length, int) or length <= 0:
            raise ValueError(f"{name}: bad size")
        if not isinstance(digest, str) or not _SHA.match(digest):
            raise ValueError(f"{name}: bad sha256")
        if offset < 0 or offset + length > flash_bytes:
            raise ValueError(f"{name}: does not fit {size}")
        if touches_nvs(offset, length):
            raise ValueError(f"{name}: would write over the node's stored networks")
        path = directory / name
        try:
            actual = path.stat().st_size
        except OSError:
            raise ValueError(f"{name}: missing") from None
        if actual != length or sha256_of(path) != digest:
            raise ValueError(f"{name}: not the file the manifest describes")
        checked[name] = (offset, path, length, digest)
    spans = sorted((offset, offset + length) for offset, _, length, _ in checked.values())
    if any(a_end > b_start for (_, a_end), (b_start, _) in zip(spans, spans[1:])):
        raise ValueError("two files overlap")

    app = manifest.get("app")
    if not isinstance(app, dict) or app.get("name") not in checked:
        raise ValueError("no app image named")
    _, app_path, app_size, app_sha = checked[app["name"]]
    if app.get("size") != app_size or app.get("sha256") != app_sha:
        raise ValueError("the app entry disagrees with its file")
    return Bundle(
        node=node, chip=chip, version=version,
        app_path=app_path, app_size=app_size, app_sha256=app_sha,
        flash_args=sorted((offset, path) for offset, path, _, _ in checked.values()),
        flash_size=size, flash_mode=mode, flash_freq=freq,
    )


def bundle(node: str, chip: str) -> Bundle | None:
    """The firmware this release carries for `node` on `chip`, or None when
    there is none or it is damaged."""
    if not _NAME.match(node or "") or not _NAME.match(chip or ""):
        return None
    try:
        return read_manifest(BUNDLE_DIR / node / chip, node, chip)
    except ValueError:
        return None


def chips(node: str) -> list[str]:
    """The chips there is a sound bundle for."""
    if not _NAME.match(node or ""):
        return []
    try:
        names = sorted(p.name for p in (BUNDLE_DIR / node).iterdir() if p.is_dir())
    except OSError:
        return []
    return [name for name in names if bundle(node, name) is not None]


def _numbers(version: str) -> tuple[int, ...] | None:
    found = _VERSION.match(version.strip()) if isinstance(version, str) else None
    if not found:
        return None
    parts = [int(n) for n in found.group(0).split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def is_newer(bundle_version: str, node_fw: str) -> bool:
    """Whether the bundle is a later version than the node runs. A version
    that cannot be read is never grounds for an update."""
    ours, theirs = _numbers(bundle_version), _numbers(node_fw)
    return ours is not None and theirs is not None and ours > theirs
