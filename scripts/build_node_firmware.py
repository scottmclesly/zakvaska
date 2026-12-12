#!/usr/bin/env python3
"""Build the nodes' firmware and lay it out as the bundle a release carries.

    python scripts/build_node_firmware.py              # every node, every chip in NODES
    python scripts/build_node_firmware.py esp32s3      # one chip, for every node that has it
    python scripts/build_node_firmware.py --node box-node
    python scripts/build_node_firmware.py --no-build   # bundle what is already built

Writes `app/firmware_bundle/<node>/<chip>/` with `bootloader.bin`,
`partitions.bin`, `boot_app0.bin`, `firmware.bin` and `manifest.json`, as
`docs/node-protocol.md` (section 5) describes and
`app/services/node_firmware.py` reads. The directory is not in git: run this
before freezing the desktop server or building the Docker image, or leave it
out and that build simply has no firmware to offer.

Nothing here is a guess about where an image goes. The offsets of the
bootloader, the partition table and `boot_app0.bin` are the ones PlatformIO
itself would flash them at (`pio project metadata`, `extra.flash_images`);
the app's is read out of the partition table that was built; the flash
size, mode and frequency are read out of the bootloader that was built.

PlatformIO is the project's own: `firmware/.venv/bin/pio` with its
toolchains in `firmware/.pio-core`, never `~/.platformio` (see
`firmware/counter-node/platformio.ini` for why). Nothing here opens a
serial port or uploads anything.
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORE_DIR = ROOT / "firmware" / ".pio-core"
#: Each node (its project is `firmware/<node>/`), and the chips a bundle is
#: made for (as the node says it in `hello`, and as esptool's chip-id comes
#: out normalised) -> the PlatformIO environment that builds it.
NODES = {
    "counter-node": {
        "esp32s3": "esp32s3",
        "esp32c5": "xiao_esp32c5",
        "esp32c6": "esp32c6",
        # The same C6 with the I2C PN532 board in place of the Grove NFC.
        # Not a chip esptool knows: a variant, picked over Wi-Fi for a node
        # that says its reader is on I2C (nodes.firmware_chip), and never
        # for a board on USB, whose chip-id is plain esp32c6.
        "esp32c6_i2c": "esp32c6_i2c",
    },
    "box-node": {
        "esp32s3": "xiao_esp32s3",
    },
}
CHIPS = sorted({chip for chips in NODES.values() for chip in chips})
#: Where the firmware says its own version, inside the project.
VERSION_IN = Path("include") / "config.h"
#: The four images a bundle is, by the name each has in the build.
IMAGES = ("bootloader.bin", "partitions.bin", "boot_app0.bin", "firmware.bin")
#: The node's stored networks and token. No image may be written here.
NVS_START, NVS_END = 0x9000, 0xE000


class BuildError(Exception):
    pass


def default_pio() -> Path:
    bin_dir = "Scripts" if os.name == "nt" else "bin"
    return ROOT / "firmware" / ".venv" / bin_dir / ("pio.exe" if os.name == "nt" else "pio")


def firmware_version(text: str) -> str:
    found = re.search(r'^\s*#define\s+FW_VERSION\s+"(\d+(?:\.\d+){1,3})"', text, re.MULTILINE)
    if not found:
        raise BuildError(f"no FW_VERSION in {VERSION_IN}")
    return found.group(1)


def environments(ini: Path) -> list[str]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read(ini, encoding="utf-8")
    return [s[4:] for s in parser.sections() if s.startswith("env:")]


def app_offset(table: bytes) -> tuple[int, int]:
    """Where the app goes and how much room it has, from a built partition
    table: the factory partition if there is one, else `ota_0`."""
    apps: dict[int, tuple[int, int]] = {}
    for at in range(0, len(table) - 31, 32):
        magic, kind, subtype, offset, size = struct.unpack_from("<HBBII", table, at)
        if magic != 0x50AA:
            break
        if kind == 0x00:
            apps[subtype] = (offset, size)
    for subtype in (0x00, 0x10):
        if subtype in apps:
            return apps[subtype]
    raise BuildError("the partition table has no factory or ota_0 partition")


def flash_settings(said: str) -> dict[str, str]:
    """Flash size, mode and frequency out of what `esptool image-info` says
    about a bootloader."""
    out = {}
    for key, label, pattern in (("flash_size", "Flash size", r"\d+MB"),
                                ("flash_freq", "Flash freq", r"\d+m"),
                                ("flash_mode", "Flash mode", r"[A-Za-z]+")):
        found = re.search(rf"^{label}:\s*({pattern})\s*$", said, re.MULTILINE)
        if not found:
            raise BuildError(f"esptool image-info did not say the {label.lower()}")
        out[key] = found.group(1).lower() if key == "flash_mode" else found.group(1)
    return out


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(command: list[str], project: Path, **kwargs) -> subprocess.CompletedProcess:
    env = dict(os.environ, PLATFORMIO_CORE_DIR=str(CORE_DIR))
    return subprocess.run(command, cwd=project, env=env, **kwargs)


def bundle_chip(node: str, chip: str, env: str, pio: Path, project: Path, out: Path, version: str,
                build: bool) -> Path:
    if build:
        print(f"==> building {node} for {chip} ({env})", flush=True)
        if run([str(pio), "run", "-e", env], project).returncode != 0:
            raise BuildError(f"the build for {env} failed")
    with tempfile.TemporaryDirectory() as tmp:
        meta_path = Path(tmp) / "metadata.json"
        done = run([str(pio), "project", "metadata", "-e", env, "--json-output-path", str(meta_path)],
                   project, capture_output=True, text=True)
        if done.returncode != 0 or not meta_path.is_file():
            raise BuildError(f"pio project metadata failed for {env}:\n{done.stdout}{done.stderr}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))[env]
    placed: dict[str, tuple[int, Path]] = {}
    for image in (meta.get("extra") or {}).get("flash_images") or []:
        path = Path(image["path"])
        placed[path.name] = (int(image["offset"], 16), path)
    app = Path(meta["prog_path"]).with_suffix(".bin")
    for name in IMAGES[:3]:
        if name not in placed:
            raise BuildError(f"{env}: PlatformIO lists no {name} among its flash images "
                             f"(it lists: {', '.join(sorted(placed)) or 'none'})")
    if set(placed) - set(IMAGES):
        raise BuildError(f"{env}: unexpected flash images: {', '.join(sorted(set(placed) - set(IMAGES)))}")
    for _, path in [*placed.values(), (0, app)]:
        if not path.is_file():
            raise BuildError(f"{path} is not there: build first (run without --no-build)")
    offset, room = app_offset(placed["partitions.bin"][1].read_bytes())
    if app.stat().st_size > room:
        raise BuildError(f"{env}: the app is {app.stat().st_size} bytes and its partition holds {room}")
    placed["firmware.bin"] = (offset, app)

    python = pio.parent / ("python.exe" if os.name == "nt" else "python")
    done = subprocess.run(
        [str(python if python.is_file() else sys.executable), "-m", "esptool",
         "--chip", chip.split("_", 1)[0], "image-info", str(placed["bootloader.bin"][1])],
        capture_output=True, text=True,
    )
    if done.returncode != 0:
        raise BuildError(f"esptool image-info failed for {env}'s bootloader:\n{done.stdout}{done.stderr}")
    settings = flash_settings(done.stdout)

    files = []
    for name in sorted(IMAGES, key=lambda n: placed[n][0]):
        at, path = placed[name]
        size = path.stat().st_size
        if at < NVS_END and at + size > NVS_START:
            raise BuildError(f"{env}: {name} at {at:#x} would be written over the NVS partition")
        files.append({"name": name, "offset": f"{at:#x}", "sha256": sha256(path), "size": size})
    manifest = {
        "node": node, "chip": chip, "version": version, **settings,
        "files": files,
        "app": {k: v for f in files if f["name"] == "firmware.bin"
                for k, v in f.items() if k != "offset"},
    }

    target = out / node / chip
    fresh = target.with_name(chip + ".new")
    shutil.rmtree(fresh, ignore_errors=True)
    fresh.mkdir(parents=True)
    for name in IMAGES:
        shutil.copyfile(placed[name][1], fresh / name)
    (fresh / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n", encoding="utf-8")
    shutil.rmtree(target, ignore_errors=True)
    fresh.rename(target)
    print(f"    {target}: {version}, {settings['flash_size']} {settings['flash_mode']} "
          f"{settings['flash_freq']}, " + ", ".join(f"{f['name']}@{f['offset']}" for f in files), flush=True)
    return target


def check(target: Path, node: str, chip: str) -> None:
    """Read the bundle back the way the app will."""
    sys.path.insert(0, str(ROOT))
    from app.services import node_firmware

    node_firmware.read_manifest(target, node, chip)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("chips", nargs="*", metavar="chip", help=f"which chips (default: {', '.join(CHIPS)})")
    ap.add_argument("--pio", type=Path, default=default_pio(), help="the project's own PlatformIO")
    ap.add_argument("--out", type=Path, default=ROOT / "app" / "firmware_bundle",
                    help="where the bundle goes")
    ap.add_argument("--node", action="append", choices=sorted(NODES),
                    help="which node (default: every one); may be given twice")
    ap.add_argument("--no-build", action="store_true", help="bundle what is already built")
    args = ap.parse_args()
    try:
        unknown = [c for c in args.chips if c not in CHIPS]
        if unknown:
            raise BuildError(f"no such chip: {', '.join(unknown)} (known: {', '.join(CHIPS)})")
        if not args.pio.is_file():
            raise BuildError(f"{args.pio} is not there. Make it:\n"
                             "  python3 -m venv firmware/.venv && "
                             "firmware/.venv/bin/pip install platformio esptool")
        plan = []
        for node in args.node or NODES:
            project = ROOT / "firmware" / node
            wanted = {c: e for c, e in NODES[node].items() if not args.chips or c in args.chips}
            have = environments(project / "platformio.ini")
            missing = [f"{env} (for {chip})" for chip, env in wanted.items() if env not in have]
            if missing:
                raise BuildError(f"{project / 'platformio.ini'} has no environment "
                                 f"{', '.join(missing)}. It has: {', '.join(have)}. "
                                 "Nothing was built.")
            version = firmware_version((project / VERSION_IN).read_text(encoding="utf-8"))
            plan += [(node, chip, env, project, version) for chip, env in wanted.items()]
        for node, chip, env, project, version in plan:
            check(bundle_chip(node, chip, env, args.pio, project, args.out.resolve(), version,
                              not args.no_build), node, chip)
    except (BuildError, ValueError, OSError) as exc:
        print(f"build_node_firmware: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
