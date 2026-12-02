#!/usr/bin/env python3
"""
bridge.py - forward the counter node's events from USB serial to Zakvaska.

The counter node (firmware/counter-node) prints one JSON object per line.
This reads them and POSTs each settled weight and tare to /api/sensors/scale,
which keeps them. The live weight (five lines a second) and the node's own
state go to /api/sensors/scale/live, which keeps nothing: it is what the
feeding station's gauge follows. A jar's NFC tag arriving on the reader, or
leaving it, goes to /api/sensors/tag the same way. That request's answer can carry a command
for the scale ("tare"), which is written back down the serial port.

    python bridge.py                       # find the board, post to http://127.0.0.1:8420
    python bridge.py --url http://pi.local:8420
    python bridge.py --port /dev/cu.usbmodem2101
    python bridge.py --dry-run             # print what would be posted

It keeps going through an unplugged board, a sleeping scale and a Zakvaska that
is not running: events that could not be delivered wait in memory (the newest
500) and go out, in order, when the server is back. Live readings are never
held: one that could not be delivered is already out of date.

The board is found by its USB id. Every ESP32-C3, C6 and S3 with native USB has
the same id, so with several plugged in each is asked who it is: a node says
its name when its port is opened ("counter-node", "box-node"), and --node says
which one this bridge is for.

    python bridge.py --node box-node       # the proofing box, when it has no Wi-Fi

The box node normally posts to Zakvaska itself, over Wi-Fi. Plugged in instead,
its readings and its photographs (sent as numbered pieces and checked on
arrival) are forwarded here the same way.

The port is this bridge's alone while it has it (it is opened exclusively),
and it can be asked for: every two seconds the bridge tells Zakvaska which
port it is on (POST /api/nodes/bridge), and when the answer is
{"release": seconds} it closes the port for that long, so Zakvaska can talk
to the node itself (pairing, an update), then opens it again. A node that
delivers over Wi-Fi stops printing its events here, so nothing arrives twice.
"""
from __future__ import annotations

import argparse
import base64
import collections
import json
import re
import sys
import time
import urllib.error
import urllib.request
import zlib

ESPRESSIF_VID, USB_JTAG_SERIAL_PID = 0x303A, 0x1001
FORWARDED = ("weight", "tare")


def candidates(ports=None) -> list[str]:
    """The serial ports of the attached Espressif boards."""
    if ports is None:
        from serial.tools import list_ports
        ports = list_ports.comports()
    ours = sorted(p.device for p in ports if (p.vid, p.pid) == (ESPRESSIF_VID, USB_JTAG_SERIAL_PID))
    # macOS lists each port twice; the cu. one does not wait for a carrier.
    callout = [d for d in ours if "/cu." in d]
    return callout or ours


def node_name(line: str) -> str | None:
    """Who a board says it is, from one of its lines, or None."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    name = obj.get("node") if isinstance(obj, dict) else None
    return name if isinstance(name, str) and name else None


def ask_name(port: str, seconds: float = 6.0) -> str | None:
    """Open a port and wait for the board to say its name. Opening the port
    restarts the board, and a node's first line says who it is."""
    import serial
    ser = serial.Serial()
    ser.port, ser.baudrate, ser.timeout = port, 115200, 0.5
    ser.exclusive = True  # a port someone else has is not ours to read
    ser.dtr = ser.rts = False
    try:
        ser.open()
    except Exception:  # noqa: BLE001 - busy, or gone: not ours to read
        return None
    try:
        buf, end = b"", time.monotonic() + seconds
        while time.monotonic() < end:
            buf += ser.read(256)
            *lines, buf = buf.split(b"\n")
            for raw in lines:
                name = node_name(raw.decode("utf-8", "replace"))
                if name:
                    return name
        return None
    finally:
        ser.close()


def find_port(ports=None, node: str | None = None, ask=ask_name) -> str | None:
    """The serial port of the board this bridge is for, or None.

    One board attached is taken to be it. With several, each is asked its
    name and the one called `node` is chosen. Raises LookupError when that
    does not settle it: guessing could mean reading the wrong board for hours.
    """
    ours = candidates(ports)
    if len(ours) <= 1:
        return ours[0] if ours else None
    if node is None:
        raise LookupError("several Espressif boards attached: " + ", ".join(ours) + " (choose one with --port)")
    named = [port for port in ours if ask(port) == node]
    if len(named) == 1:
        return named[0]
    raise LookupError(f"{len(ours)} Espressif boards attached and {len(named)} of them say they are "
                      f"{node}: " + ", ".join(ours) + " (choose one with --port)")


