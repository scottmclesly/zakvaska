#!/usr/bin/env python3
"""
bridge.py - forward the counter node's events from USB serial to Zakvaska.

The counter node (firmware/counter-node) prints one JSON object per line.
This reads them and POSTs each weight and tare to /api/sensors/scale.

    python bridge.py                       # find the board, post to http://127.0.0.1:8420
    python bridge.py --url http://pi.local:8420
    python bridge.py --port /dev/cu.usbmodem2101
    python bridge.py --dry-run             # print what would be posted

It keeps going through an unplugged board, a sleeping scale and a Zakvaska that
is not running: events that could not be delivered wait in memory (the newest
500) and go out, in order, when the server is back.

The board is found by its USB id. Every ESP32-C3, C6 and S3 with native USB has
the same id, so if several are plugged in, name the one you mean with --port.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
import urllib.error
import urllib.request

ESPRESSIF_VID, USB_JTAG_SERIAL_PID = 0x303A, 0x1001
FORWARDED = ("weight", "tare")


def find_port(ports=None) -> str | None:
    """The serial port of the one attached Espressif board, or None.

    Raises LookupError when there are several: guessing could mean reading the
    wrong board for hours.
    """
    if ports is None:
        from serial.tools import list_ports
        ports = list_ports.comports()
    ours = sorted(p.device for p in ports if (p.vid, p.pid) == (ESPRESSIF_VID, USB_JTAG_SERIAL_PID))
    # macOS lists each port twice; the cu. one does not wait for a carrier.
    callout = [d for d in ours if "/cu." in d]
    ours = callout or ours
    if len(ours) > 1:
        raise LookupError("several Espressif boards attached: " + ", ".join(ours) + " (choose one with --port)")
    return ours[0] if ours else None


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


def post(url: str, event: dict, timeout: float = 5.0) -> None:
    """POST one event. Raises OSError if the server could not be reached and
    ValueError if it answered but refused the event."""
    req = urllib.request.Request(url, data=json.dumps(event).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()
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


def read_board(port: str, on_line, baud: int = 115200) -> None:
    """Read lines until the port goes away."""
    import serial
    ser = serial.Serial()
    ser.port, ser.baudrate, ser.timeout = port, baud, 1.0
    ser.dtr = ser.rts = False  # opening with these raised resets the chip
    ser.open()
    try:
        buf = b""
        while True:
            chunk = ser.read(256)
            on_line(None)  # a tick, so the outbox retries while the scale is asleep
            if not chunk:
                continue
            buf += chunk
            *lines, buf = buf.split(b"\n")
            if len(buf) > 4096:
                buf = b""
            for raw in lines:
                on_line(raw.decode("utf-8", "replace"))
    finally:
        ser.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8420", help="where Zakvaska is listening")
    ap.add_argument("--port", help="serial port (default: the attached Espressif board)")
    ap.add_argument("--device", default="counter-node", help="name stored with each event")
    ap.add_argument("--dry-run", action="store_true", help="print events instead of posting them")
    ap.add_argument("--verbose", action="store_true", help="also print the board's status lines")
    args = ap.parse_args()
    endpoint = args.url.rstrip("/") + "/api/sensors/scale"

    def log(msg: str) -> None:
        print(f"{time.strftime('%H:%M:%S')} {msg}", flush=True)

    send = (lambda e: None) if args.dry_run else (lambda e: post(endpoint, e))
    outbox = Outbox(send, log=log)

    last_status = [None]

    def on_line(line: str | None) -> None:
        if line is None:
            return outbox.flush()
        event = parse_line(line, args.device)
        if event is None:
            if args.verbose and line.strip():
                # The board repeats its state every 10 s; say it when it changes.
                said = status_key(line)
                if said != last_status[0]:
                    log(f"board: {line.strip()}")
                last_status[0] = said
            return
        log(f"-> {json.dumps(event)}")
        outbox.add(event)

    waiting = False
    while True:
        try:
            port = args.port or find_port()
        except LookupError as e:
            sys.exit(str(e))
        if not port:
            if not waiting:
                log("no board attached; waiting")
                waiting = True
            time.sleep(2)
            outbox.flush()
            continue
        waiting = False
        log(f"reading {port}, posting to {endpoint}" + (" (dry run)" if args.dry_run else ""))
        try:
            read_board(port, on_line)
        except KeyboardInterrupt:
            return
        except Exception as e:  # noqa: BLE001 - unplugged, busy, permission: all "try again"
            log(f"lost {port}: {e}")
            time.sleep(2)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
