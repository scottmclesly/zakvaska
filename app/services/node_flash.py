"""Putting firmware on a node: whole, with esptool, or over its own USB line.

Two ways, both in `docs/node-protocol.md`, section 5:

- `ota_usb` hands a running node the app image in pieces (`ota_begin`,
  `ota_chunk`, `ota_end`). The node writes its spare slot, checks the
  SHA-256 of what it wrote, and only then switches. Nothing here can leave a
  node that does not start.
- `flash_full` is for a blank or unknown board: esptool writes the four
  images at their offsets. It asks the chip what it is first and writes
  nothing to a chip the bundle was not built for.

**esptool is run as a program, never imported.** It is a separate process
with a short list of arguments, so a hang can be stopped, a crash is its
own, and what is asked of it can be read off one line. `check_args` is the
guard on that line: two commands (`chip-id`, `write-flash`) and seven
options, and nothing else gets through. No erase, no eFuse, no encryption,
no `--force`. `write-flash` erases only the sectors it is about to write,
and no image may reach into the NVS partition, so the networks and the
token a node has stored outlast every update.

Tests replace `run_esptool`; nothing in the suite runs it at a port.
"""

from __future__ import annotations

import base64
import re
import subprocess
import sys
import threading
from collections.abc import Callable

from app.services import node_firmware, node_serial
from app.services.node_firmware import Bundle
from app.services.node_serial import Link, NodeTimeout

Progress = Callable[[float, str], None]

#: What esptool may be asked to do, and with which options.
COMMANDS = ("chip-id", "write-flash")
OPTIONS = ("--chip", "--port", "--before", "--after",
           "--flash-mode", "--flash-freq", "--flash-size")
#: Said by name so the refusal does not rest on counting alone. Each of these
#: is an esptool command that destroys something or cannot be undone.
NEVER = ("erase-flash", "erase-region", "write-mem", "write-flash-status",
         "load-ram", "run", "merge-bin", "elf2image", "read-flash")
#: How long the bridge is kept off the port, and how long esptool is given.
CHIP_ID_S, WRITE_S = 30.0, 300.0
#: The node says how big a piece it takes; these are the sizes believed.
MIN_PIECE, MAX_PIECE = 256, 5000
#: A piece is asked again this many times before the update is given up.
PIECE_TRIES = 4

_CONNECTED = re.compile(r"Connected to (ESP[0-9A-Za-z-]+) on ")
_CHIP_TYPE = re.compile(r"^Chip type:\s+(ESP[0-9A-Za-z-]+)", re.MULTILINE)
_WRITING = re.compile(r"Writing at (0x[0-9a-fA-F]+)")
_FATAL = re.compile(r"A fatal error occurred: (.+)")


class FlashError(Exception):
    """The firmware did not go on. The message is for the person watching."""


def check_args(args: list[str]) -> None:
    """Refuse anything but the two commands and the options they need.

    esptool also reads any argument that starts with `@` as a file of more
    arguments, which would walk straight past this, so there are none."""
    if not all(isinstance(a, str) and a for a in args):
        raise FlashError("esptool was given something that is not an argument")
    if any(a.startswith("@") for a in args):
        raise FlashError("esptool arguments may not start with @")
    if any(a.startswith("-") and a not in OPTIONS for a in args):
        raise FlashError("esptool was asked for an option that is not allowed")
    if sum(a in COMMANDS for a in args) != 1 or any(a in NEVER for a in args):
        raise FlashError("esptool was asked for a command that is not allowed")


def esptool_command() -> list[str]:
    """How to start esptool. The frozen desktop server has no Python to run
    a module with, so it starts itself again as esptool (`desktop/server.py`)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--esptool"]
    return [sys.executable, "-m", "esptool"]


def run_esptool(args: list[str], on_line: Callable[[str], None] | None = None,
                timeout: float = WRITE_S) -> tuple[int, str]:
    """Run esptool to the end and return its exit code and what it said.
    Raises FlashError if it cannot be started or has to be stopped."""
    check_args(args)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(  # noqa: S603 - a fixed program and checked arguments
            esptool_command() + args,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", creationflags=flags,
            env=_plain_env(),
        )
    except OSError as exc:
        raise FlashError(f"esptool could not be started: {exc}") from exc
    stopped = threading.Event()

    def stop() -> None:
        stopped.set()
        proc.kill()

    timer = threading.Timer(timeout, stop)
    timer.daemon = True
    timer.start()
    said: list[str] = []
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            said.append(line)
            if on_line is not None:
                on_line(line)
        code = proc.wait()
    finally:
        timer.cancel()
        if proc.poll() is None:
            proc.kill()
    if stopped.is_set():
        raise FlashError(f"esptool did not finish in {timeout:g} s and was stopped")
    return code, "".join(said)


def _plain_env() -> dict[str, str]:
    import os

    env = dict(os.environ)
    # One plain line per update, as it happens: this is read by a program.
    env.update(NO_COLOR="1", PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    return env


def normalise(chip: str) -> str:
    """esptool's name for a chip as the bundle spells it: ESP32-C5 -> esp32c5."""
    return chip.strip().lower().replace("-", "")


def _detect(port: str) -> str | None:
    try:
        code, said = run_esptool(
            ["--port", port, "--before", "default-reset", "--after", "hard-reset", "chip-id"],
            timeout=CHIP_ID_S,
        )
    except FlashError:
        return None
    found = _CONNECTED.search(said) or _CHIP_TYPE.search(said)
    return normalise(found.group(1)) if code == 0 and found else None


