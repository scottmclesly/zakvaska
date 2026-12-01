#!/usr/bin/env python3
"""
scale_re.py - BLE kitchen-scale reverse-engineering rig (Zakvaska V2).

Subcommands
  scan     Find BLE devices, dump advertisement data (name, mfr data, service data).
  recon    Connect, dump every service/characteristic/descriptor, read readable values.
  capture  Guided capture: subscribe to every notify/indicate char, walk you through
           labelled steps (weights, tare, negative, units...), log every packet.
  decode   Auto-solve the weight field from a capture: brute-force offset / width /
           endianness / sign and fit against the readings you typed in.
  pklg     Extract ATT writes + notifications from a PacketLogger .pklg via tshark,
           and emit a writes file that `capture --writes` can replay.

Typical flow
  python scale_re.py scan --name cosori
  python scale_re.py recon  <ADDRESS>
  python scale_re.py capture <ADDRESS> --adv -o run1.jsonl
  python scale_re.py decode run1.jsonl

Notes
  * macOS shows a per-machine UUID instead of a MAC address - that's normal, use it.
  * Give your terminal Bluetooth permission (System Settings > Privacy & Security > Bluetooth).
  * Close the VeSync app (or turn off phone Bluetooth): most scales accept one connection.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

# --------------------------------------------------------------------------- utils

def hx(b: bytes | bytearray) -> str:
    return bytes(b).hex(" ")

def now() -> float:
    return time.time()

def write_jsonl(fh, obj: dict) -> None:
    fh.write(json.dumps(obj) + "\n")
    fh.flush()

def adv_to_dict(adv) -> dict:
    return {
        "local_name": adv.local_name,
        "rssi": adv.rssi,
        "tx_power": adv.tx_power,
        "service_uuids": list(adv.service_uuids or []),
        "manufacturer_data": {str(k): hx(v) for k, v in (adv.manufacturer_data or {}).items()},
        "service_data": {k: hx(v) for k, v in (adv.service_data or {}).items()},
    }

# --------------------------------------------------------------------------- scan

async def cmd_scan(args) -> None:
    from bleak import BleakScanner
    print(f"Scanning {args.timeout}s ... (wake the scale now)")
    found = await BleakScanner.discover(timeout=args.timeout, return_adv=True)
    rows = []
    for addr, (dev, adv) in found.items():
        name = adv.local_name or dev.name or ""
        if args.name and args.name.lower() not in name.lower():
            continue
        rows.append({"address": addr, "name": name, **adv_to_dict(adv)})
    rows.sort(key=lambda r: -(r["rssi"] or -999))
    for r in rows:
        print(f"\n{r['address']}  rssi={r['rssi']}  name={r['name']!r}")
        for k in ("service_uuids", "manufacturer_data", "service_data"):
            if r[k]:
                print(f"  {k}: {r[k]}")
    if args.out:
        Path(args.out).write_text(json.dumps(rows, indent=2))
        print(f"\nSaved {len(rows)} devices -> {args.out}")
    if not rows:
        print("Nothing matched. Wake the scale, drop --name, or raise --timeout.")

# --------------------------------------------------------------------------- recon

async def cmd_recon(args) -> None:
    from bleak import BleakClient
    out = {"address": args.address, "time": now(), "services": []}
    async with BleakClient(args.address, timeout=args.timeout) as client:
        print(f"Connected: {client.is_connected}  MTU={getattr(client, 'mtu_size', '?')}")
        for svc in client.services:
            s = {"uuid": svc.uuid, "description": svc.description, "characteristics": []}
            print(f"\n[service] {svc.uuid}  {svc.description}")
            for ch in svc.characteristics:
                c = {"uuid": ch.uuid, "handle": ch.handle, "properties": list(ch.properties),
                     "description": ch.description, "value": None, "descriptors": []}
                if "read" in ch.properties:
                    try:
                        c["value"] = hx(await client.read_gatt_char(ch))
                    except Exception as e:  # noqa: BLE001
                        c["value"] = f"<read error: {e}>"
                print(f"  [char] {ch.uuid} h={ch.handle} {','.join(ch.properties)}"
                      + (f"  value={c['value']}" if c["value"] else ""))
                for d in ch.descriptors:
                    dv = None
                    try:
                        dv = hx(await client.read_gatt_descriptor(d.handle))
                    except Exception:  # noqa: BLE001
                        pass
                    c["descriptors"].append({"uuid": d.uuid, "handle": d.handle, "value": dv})
                    print(f"     [desc] {d.uuid} h={d.handle} value={dv}")
                s["characteristics"].append(c)
            out["services"].append(s)
    path = args.out or "recon.json"
    Path(path).write_text(json.dumps(out, indent=2))
    print(f"\nSaved GATT map -> {path}")

# --------------------------------------------------------------------------- capture

DEFAULT_STEPS = [
    ("empty",     "Empty scale, ON, units = g. Wait for a steady 0."),
    ("w1",        "Place known weight #1 (e.g. one US nickel = 5.000 g)."),
    ("w2",        "Change to known weight #2 (e.g. ~100 g of water in a light cup)."),
    ("w3",        "Change to known weight #3 (e.g. ~500 g)."),
    ("w4",        "Change to known weight #4 (e.g. ~1000 g)."),
    ("tare",      "With weight #4 still on, press TARE."),
    ("negative",  "Lift the weight off (display should go negative)."),
    ("tare0",     "Press TARE again to zero the empty scale."),
    ("unit_oz",   "Put weight #3 back on and switch units to oz."),
    ("unit_other","Cycle to the next unit (lb:oz / ml / whatever it has)."),
    ("unit_g",    "Cycle back to g."),
    ("unstable",  "Press and wiggle the platform by hand - do NOT wait for stable."),
    ("buttons",   "Press any other buttons once each (note which in the prompt)."),
    ("idle_off",  "Remove everything, hands off, wait until the scale auto-powers off."),
]

READING_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*([a-zA-Z:]*)\s*(.*)$")

def parse_reading(text: str):
    """'123 g' / '-4.2 oz note' / '' -> (value|None, unit|None, note)."""
    text = text.strip()
    if not text:
        return None, None, ""
    m = READING_RE.match(text)
    if not m:
        return None, None, text
    unit = (m.group(2) or "g").lower()
    return float(m.group(1)), unit, m.group(3)

def load_steps(path: str | None):
    if not path:
        return DEFAULT_STEPS
    data = json.loads(Path(path).read_text())
    return [(s["id"], s["prompt"]) for s in data]

def load_writes(path: str):
    """Lines: '<char-uuid> <hex bytes> [delay_ms]'. '#' comments allowed."""
    writes = []
    for line in Path(path).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        uuid, rest = parts[0], parts[1:]
        delay = 0
        if rest and rest[-1].startswith("d="):
            delay = int(rest.pop()[2:])
        writes.append((uuid, bytes.fromhex("".join(rest)), delay))
    return writes

async def cmd_capture(args) -> None:
    from bleak import BleakClient, BleakScanner

    out_path = Path(args.out or f"capture_{time.strftime('%Y%m%d_%H%M%S')}.jsonl")
    fh = out_path.open("a")
    state = {"step": "connect", "packets": 0}

    def log(kind: str, **kw):
        write_jsonl(fh, {"t": now(), "step": state["step"], "kind": kind, **kw})

    def on_notify(char, data: bytearray):
        state["packets"] += 1
        log("notify", char=str(char.uuid), handle=char.handle, hex=hx(data))
        if args.echo:
            print(f"    {state['step']:<10} {str(char.uuid)[4:8]} {hx(data)}")

    def on_disconnect(_client):
        log("disconnect")
        print("\n  ** scale disconnected **")

    scanner = None
    if args.adv:
        def on_adv(dev, adv):
            if dev.address.lower() != args.address.lower():
                return
            for cid, data in (adv.manufacturer_data or {}).items():
                log("adv", char=f"adv:mfr:{cid}", hex=hx(data), rssi=adv.rssi)
            for suuid, data in (adv.service_data or {}).items():
                log("adv", char=f"adv:svc:{suuid}", hex=hx(data), rssi=adv.rssi)
        scanner = BleakScanner(detection_callback=on_adv)
        await scanner.start()

    client = BleakClient(args.address, timeout=args.timeout, disconnected_callback=on_disconnect)
    await client.connect()
    print(f"Connected to {args.address}. Logging -> {out_path}")
    log("meta", note="session start", address=args.address)

    subs = []
    for svc in client.services:
        for ch in svc.characteristics:
            if {"notify", "indicate"} & set(ch.properties):
                try:
                    await client.start_notify(ch, on_notify)
                    subs.append(ch)
                    print(f"  subscribed {ch.uuid} (h={ch.handle})")
                except Exception as e:  # noqa: BLE001
                    print(f"  could not subscribe {ch.uuid}: {e}")
    log("meta", note="subscribed", chars=[str(c.uuid) for c in subs])

    if args.writes:
        for uuid, payload, delay in load_writes(args.writes):
            print(f"  write {uuid} <- {hx(payload)}")
            log("write", char=uuid, hex=hx(payload))
            await client.write_gatt_char(uuid, payload, response=not args.no_response)
            if delay:
                await asyncio.sleep(delay / 1000)

    await asyncio.sleep(1.0)
    if state["packets"] == 0:
        print("\n  No notifications yet. If this stays silent, the scale probably needs an app"
              "\n  handshake: capture a VeSync session with PacketLogger, then run `pklg`.\n")

    loop = asyncio.get_running_loop()
    print("\nAt each step: do the action, wait for the display to settle, then type what the"
          "\ndisplay shows (e.g. '105 g', '-1000 g', '3.70 oz', 'note: pressed unit') and Enter."
          "\nEmpty Enter = no reading. 's' = skip step. 'q' = quit.\n")
    for step_id, prompt in load_steps(args.steps):
        state["step"] = step_id
        log("step_start")
        print(f"[{step_id}] {prompt}")
        ans = (await loop.run_in_executor(None, input, "   display> ")).strip()
        if ans.lower() == "q":
            log("step_end", skipped=True)
            break
        if ans.lower() == "s":
            log("step_end", skipped=True)
            continue
        value, unit, note = parse_reading(ans)
        log("step_end", value=value, unit=unit, note=note, raw=ans)

    state["step"] = "done"
    for ch in subs:
        try:
            await client.stop_notify(ch)
        except Exception:  # noqa: BLE001
            pass
    if client.is_connected:
        await client.disconnect()
    if scanner:
        await scanner.stop()
    fh.close()
    print(f"\n{state['packets']} notifications logged -> {out_path}")
    print(f"Next: python {Path(sys.argv[0]).name} decode {out_path}")

# --------------------------------------------------------------------------- listen

async def cmd_listen(args) -> None:
    """Non-interactive capture: wait for the scale to advertise, connect, subscribe to
    everything, log for --seconds. Reconnects if the scale drops (unless --once)."""
    from bleak import BleakClient, BleakScanner

    out_path = Path(args.out or f"listen_{time.strftime('%Y%m%d_%H%M%S')}.jsonl")
    fh = out_path.open("a")
    t0 = now()
    deadline = t0 + args.seconds
    count = {"n": 0}

    def log(kind: str, **kw):
        write_jsonl(fh, {"t": now(), "step": "listen", "kind": kind, **kw})

    def on_notify(char, data: bytearray):
        count["n"] += 1
        log("notify", char=str(char.uuid), handle=char.handle, hex=hx(data))
        print(f"{now() - t0:8.2f}  {str(char.uuid)[4:8]}  {hx(data)}", flush=True)

    last_adv = {}

    def on_adv(dev, adv):
        if dev.address.lower() != args.address.lower():
            return
        for cid, data in (adv.manufacturer_data or {}).items():
            if last_adv.get(cid) != bytes(data):
                last_adv[cid] = bytes(data)
                print(f"{now() - t0:8.2f}  adv   mfr:{cid} {hx(data)}", flush=True)
            log("adv", char=f"adv:mfr:{cid}", hex=hx(data), rssi=adv.rssi)
        for suuid, data in (adv.service_data or {}).items():
            log("adv", char=f"adv:svc:{suuid}", hex=hx(data), rssi=adv.rssi)

    scanner = BleakScanner(detection_callback=on_adv)
    await scanner.start()
    while now() < deadline:
        dev = None
        while now() < deadline and dev is None:
            dev = next((d for d in scanner.discovered_devices
                        if d.address.lower() == args.address.lower()), None)
            if dev is None:
                await asyncio.sleep(0.2)
        if dev is None:
            break
        gone = asyncio.Event()
        try:
            client = BleakClient(dev, timeout=args.timeout,
                                 disconnected_callback=lambda _c: gone.set())
            await client.connect()
        except Exception as e:  # noqa: BLE001
            print(f"{now() - t0:8.2f}  connect failed: {e}", flush=True)
            log("meta", note=f"connect failed: {e}")
            await asyncio.sleep(1.0)
            continue
        print(f"{now() - t0:8.2f}  connected", flush=True)
        log("meta", note="connected")
        for svc in client.services:
            for ch in svc.characteristics:
                if {"notify", "indicate"} & set(ch.properties):
                    try:
                        await client.start_notify(ch, on_notify)
                    except Exception as e:  # noqa: BLE001
                        print(f"          could not subscribe {ch.uuid}: {e}", flush=True)
        if args.writes:
            for uuid, payload, delay in load_writes(args.writes):
                print(f"{now() - t0:8.2f}  write {uuid[4:8]} <- {hx(payload)}", flush=True)
                log("write", char=uuid, hex=hx(payload))
                await client.write_gatt_char(uuid, payload, response=not args.no_response)
                if delay:
                    await asyncio.sleep(delay / 1000)
        try:
            await asyncio.wait_for(gone.wait(), timeout=max(0.1, deadline - now()))
            print(f"{now() - t0:8.2f}  ** disconnected **", flush=True)
            log("disconnect")
        except asyncio.TimeoutError:
            await client.disconnect()
        if args.once:
            break
    await scanner.stop()
    fh.close()
    print(f"{count['n']} notifications -> {out_path}")

# --------------------------------------------------------------------------- decode

def load_capture(path: str):
    recs = [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]
    packets = [r for r in recs if r["kind"] in ("notify", "adv")]
    ends = [r for r in recs if r["kind"] == "step_end" and not r.get("skipped")]
    return recs, packets, ends

def last_packet_per_step(packets, ends):
    """For each labelled step and each char: the last packet seen before Enter."""
    by_char = defaultdict(list)
    for p in packets:
        by_char[p["char"]].append(p)
    rows = defaultdict(list)  # char -> [(step, value, unit, bytes)]
    for e in ends:
        for char, plist in by_char.items():
            cands = [p for p in plist if p["step"] == e["step"] and p["t"] <= e["t"]]
            if cands:
                rows[char].append((e["step"], e.get("value"), e.get("unit"),
                                   bytes.fromhex(cands[-1]["hex"].replace(" ", ""))))
    return rows

def fit(xs, ys):
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    a = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    b = my - a * mx
    ss_res = sum((y - (a * x + b)) ** 2 for x, y in zip(xs, ys))
    ss_tot = sum((y - my) ** 2 for y in ys)
    r2 = 1 - ss_res / ss_tot if ss_tot else 0.0
    return a, b, r2

NICE = [1, 10, 100, 1000, 0.1, 0.01, 2, 5, 20, 50]

def niceness(a: float) -> float:
    """0 = exactly a nice power-of-ten-ish scale factor."""
    if a == 0:
        return 99
    return min(abs(math.log10(abs(a)) - math.log10(n)) for n in NICE)

def solve(rows, unit="g", top=8):
    results = []
    for char, items in rows.items():
        items = [i for i in items if i[1] is not None and (i[2] or "g") == unit]
        if len({i[1] for i in items}) < 3:
            continue
        length = Counter(len(i[3]) for i in items).most_common(1)[0][0]
        items = [i for i in items if len(i[3]) == length]
        xs = [i[1] for i in items]
        for off in range(length):
            for width in (1, 2, 3, 4):
                if off + width > length:
                    continue
                for endian in ("little", "big"):
                    if width == 1 and endian == "big":
                        continue
                    for signed in (False, True):
                        ys = [int.from_bytes(i[3][off:off + width], endian, signed=signed) for i in items]
                        if len(set(ys)) < 2:
                            continue
                        f = fit(xs, ys)
                        if not f:
                            continue
                        a, b, r2 = f
                        results.append({
                            "char": char, "len": length, "offset": off, "width": width,
                            "endian": endian, "signed": signed, "scale": a, "bias": b,
                            "r2": r2, "nice": niceness(a), "n": len(items),
                        })
    results.sort(key=lambda r: (-round(r["r2"], 6), r["nice"], r["width"]))
    return results[:top]

def cmd_decode(args) -> None:
    _, packets, ends = load_capture(args.capture)
    if not packets:
        sys.exit("No packets in capture - the scale never notified/advertised data. See `pklg`.")
    rows = last_packet_per_step(packets, ends)

    print("== Last packet per step (what the scale said when you pressed Enter) ==")
    for char, items in rows.items():
        print(f"\n{char}")
        width = max(len(i[3]) for i in items)
        print("  " + " " * 24 + " ".join(f"{k:02d}" for k in range(width)))
        for step, value, unit, b in items:
            label = f"{step} ({'' if value is None else value}{unit or ''})"
            print(f"  {label:<24}{hx(b)}")

    print("\n== Bytes that change between steps ==")
    for char, items in rows.items():
        cols = defaultdict(set)
        for *_, b in items:
            for k, v in enumerate(b):
                cols[k].add(v)
        varying = [k for k, s in sorted(cols.items()) if len(s) > 1]
        print(f"  {char}: offsets {varying}")

    for unit in sorted({(e.get('unit') or 'g') for e in ends if e.get('value') is not None}):
        res = solve(rows, unit=unit, top=args.top)
        print(f"\n== Best weight-field candidates (unit={unit}) ==")
        if not res:
            print("  Not enough distinct labelled readings (need >=3) in this unit.")
            continue
        for r in res:
            print(f"  {r['char'][:40]:<40} off={r['offset']:<2} w={r['width']} {r['endian']:<6} "
                  f"{'s' if r['signed'] else 'u'}  value = {r['scale']:.5g}*display + {r['bias']:.3g}"
                  f"   r2={r['r2']:.6f} n={r['n']}")
        best = res[0]
        if best["r2"] > 0.9999:
            print(f"\n  -> Likely: bytes [{best['offset']}:{best['offset']+best['width']}] "
                  f"{best['endian']}-endian {'signed' if best['signed'] else 'unsigned'}, "
                  f"display {unit} = raw / {best['scale']:.4g}")
            if not best["signed"]:
                print("     Unsigned won: check the 'negative' step - sign may live in a flag byte.")

# --------------------------------------------------------------------------- pklg

def cmd_pklg(args) -> None:
    tshark = shutil.which("tshark")
    if not tshark:
        sys.exit("tshark not found. Install Wireshark (brew install --cask wireshark) "
                 "and make sure tshark is on PATH.")
    fields = ["frame.number", "frame.time_relative", "btatt.opcode", "btatt.handle", "btatt.value"]
    cmd = [tshark, "-r", args.pklg, "-Y", "btatt", "-T", "fields", "-E", "separator=\t"]
    for f in fields:
        cmd += ["-e", f]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(proc.stderr)
    names = {"0x12": "WRITE_REQ", "0x52": "WRITE_CMD", "0x1b": "NOTIFY", "0x1d": "INDICATE",
             "0x0a": "READ_REQ", "0x0b": "READ_RSP"}
    writes = []
    for line in proc.stdout.splitlines():
        cols = line.split("\t") + [""] * 5
        num, t, op, handle, value = cols[:5]
        op = op.split(",")[0].lower()
        kind = names.get(op, op)
        if kind in ("WRITE_REQ", "WRITE_CMD", "NOTIFY", "INDICATE") and value:
            value = value.replace(":", "")
            print(f"{float(t or 0):9.3f}  #{num:<6} {kind:<9} h={handle:<6} {' '.join(value[i:i+2] for i in range(0, len(value), 2))}")
            if kind.startswith("WRITE"):
                writes.append((handle, value))
    if args.writes_out:
        lines = ["# Replace each handle with its char UUID from recon.json, then:",
                 "#   scale_re.py capture <ADDR> --writes this_file", ""]
        lines += [f"HANDLE_{h} {v}" for h, v in writes]
        Path(args.writes_out).write_text("\n".join(lines) + "\n")
        print(f"\n{len(writes)} app writes -> {args.writes_out} (map handles to UUIDs via recon.json)")

# --------------------------------------------------------------------------- main

def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan");    s.add_argument("--name"); s.add_argument("--timeout", type=float, default=10); s.add_argument("-o", "--out")
    r = sub.add_parser("recon");   r.add_argument("address"); r.add_argument("--timeout", type=float, default=20); r.add_argument("-o", "--out")
    c = sub.add_parser("capture"); c.add_argument("address"); c.add_argument("-o", "--out")
    c.add_argument("--steps", help="JSON list of {id, prompt} to replace the default steps")
    c.add_argument("--writes", help="handshake file: '<char-uuid> <hex> [d=ms]' per line")
    c.add_argument("--no-response", action="store_true", help="use write-without-response")
    c.add_argument("--adv", action="store_true", help="also log the scale's advertisements")
    c.add_argument("--echo", action="store_true", help="print packets live")
    c.add_argument("--timeout", type=float, default=20)
    l = sub.add_parser("listen", help="non-interactive timed capture, reconnects")
    l.add_argument("address"); l.add_argument("-o", "--out")
    l.add_argument("--seconds", type=float, default=60)
    l.add_argument("--writes"); l.add_argument("--no-response", action="store_true")
    l.add_argument("--once", action="store_true", help="stop at the first disconnect")
    l.add_argument("--timeout", type=float, default=20)
    d = sub.add_parser("decode");  d.add_argument("capture"); d.add_argument("--top", type=int, default=8)
    k = sub.add_parser("pklg");    k.add_argument("pklg"); k.add_argument("--writes-out")

    args = p.parse_args()
    if args.cmd == "decode":
        cmd_decode(args)
    elif args.cmd == "pklg":
        cmd_pklg(args)
    else:
        asyncio.run({"scan": cmd_scan, "recon": cmd_recon, "capture": cmd_capture, "listen": cmd_listen}[args.cmd](args))

if __name__ == "__main__":
    main()
