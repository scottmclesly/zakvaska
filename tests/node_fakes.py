"""A node on a serial port that is not there: for the node tests."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class FakePort:
    """A port whose other end is `answer(line) -> list of lines to say`.

    `read` hands back what is waiting in pieces of `piece` bytes, and when
    nothing is waiting it lets a read timeout's worth of time go by."""

    def __init__(self, clock: Clock, answer=None, piece: int = 4096) -> None:
        self.clock, self.answer, self.piece = clock, answer, piece
        self.incoming = b""
        self.written = b""
        self.lines: list[str] = []
        self.writes: list[int] = []              # how much each write carried
        self.fail_writes: set[int] = set()       # these writes (counted from 0) fail, once each
        self.closed = False
        self._partial = b""

    def say(self, *lines: str) -> None:
        self.incoming += b"".join(line.encode() + b"\n" for line in lines)

    def read(self, n: int) -> bytes:
        if not self.incoming:
            self.clock.sleep(0.1)
            return b""
        take = min(n, self.piece)
        out, self.incoming = self.incoming[:take], self.incoming[take:]
        return out

    def write(self, data: bytes) -> int:
        nth = len(self.writes)
        self.writes.append(len(data))
        if nth in self.fail_writes:
            # Half of it left before the port stopped taking any.
            self._partial += data[:len(data) // 2]
            raise OSError("write timeout")
        self.written += data
        self._partial += data
        while b"\n" in self._partial:
            raw, self._partial = self._partial.split(b"\n", 1)
            line = raw.decode()
            self.lines.append(line)
            if self.answer is not None:
                self.say(*self.answer(line))
        return len(data)

    def close(self) -> None:
        self.closed = True


class OtaNode:
    """The firmware's side of an update over USB, as the contract has it.
    `window=None` is firmware 0.5.0, which says none and is sent one piece
    at a time. It answers every piece in the order it came, and writes
    nothing out of turn."""

    def __init__(self, chunk: int = 3072, noise: bool = True, window: object = None) -> None:
        self.chunk, self.noise, self.window = chunk, noise, window
        self.size = 0
        self.sha = ""
        self.got = b""
        self.next = 0
        self.switched = False
        self.refuse_begin: str | None = None
        self.drop_reply_to: set[int] = set()     # write the piece, say nothing, once
        self.corrupt: set[int] = set()           # write the piece wrongly
        self.lose: set[int] = set()              # the piece never arrives, once: nothing is said
        self.damage: set[int] = set()            # the piece arrives damaged, once: bad_request
        self.seen: list[int] = []

    def __call__(self, line: str) -> list[str]:
        try:
            cmd = json.loads(line)
        except ValueError:
            return []                            # half a line: not a command, nothing said
        out = ['{"type":"live","g":12.0,"stable":false,"ts":1}'] if self.noise else []
        name = cmd["cmd"]
        if name == "ota_begin":
            if self.refuse_begin:
                return out + [json.dumps({"re": name, "ok": False, "error": self.refuse_begin})]
            self.size, self.sha, self.got, self.next = cmd["size"], cmd["sha256"], b"", 0
            begun = {"re": name, "ok": True, "chunk": self.chunk}
            if self.window is not None:
                begun["window"] = self.window
            return out + [json.dumps(begun)]
        if name == "ota_chunk":
            i = cmd["i"]
            if i in self.lose:
                self.lose.discard(i)
                return out
            self.seen.append(i)
            if i in self.damage:
                self.damage.discard(i)
                return out + [json.dumps({"re": name, "ok": False, "error": "bad_request"})]
            if i != self.next:
                return out + [json.dumps({"re": name, "ok": False, "error": "order", "want": self.next})]
            data = base64.b64decode(cmd["b64"], validate=True)
            if i in self.corrupt:
                data = bytes(len(data))
            self.got += data
            self.next += 1
            if i in self.drop_reply_to:
                self.drop_reply_to.discard(i)
                return out
            return out + [json.dumps({"re": name, "ok": True, "i": i})]
        if name == "ota_end":
            if len(self.got) != self.size or hashlib.sha256(self.got).hexdigest() != self.sha:
                return out + [json.dumps({"re": name, "ok": False, "error": "sha256"})]
            self.switched = True
            return out + [json.dumps({"re": name, "ok": True})]
        return out + [json.dumps({"re": name, "ok": False, "error": "unknown"})]


def make_bundle(root: Path, node: str = "counter-node", chip: str = "esp32s3",
                version: str = "0.5.0", app_bytes: bytes | None = None,
                bootloader_at: int = 0x0) -> Path:
    """Write a bundle directory the way the build script does."""
    directory = root / node / chip
    directory.mkdir(parents=True)
    contents = {
        "bootloader.bin": (bootloader_at, b"\xe9" + bytes(range(256)) * 20),
        "partitions.bin": (0x8000, b"\xaa\x50" + b"\x01" * 3070),
        "boot_app0.bin": (0xE000, b"\xff" * 0x2000),
        "firmware.bin": (0x10000, app_bytes if app_bytes is not None else bytes(range(256)) * 40 + b"tail"),
    }
    files = []
    for name, (offset, data) in contents.items():
        (directory / name).write_bytes(data)
        files.append({"name": name, "offset": f"{offset:#x}",
                      "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)})
    manifest = {
        "node": node, "chip": chip, "version": version,
        "flash_size": "4MB", "flash_mode": "dio", "flash_freq": "80m",
        "files": files,
        "app": {k: v for k, v in files[-1].items() if k != "offset"},
    }
    (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return directory
