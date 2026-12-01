#!/usr/bin/env python3
"""Run a capture made by tools/scale-re/scale_vsv3.py through the firmware's
protocol code on this computer, and print the events the firmware would emit.

    python tools/replay.py ../../tools/scale-re/run3.jsonl

Captures hold the scale's MAC address and are not in git; this is for checking
a firmware change against real recordings you have locally.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

here = Path(__file__).resolve().parent.parent
exe = Path(tempfile.gettempdir()) / "counter-node-replay"
subprocess.run(["c++", "-std=c++17", f"-I{here / 'lib/vsv3/src'}", str(here / "tools/replay.cpp"),
                str(here / "lib/vsv3/src/vsv3.cpp"), str(here / "lib/vsv3/src/vsv3_crypto.cpp"),
                "-o", str(exe)], check=True)
rows = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()]
session = next(r for r in rows if r["kind"] == "session")
t0 = rows[0]["t"]
lines = [f"{session['k1']} {session['iv']}"]
seen_session = False
for r in rows:
    seen_session = seen_session or r["kind"] == "session"
    # Notifications before the key exists are the handshake itself, in the clear.
    if r["kind"] == "rx_raw" and seen_session:
        lines.append(f"{int((r['t'] - t0) * 1000)} {r['hex'].replace(' ', '')}")
sys.exit(subprocess.run([str(exe)], input="\n".join(lines) + "\n", text=True).returncode)