def chip_of(port: str) -> str | None:
    """What chip is on this port ("esp32s3", "esp32c5"), or None if nothing
    there answers as an Espressif chip. This restarts the board: esptool
    puts it in its loader to ask, and back into its program afterwards."""
    with node_serial.released(port, CHIP_ID_S + 10.0):
        return _detect(port)


def flash_full(port: str, bundle: Bundle, progress: Progress) -> None:
    """Write the whole bundle to the board on `port`."""
    images: list[tuple[int, int, str]] = []
    for offset, path in bundle.flash_args:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise FlashError(f"{path.name} is missing from the firmware bundle") from exc
        if node_firmware.touches_nvs(offset, size):
            raise FlashError(f"{path.name} would write over the node's stored networks")
        images.append((offset, size, str(path)))
    if not images:
        raise FlashError("the firmware bundle is empty")
    total = sum(size for _, size, _ in images)

    def on_line(line: str) -> None:
        found = _WRITING.search(line)
        if not found:
            return
        at, done = int(found.group(1), 16), 0
        for offset, size, _ in images:
            if offset <= at <= offset + size:
                progress(0.1 + 0.85 * (done + at - offset) / total, "Writing the firmware")
                return
            done += size

    with node_serial.released(port, CHIP_ID_S + WRITE_S + 20.0):
        progress(0.0, "Asking the board what it is")
        chip = _detect(port)
        if chip is None:
            raise FlashError("Nothing on this port answered as an Espressif board.")
        if chip != bundle.chip:
            raise FlashError(f"This board is an {chip}; the firmware is for an {bundle.chip}. "
                             "Nothing was written.")
        progress(0.1, "Writing the firmware")
        args = ["--chip", bundle.chip, "--port", port,
                "--before", "default-reset", "--after", "hard-reset",
                "write-flash",
                "--flash-mode", bundle.flash_mode,
                "--flash-freq", bundle.flash_freq,
                "--flash-size", bundle.flash_size]
        for offset, _, path in images:
            args += [f"{offset:#x}", path]
        code, said = run_esptool(args, on_line, timeout=WRITE_S)
        if code != 0:
            why = _FATAL.search(said)
            raise FlashError("esptool could not write the firmware"
                             + (f": {why.group(1).strip()}" if why else "."))
    progress(1.0, "Written. The node is restarting")


def _ask(link: Link, cmd: dict, timeout: float, step: str) -> dict:
    try:
        return link.ask(cmd, timeout=timeout)
    except (NodeTimeout, node_serial.PortBusy) as exc:
        raise FlashError(f"The node stopped answering at {step}.") from exc


#: What the node's refusals mean, in words.
_WHY = {
    "too_big": "the firmware is too big for the node's spare slot",
    "busy": "the node is busy with another update",
    "no_ota": "this node's flash has no spare slot; it needs a full flash",
    "write": "the node could not write to its flash",
    "sha256": "what the node wrote did not match the firmware; it keeps running the old one",
    "order": "the node and the app lost count of the pieces",
}


def _refused(step: str, reply: dict) -> FlashError:
    error = reply.get("error")
    error = error if isinstance(error, str) else "no reason given"
    return FlashError(f"The update stopped at {step}: {_WHY.get(error, error)}.")


def ota_usb(link: Link, bundle: Bundle, progress: Progress) -> None:
    """Send the bundle's app image to a running node, piece by piece."""
    try:
        image = bundle.app_path.read_bytes()
    except OSError as exc:
        raise FlashError("the firmware bundle could not be read") from exc
    if len(image) != bundle.app_size:
        raise FlashError("the firmware bundle has changed on disk")
    progress(0.0, "Asking the node to take an update")
    # Beginning erases the spare slot, which takes a few seconds.
    began = _ask(link, {"cmd": "ota_begin", "size": bundle.app_size,
                        "sha256": bundle.app_sha256}, timeout=30.0, step="the start")
    if began.get("ok") is not True:
        raise _refused("the start", began)
    piece = began.get("chunk")
    if isinstance(piece, bool) or not isinstance(piece, int) or not MIN_PIECE <= piece <= MAX_PIECE:
        raise FlashError("The node asked for pieces of a size that makes no sense.")
    count = (len(image) + piece - 1) // piece

    i, tries = 0, 0
    while i < count:
        body = base64.b64encode(image[i * piece:(i + 1) * piece]).decode("ascii")
        try:
            reply = link.ask({"cmd": "ota_chunk", "i": i, "b64": body}, timeout=10.0)
        except node_serial.PortBusy as exc:
            raise FlashError("The node's port went away in the middle of the update.") from exc
        except NodeTimeout as exc:
            # The piece or its answer was lost. Send it again: if the node
            # did write it, it says which one it wants instead.
            tries += 1
            if tries >= PIECE_TRIES:
                raise FlashError("The node stopped answering in the middle of the update.") from exc
            continue
        if reply.get("ok") is True and reply.get("i") == i:
            i, tries = i + 1, 0
            progress(0.02 + 0.93 * i / count, "Sending the firmware")
            continue
        tries += 1
        want = reply.get("want")
        in_turn = (reply.get("error") == "order" and isinstance(want, int)
                   and not isinstance(want, bool) and 0 <= want <= count)
        if tries >= PIECE_TRIES:
            raise _refused(f"piece {i + 1} of {count}", reply)
        if reply.get("ok") is True:
            continue  # the answer to an earlier sending of another piece: ask again
        if not in_turn:
            raise _refused(f"piece {i + 1} of {count}", reply)
        i = want

    progress(0.96, "The node is checking what it wrote")
    ended = _ask(link, {"cmd": "ota_end"}, timeout=30.0, step="the check")
    if ended.get("ok") is not True:
        raise _refused("the check", ended)
    progress(1.0, "Sent. The node is restarting into it")
