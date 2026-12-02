"""Putting firmware on a node: whole, with esptool, or over its own USB line.

Two ways, both in `docs/node-protocol.md`, section 5:

- `ota_usb` hands a running node the app image in pieces (`ota_begin`,
  `ota_chunk`, `ota_end`). The node writes its spare slot, checks the
  SHA-256 of what it wrote, and only then switches. Nothing here can leave a
  node that does not start. A node that says how many pieces it can have on
  their way at once (`window`) is sent them back to back; one that does not,
  or a fast update that has stumbled once, gets one piece at a time, slowly.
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
import importlib.util
import logging
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

from app.services import node_firmware, node_serial
from app.services.node_firmware import Bundle
from app.services.node_serial import Link, NodeTimeout

Progress = Callable[[float, str], None]

log = logging.getLogger(__name__)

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
#: The most pieces ever sent ahead of their answers, whatever a node says.
MAX_WINDOW = 8
#: How long a node has to begin (it erases its spare slot first), how long
#: the pieces may go without one more being answered, and how long it is
#: listened to for answers still on their way when the sending slows down.
BEGIN_S, PIECE_S, QUIET_S = 60.0, 10.0, 1.0

_CONNECTED = re.compile(r"Connected to (ESP[0-9A-Za-z-]+) on ")
_CHIP_TYPE = re.compile(r"^Chip type:\s+(ESP[0-9A-Za-z-]+)", re.MULTILINE)
_WRITING = re.compile(r"Writing at (0x[0-9a-fA-F]+)")
_FATAL = re.compile(r"A fatal error occurred: (.+)")


class FlashError(Exception):
    """The firmware did not go on. The message is for the person watching."""


#: Said when there is no esptool to run. A node that already runs Zakvaska's
#: firmware does not need it: its updates go over its own line (`ota_usb`).
NO_ESPTOOL = ("This install of Zakvaska cannot put firmware on a blank board: "
              "esptool, the program that writes it, is not here.")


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


def frozen_esptool() -> Path:
    """Where the desktop app keeps esptool: a program of its own, in its own
    folder beside the server's (`desktop/esptool-tool.spec`).

        <resources>/server/zakvaska-server  ->  <resources>/esptool/esptool
    """
    name = "esptool.exe" if sys.platform == "win32" else "esptool"
    return Path(sys.executable).resolve().parent.parent / "esptool" / name


def esptool_command() -> list[str]:
    """How to start esptool, which is always somebody else's program and
    never part of this one (it is GPL; see THIRD-PARTY-NOTICES.md). The
    frozen desktop server has it beside it as a separate executable; from
    source and in Docker it is `python -m esptool` out of Python's packages.
    Raises FlashError on an install that has neither."""
    if getattr(sys, "frozen", False):
        tool = frozen_esptool()
        if not tool.is_file():
            raise FlashError(NO_ESPTOOL)
        return [str(tool)]
    try:
        there = importlib.util.find_spec("esptool") is not None  # looks, does not load
    except (ImportError, ValueError):
        there = False
    if not there:
        raise FlashError(NO_ESPTOOL)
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

    esptool_command()  # an install with no esptool says so, before the port is taken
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


def _whole(value: object) -> int | None:
    """A whole number as JSON has it, or None. `true` is not a number."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def ota_usb(link: Link, bundle: Bundle, progress: Progress) -> None:
    """Send the bundle's app image to a running node.

    **Fast**, when the node gave a `window`: up to that many pieces are on
    their way at once, each line written whole with no pauses, and the
    answers are matched to the pieces by number. A piece the node did not
    get shows as `order` with the piece it wants, and the sending goes back
    to there. **Slow**, when it gave none (firmware 0.5.0), and for the rest
    of the update after anything goes wrong on the fast way (ten seconds
    with nothing answered, a write that fails, a damaged line): one piece at
    a time, in 128-byte parts 10 ms apart, which is slow and known to work.
    """
    try:
        image = bundle.app_path.read_bytes()
    except OSError as exc:
        raise FlashError("the firmware bundle could not be read") from exc
    if len(image) != bundle.app_size:
        raise FlashError("the firmware bundle has changed on disk")
    progress(0.0, "Asking the node to take an update")
    # Beginning erases the spare slot, which takes a few seconds; a node
    # answers when that is done.
    began = _ask(link, {"cmd": "ota_begin", "size": bundle.app_size,
                        "sha256": bundle.app_sha256}, timeout=BEGIN_S, step="the start")
    if began.get("ok") is not True:
        raise _refused("the start", began)
    piece = _whole(began.get("chunk"))
    if piece is None or not MIN_PIECE <= piece <= MAX_PIECE:
        raise FlashError("The node asked for pieces of a size that makes no sense.")
    count = (len(image) + piece - 1) // piece
    # No window, or one that makes no sense: the slow way, which needs none.
    window = _whole(began.get("window")) or 0
    fast = 1 <= window <= MAX_WINDOW

    # `base` is the first piece not yet answered, `sent` the first not yet
    # sent: what lies between is on its way. `stale` counts the answers
    # still to come for pieces sent before the last going back.
    base = sent = shown = tries = stale = 0
    started = link.clock()
    late = started + PIECE_S
    log.info("update over USB: %d pieces of %d bytes, %s", count, piece,
             f"{window} at a time" if fast else "one at a time (the node gave no window)")

    def gone() -> FlashError:
        return FlashError("The node's port went away in the middle of the update.")

    def answered(upto: int) -> None:
        """Every piece below `upto` is written: the node answers in order
        and writes nothing out of turn, so one answer speaks for those
        before it."""
        nonlocal base, shown, tries, stale, late
        base, tries, stale = upto, 0, 0
        late = link.clock() + PIECE_S
        if base > shown:
            shown = base
            progress(0.02 + 0.93 * base / count, "Sending the firmware")

    def slow_down(why: str) -> None:
        """From here on, one piece at a time. First end any line a failed
        write left half said, and hear out the answers already on their way."""
        nonlocal fast, sent, tries, stale, late
        log.warning("update over USB: %s at piece %d of %d, going on one piece at a time",
                    why, base + 1, count)
        fast, tries, stale = False, 0, 0
        try:
            link.end_line()
        except node_serial.PortBusy as exc:
            raise gone() from exc
        for _ in range(window + 2):
            reply = link.hear("ota_chunk", QUIET_S)
            if reply is None:
                break
            i = _whole(reply.get("i"))
            if reply.get("ok") is True and i is not None and base <= i < sent:
                answered(i + 1)
        sent = base
        late = link.clock() + PIECE_S

    while base < count:
        try:
            while sent < count and sent - base < (window if fast else 1):
                if sent == base:
                    late = link.clock() + PIECE_S
                body = base64.b64encode(image[sent * piece:(sent + 1) * piece]).decode("ascii")
                link.send({"cmd": "ota_chunk", "i": sent, "b64": body}, fast=fast)
                sent += 1
        except node_serial.PortBusy as exc:
            if not fast:
                raise gone() from exc
            slow_down("a write failed")
            continue
        reply = link.hear("ota_chunk", max(0.0, late - link.clock()))
        if reply is None:
            # A piece or its answer was lost and nothing came after it.
            if fast:
                slow_down("nothing was answered")
                continue
            tries += 1
            if tries >= PIECE_TRIES:
                raise FlashError("The node stopped answering in the middle of the update.")
            sent = base  # again: if the node did write it, it says which one it wants
            continue
        if reply.get("ok") is True:
            i = _whole(reply.get("i"))
            if i is not None and base <= i < sent:
                answered(i + 1)
            continue  # or the answer to an earlier sending, which says nothing new
        step = f"piece {base + 1} of {count}"
        want = _whole(reply.get("want"))
        if reply.get("error") == "order" and want is not None and 0 <= want <= count:
            if stale and want == base:
                stale -= 1  # a piece sent before the going back: already dealt with
                continue
            tries += 1
            if tries >= PIECE_TRIES:
                if not fast:
                    raise _refused(step, reply)
                slow_down("the pieces kept arriving out of turn")
                continue
            # The pieces sent after the lost one each say this once more;
            # this answer was the first of them.
            stale = max(0, sent - want - 2) if fast else 0
            base = sent = want
            late = link.clock() + PIECE_S
            continue
        if fast and reply.get("error") == "bad_request":
            slow_down("a line arrived damaged")  # this port is not to be hurried
            continue
        raise _refused(step, reply)

    log.info("update over USB: the pieces took %.1f s%s", link.clock() - started,
             "" if fast else ", some or all of them one at a time")
    progress(0.96, "The node is checking what it wrote")
    ended = _ask(link, {"cmd": "ota_end"}, timeout=30.0, step="the check")
    if ended.get("ok") is not True:
        raise _refused("the check", ended)
    progress(1.0, "Sent. The node is restarting into it")
