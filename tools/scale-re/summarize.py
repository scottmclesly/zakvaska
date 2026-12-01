#!/usr/bin/env python3
"""Condense a scale_vsv3 capture: one line per run of identical frames."""
import json, sys, collections
import scale_vsv3 as v
rows = [json.loads(l) for l in open(sys.argv[1])]
t0 = rows[0]["t"]; prev = None; n = 0; last = None; stable_only = "--stable" in sys.argv
def flush():
    global n
    if n > 1: print(f"          ... x{n} (until {last - t0:.2f})")
    n = 0
for r in rows:
    if r["kind"] in ("meta", "disconnect"):
        flush(); prev = None; print(f"{r['t'] - t0:7.2f} {r['kind']} {r.get('note', '')} {r.get('after_s', '')}")
    if r["kind"] != "frame": continue
    p = bytes.fromhex(r["payload"].replace(" ", ""))
    key = (r["command"], r["payload"])
    if r["command"] == "a187" and stable_only and p[6] != 1: continue
    if key != prev:
        flush()
        print(f"{r['t'] - t0:7.2f} {'<-' if r['dir'] == 'rx' else '->'} {r['command'].upper()} [{r['payload']}] {v.describe(int(r['command'], 16), p)}")
    prev = key; n += 1; last = r["t"]
flush()