def parse_line(line: str, device: str | None = None) -> dict | None:
    """One line from the board -> the event to post, or None for anything else
    (status lines, boot chatter, another firmware's logging, half a line)."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("type") not in FORWARDED:
        return None
    event = {"type": obj["type"]}
    if obj["type"] == "weight":
        g = obj.get("g")
        if isinstance(g, bool) or not isinstance(g, (int, float)):
            return None
        event["g"] = g
        event["stable"] = bool(obj.get("stable", True))
    if isinstance(obj.get("ts"), int) and obj["ts"] >= 0:
        event["ts"] = obj["ts"]
    if device:
        event["device"] = device[:64]
    return event


def live_payload(line: str) -> dict | None:
    """One line from the board -> what to send the live endpoint, or None.

    A `live` line becomes a reading; a `status` line becomes the node's
    state. Neither is an event to keep."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    if obj.get("type") == "live":
        g = obj.get("g")
        if isinstance(g, bool) or not isinstance(g, (int, float)):
            return None
        return {"g": g, "stable": obj.get("stable") is True}
    if obj.get("type") == "status" and isinstance(obj.get("state"), str):
        return {"state": obj["state"]}
    # Whether the scale took a command it was passed, and a food confirmed
    # on the scale itself with its SET key.
    if obj.get("type") == "ack" and isinstance(obj.get("op"), str):
        return {"ack": obj["op"], "ok": obj.get("ok") is True}
    if obj.get("type") == "food" and isinstance(obj.get("name"), str):
        return {"food": obj["name"]}
    return None


def box_payload(line: str) -> dict | None:
    """A reading from the proofing box -> the body for /api/sensors/box."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict) or obj.get("type") != "box":
        return None
    body = {k: obj[k] for k in ("device", "ts", "air_c", "rh", "probes") if k in obj}
    return body if ("air_c" in body or body.get("probes")) else None


class ImageAssembler:
    """Puts a photograph back together from the box node's serial lines.

    `{"type":"image","id":7,"bytes":N,"chunks":K}`, then K
    `{"type":"chunk","id":7,"i":k,"b64":"..."}` in any company (other lines
    come between them), then `{"type":"image_end","id":7,"crc":"..."}`. Only
    a photograph that is all there, the right length, and matches its
    checksum is handed on; anything else is dropped and said."""

    MAX_BYTES = 8 * 1024 * 1024

    def __init__(self, log=print):
        self.log = log
        self.id = None
        self.size = self.count = 0
        self.parts: dict[int, bytes] = {}

    def feed(self, line: str) -> bytes | None:
        """One line. Returns a whole JPEG when this line completes one."""
        line = line.strip()
        if not line.startswith('{"type":"image') and not line.startswith('{"type":"chunk'):
            return None
        try:
            obj = json.loads(line)
        except ValueError:
            return None
        kind = obj.get("type")
        if kind == "image":
            if not all(isinstance(obj.get(k), int) for k in ("id", "bytes", "chunks")):
                return None
            if not 0 < obj["bytes"] <= self.MAX_BYTES:
                self.id = None
                return None
            self.id, self.size, self.count, self.parts = obj["id"], obj["bytes"], obj["chunks"], {}
        elif kind == "chunk" and obj.get("id") == self.id and isinstance(obj.get("i"), int):
            try:
                self.parts[obj["i"]] = base64.b64decode(obj.get("b64", ""), validate=True)
            except (ValueError, TypeError):
                pass  # a damaged piece: the photograph will fail its checks
        elif kind == "image_end" and obj.get("id") == self.id and self.id is not None:
            data = b"".join(self.parts.get(i, b"") for i in range(self.count))
            whole = len(self.parts) == self.count and len(data) == self.size
            sound = whole and f"{zlib.crc32(data) & 0xFFFFFFFF:08x}" == obj.get("crc")
            self.id, self.parts = None, {}
            if sound:
                return data
            self.log("a photograph arrived damaged and was dropped")
        return None


def post_image(url: str, data: bytes, device: str, timeout: float = 20.0) -> None:
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "image/jpeg", "X-Device": device})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
    except urllib.error.HTTPError as e:
        raise ValueError(f"HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise OSError(str(e.reason)) from e


def tag_payload(line: str) -> dict | None:
    """A line about the NFC reader -> what to send the tag endpoint, or None.

    `tag` is a jar's tag on the reader, `tag_gone` is it leaving, and a
    reader that has stopped answering has, as far as anyone knows, nothing
    on it."""
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    kind, uid = obj.get("type"), obj.get("uid")
    if kind in ("tag", "tag_gone") and isinstance(uid, str) and uid:
        return {"uid": uid, "present": kind == "tag"}
    if kind == "nfc" and obj.get("state") == "absent":
        return {"present": False}
    return None


#: What the server may ask of the scale. Anything else in an answer is
#: ignored: this writes to a serial port and will not pass on just anything.
#: `send` carries one of two commands for the scale's screen (0x4440, its
#: food menu; 0x4444, the food shown), which the node checks again.
COMMANDS = ("tare",)
SEND = re.compile(r"^send (4440|4444) [0-9a-f]{0,1400} [0-9a-f]{2}$")
#: A long line is written in pieces with a pause between, and lines are
#: spaced apart: the board's USB buffer is small and it is busy with the scale.
WRITE_CHUNK, WRITE_PAUSE_S, LINE_GAP_S = 128, 0.01, 0.15


def write_line(write, command: str, sleep=time.sleep) -> None:
    """Send one command line to the board, gently."""
    data = command.encode() + b"\n"
    for at in range(0, len(data), WRITE_CHUNK):
        write(data[at:at + WRITE_CHUNK])
        sleep(WRITE_PAUSE_S)
    sleep(LINE_GAP_S)


def allowed(command: object) -> bool:
    return isinstance(command, str) and (command in COMMANDS or bool(SEND.match(command)))


class LiveLink:
    """The live endpoint: send now or not at all, and collect commands.

    When Zakvaska is down, or is a version from before the endpoint existed,
    this goes quiet for a while instead of failing five times a second."""

    def __init__(self, send, clock=time.monotonic, retry_s: float = 2.0,
                 missing_retry_s: float = 60.0, log=print):
        self.send, self.clock, self.log = send, clock, log
        self.retry_s, self.missing_retry_s = retry_s, missing_retry_s
        self.quiet_until = 0.0
        self.down = False

    def push(self, payload: dict) -> list[str]:
        if self.clock() < self.quiet_until:
            return []
        try:
            answer = self.send(payload)
        except ValueError as e:      # the server answered, and said no
            self._fail(f"live readings refused ({e})", self.missing_retry_s)
            return []
        except OSError as e:
            self._fail(f"live readings not getting through ({e})", self.retry_s)
            return []
        if self.down:
            self.log("live readings getting through again")
            self.down = False
        commands = answer.get("commands", []) if isinstance(answer, dict) else []
        return [c for c in commands if allowed(c)]

    def _fail(self, why: str, wait: float) -> None:
        if not self.down:
            self.log(why)
        self.down, self.quiet_until = True, self.clock() + wait


#: A node is told a Wi-Fi password and a token over this same port, by
#: Zakvaska, and may one day say something back that names them. Neither is
#: ever written to the log, whoever said it.
_SECRET = re.compile(r'("(?:psk|token)"\s*:\s*)("(?:[^"\\]|\\.)*"?|[^,}\s]+)')


def redact(line: str) -> str:
    """A line as it may be logged: `"psk"` and `"token"` values are `***`."""
    return _SECRET.sub(r'\1"***"', line)


def status_key(line: str) -> str:
    """What a non-event line says, without its timestamp: two heartbeats that
    differ only in `ts` are the same news."""
    try:
        obj = json.loads(line)
    except ValueError:
        return line.strip()
    if isinstance(obj, dict):
        obj.pop("ts", None)
        return json.dumps(obj, sort_keys=True)
    return line.strip()


def post(url: str, event: dict, timeout: float = 5.0) -> dict:
    """POST one event and return the JSON answer. Raises OSError if the
    server could not be reached and ValueError if it answered but refused."""
    req = urllib.request.Request(url, data=json.dumps(event).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read()
        try:
            answer = json.loads(body)
        except ValueError:
            return {}
        return answer if isinstance(answer, dict) else {}
    except urllib.error.HTTPError as e:
        if 400 <= e.code < 500:
            raise ValueError(f"HTTP {e.code}: {e.read()[:200]!r}") from e
        raise OSError(f"HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise OSError(str(e.reason)) from e


class Outbox:
    """Events waiting for the server, oldest first, newest kept when it overflows."""

    def __init__(self, send, limit: int = 500, retry_s: float = 5.0, clock=time.monotonic, log=print):
        self.queue = collections.deque(maxlen=limit)
        self.send, self.retry_s, self.clock, self.log = send, retry_s, clock, log
        self.next_try = 0.0
        self.down = False

    def add(self, event: dict) -> None:
        self.queue.append(event)
        self.flush()

    def flush(self) -> None:
        if self.down and self.clock() < self.next_try:
            return
        while self.queue:
            try:
                self.send(self.queue[0])
            except ValueError as e:  # the server said no: retrying will not change its mind
                self.log(f"refused, dropped: {self.queue.popleft()} ({e})")
                continue
            except OSError as e:
                if not self.down:
                    self.log(f"Zakvaska unreachable ({e}); holding {len(self.queue)} event(s)")
                self.down, self.next_try = True, self.clock() + self.retry_s
                return
            self.queue.popleft()
            if self.down:
                self.log("Zakvaska is back")
                self.down = False


#: How often the bridge says which port it is on, and the longest it will
#: stay off one because it was asked to. Zakvaska asks again while it still
#: needs the port, so a release that long means something has gone wrong.
HEARTBEAT_S, MAX_RELEASE_S = 2.0, 600.0


def release_seconds(answer: object) -> float:
    """How long a heartbeat's answer asks the port to be left alone: the
    number in {"release": seconds}, or 0 for anything else."""
    wanted = answer.get("release") if isinstance(answer, dict) else None
    if isinstance(wanted, bool) or not isinstance(wanted, (int, float)):
        return 0.0
    if not 0 < wanted <= MAX_RELEASE_S:  # also false for a NaN
        return 0.0
    return float(wanted)


class Heartbeat:
    """Tells Zakvaska which port this bridge is on, and keeps the answer.

    `beat(port, is_open)` posts when one is due, or at once when what there
    is to say has changed. `released()` is whether the port is to be left
    alone right now: the last answer asked for it and its time has not run
    out. The time runs out here, on the bridge's own clock, so a Zakvaska
    that stops answering in the middle of a release gets the port read again
    regardless. A Zakvaska from before the endpoint existed says 404, and is
    then asked only once a minute."""

    def __init__(self, send, node: str, clock=time.monotonic, every_s: float = HEARTBEAT_S,
                 missing_retry_s: float = 60.0, log=print):
        self.send, self.node, self.clock, self.log = send, node, clock, log
        self.every_s, self.missing_retry_s = every_s, missing_retry_s
        self.next_at = 0.0
        self.last_said = None
        self.until = 0.0

    def beat(self, port: str | None, is_open: bool) -> None:
        now, saying = self.clock(), (port, is_open)
        if now < self.next_at and (saying == self.last_said or self.last_said is None):
            return
        was = self.released()
        self.next_at, self.last_said = now + self.every_s, saying
        try:
            answer = self.send({"port": port, "node": self.node, "open": is_open})
        except ValueError:   # an older Zakvaska: nobody there to ask for the port
            self.next_at, self.last_said = now + self.missing_retry_s, None
            return
        except OSError:      # not running: the release, if any, runs out by itself
            return
        seconds = release_seconds(answer)
        self.until = now + seconds if seconds else 0.0
        if self.released() and not was:
            self.log(f"asked to let go of {port} for up to {seconds:g} s")
        elif was and not self.released():
            self.log("the port is ours again")

    def released(self) -> bool:
        return self.clock() < self.until


def read_board(port: str, on_line, baud: int = 115200, keep=lambda: True) -> None:
    """Read lines until the port goes away or `keep()` says to let go of it.
    `on_line(line, write)` gets each line and a way to send one back;
    `on_line(None, write)` is a tick."""
    import serial
    ser = serial.Serial()
    ser.port, ser.baudrate, ser.timeout = port, baud, 1.0
    ser.exclusive = True       # two programs reading one port each get half the bytes
    ser.dtr = ser.rts = False  # opening with these raised resets the chip
    ser.open()
    try:
        buf = b""
        while True:
            chunk = ser.read(256)
            on_line(None, ser.write)  # a tick, so the outbox retries while the scale is asleep
            if not keep():
                return
            if not chunk:
                continue
            buf += chunk
            *lines, buf = buf.split(b"\n")
            if len(buf) > 4096:
                buf = b""
            for raw in lines:
                on_line(raw.decode("utf-8", "replace"), ser.write)
    finally:
        ser.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8420", help="where Zakvaska is listening")
    ap.add_argument("--port", help="serial port (default: the attached Espressif board)")
    ap.add_argument("--node", default="counter-node", choices=["counter-node", "box-node"],
                    help="which board this bridge is for, when more than one is plugged in")
    ap.add_argument("--device", default=None, help="name stored with each event (default: the node's)")
    ap.add_argument("--dry-run", action="store_true", help="print events instead of posting them")
    ap.add_argument("--verbose", action="store_true", help="also print the board's status lines")
    args = ap.parse_args()
    args.device = args.device or args.node
    endpoint = args.url.rstrip("/") + "/api/sensors/scale"
    box_url = args.url.rstrip("/") + "/api/sensors/box"

    def log(msg: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)

    send = (lambda e: None) if args.dry_run else (lambda e: post(endpoint, e))
    outbox = Outbox(send, log=log)
    live_send = (lambda p: {}) if args.dry_run else (lambda p: post(endpoint + "/live", p, timeout=1.0))
    live = LiveLink(live_send, log=log)
    tag_send = (lambda p: {}) if args.dry_run else (
        lambda p: post(args.url.rstrip("/") + "/api/sensors/tag", p, timeout=2.0))
    tags = LiveLink(tag_send, log=lambda m: log(m.replace("live readings", "tags")))

    box = LiveLink((lambda p: {}) if args.dry_run else (lambda p: post(box_url, p, timeout=3.0)),
                   log=lambda m: log(m.replace("live readings", "box readings")))
    images = ImageAssembler(log=log)
    last_status = [None]
    beat_send = (lambda p: {}) if args.dry_run else (
        lambda p: post(args.url.rstrip("/") + "/api/nodes/bridge", p, timeout=1.0))
    heart = Heartbeat(beat_send, args.node, log=log)
    open_port = [None]  # the port being read right now

    def on_line(line: str | None, write=None) -> None:
        if line is None:
            heart.beat(open_port[0], True)
            return outbox.flush()
        moving = live_payload(line)
        if moving is not None:
            for command in live.push(moving):
                log(f"<- {command[:9] + ' …' if command.startswith('send ') else command}")
                if write is not None:
                    write_line(write, command)
            if "g" in moving:
                return  # five a second: not for the log
        reading = box_payload(line)
        if reading is not None:
            box.push(reading)
            return
        photograph = images.feed(line)
        if photograph is not None:
            log(f"-> a photograph, {len(photograph)} bytes")
            if not args.dry_run:
                try:
                    post_image(box_url + "/image", photograph, args.device)
                except (OSError, ValueError) as e:
                    log(f"photograph not delivered ({e})")
            return
        if line.startswith('{"type":"chunk"') or line.startswith('{"type":"image'):
            return  # a piece of a photograph: not for the log
        tag = tag_payload(line)
        if tag is not None:
            answer_for = tag.get("uid", "the reader")
            log(f"-> tag {answer_for} {'on' if tag['present'] else 'off'} the reader")
            tags.push(tag)
            return
        event = parse_line(line, args.device)
        if event is None:
            if args.verbose and line.strip():
                # The board repeats its state every 10 s; say it when it changes.
                said = status_key(line)
                if said != last_status[0]:
                    log(f"board: {redact(line.strip())}")
                last_status[0] = said
            return
        log(f"-> {json.dumps(event)}")
        outbox.add(event)

    waiting = False
    while True:
        try:
            port = args.port or find_port(node=args.node)
        except LookupError as e:
            sys.exit(str(e))
        if not port:
            if not waiting:
                log("no board attached; waiting")
                waiting = True
            heart.beat(None, False)
            time.sleep(2)
            outbox.flush()
            continue
        waiting = False
        heart.beat(port, False)
        if heart.released():
            # Zakvaska has the port. Keep saying so; it answers when it is done.
            time.sleep(0.5)
            outbox.flush()
            continue
        log(f"reading {port}, posting to {endpoint}" + (" (dry run)" if args.dry_run else ""))
        open_port[0] = port
        try:
            read_board(port, on_line, keep=lambda: not heart.released())
        except KeyboardInterrupt:
            return
        except Exception as e:  # noqa: BLE001 - unplugged, busy, permission: all "try again"
            log(f"lost {port}: {e}")
            time.sleep(2)
        finally:
            open_port[0] = None
        heart.beat(port, False)  # closed: say so at once, Zakvaska is waiting to hear it


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
