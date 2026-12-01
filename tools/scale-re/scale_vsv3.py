#!/usr/bin/env python3
"""
scale_vsv3.py - talk VeSync "VSV3" to the COSORI Nutrition Scale (FFF0 service).

This scale says nothing until the host has done a two-step session handshake
(0x4201 key negotiation, 0x4202 bind); after that it pushes live weight as
command 0xA187, AES-128-CBC encrypted. The framing, key derivation and handshake
follow github.com/Chreece/HA-Vesync-BT (MIT, copyright (c) 2026 Chris Chreece;
full notice in firmware/counter-node/NOTICE.md). The handshake stores nothing on
the scale: the key and IV are per connection.

  python scale_vsv3.py selftest
  python scale_vsv3.py live <ADDRESS> --seconds 120 -o run1.jsonl
  python scale_vsv3.py summary run1.jsonl
  python scale_vsv3.py show <ADDRESS> "ADD 37 g"          # text on the scale's screen
  python scale_vsv3.py show-number <ADDRESS> 37           # a number, as its kcal figure

`live` writes only the two handshake frames unless --tare, --query or --task-a
is given. --task-a changes the scale's unit (and puts it back to grams) and sets
its standby timeout to 300 s.
AES is implemented here so the rig needs nothing beyond bleak.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import random
import sys
import time
from pathlib import Path

NOTIFY_UUID = "0000fff1-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000fff2-0000-1000-8000-00805f9b34fb"
COMPANY_ID = 1744  # 0x06D0, Etekcity/VeSync

CMD_KEY = 0x4201
CMD_BIND = 0x4202
CMD_TARE = 0xA185
CMD_TARE_REPORT = 0xA186
CMD_MEASUREMENT = 0xA187
CMD_STATUS = 0xA188
CMD_UNIT_REPORT = 0xA182
CMD_BATTERY_REPORT = 0xA101
CMD_BUTTON_REPORT = 0x444A
CMD_SET_FOOD = 0x4444          # a food's name and nutrition, for the scale's screen
CMD_FOOD_REPORT = 0x4445
CMD_SET_ALL_FOODS = 0x4440     # replace the scale's stored list, ten foods a page
CMD_QUERY_FOODS = 0x4443       # read it back, a page at a time
FOODS_PER_PAGE = 10
MAX_FOODS = 50

#: The eleven figures of a food, per 100 g, in the order the scale takes them.
#: Each is sent as tenths, three bytes, little-endian.
NUTRIENTS = ("calories", "protein", "fat", "saturated_fat", "trans_fat", "carbs",
             "fiber", "sugars", "cholesterol", "sodium", "iron")
FOOD_NAME_CHARS = 20

UNITS = {0x0000: "oz", 0x0001: "lb:oz", 0x0002: "g", 0x0103: "ml water",
         0x0203: "ml milk", 0x0104: "floz water", 0x0204: "floz milk"}
TENTHS = {"g", "ml water", "ml milk"}  # raw/10; everything else raw/100

# --------------------------------------------------------------------------- AES-128

def _xt(a: int) -> int:
    a <<= 1
    return (a ^ 0x11B) & 0xFF if a & 0x100 else a

def _mul(a: int, b: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a, b = _xt(a), b >> 1
    return r

def _make_sbox():
    sbox = [0] * 256
    for x in range(256):
        inv = 0 if x == 0 else next(y for y in range(1, 256) if _mul(x, y) == 1)
        s = inv
        for _ in range(4):
            inv = ((inv << 1) | (inv >> 7)) & 0xFF
            s ^= inv
        sbox[x] = s ^ 0x63
    inv_sbox = [0] * 256
    for i, v in enumerate(sbox):
        inv_sbox[v] = i
    return sbox, inv_sbox

SBOX, INV_SBOX = _make_sbox()

def _expand(key: bytes):
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = [SBOX[b] for b in t[1:] + t[:1]]
            t[0] ^= rcon
            rcon = _xt(rcon)
        w.append([a ^ b for a, b in zip(w[i - 4], t)])
    return [sum(w[r * 4:r * 4 + 4], []) for r in range(11)]

def _shift(s, inv=False):
    # state is column-major: s[4*c + r]
    return [s[4 * ((c - r if inv else c + r) % 4) + r] for c in range(4) for r in range(4)]

def _mix(s, inv=False):
    m = (14, 11, 13, 9) if inv else (2, 3, 1, 1)
    out = []
    for c in range(4):
        col = s[4 * c:4 * c + 4]
        out += [_mul(col[0], m[(0 - r) % 4]) ^ _mul(col[1], m[(1 - r) % 4])
                ^ _mul(col[2], m[(2 - r) % 4]) ^ _mul(col[3], m[(3 - r) % 4]) for r in range(4)]
    return out

def _enc_block(rk, block: bytes) -> bytes:
    s = [b ^ k for b, k in zip(block, rk[0])]
    for r in range(1, 11):
        s = _shift([SBOX[b] for b in s])
        if r < 10:
            s = _mix(s)
        s = [b ^ k for b, k in zip(s, rk[r])]
    return bytes(s)

def _dec_block(rk, block: bytes) -> bytes:
    s = [b ^ k for b, k in zip(block, rk[10])]
    for r in range(9, -1, -1):
        s = [INV_SBOX[b] for b in _shift(s, inv=True)]
        s = [b ^ k for b, k in zip(s, rk[r])]
        if r > 0:
            s = _mix(s, inv=True)
    return bytes(s)

def aes_cbc_encrypt(key: bytes, iv: bytes, plain: bytes) -> bytes:
    """AES-128-CBC with PKCS7. An empty payload stays empty (protocol rule)."""
    if not plain:
        return b""
    rk = _expand(key)
    pad = 16 - len(plain) % 16
    plain += bytes([pad]) * pad
    out, prev = b"", iv
    for i in range(0, len(plain), 16):
        prev = _enc_block(rk, bytes(a ^ b for a, b in zip(plain[i:i + 16], prev)))
        out += prev
    return out

def aes_cbc_decrypt(key: bytes, iv: bytes, cipher: bytes) -> bytes:
    if not cipher:
        return b""
    if len(cipher) % 16:
        raise ValueError("ciphertext is not a whole number of blocks")
    rk = _expand(key)
    out, prev = b"", iv
    for i in range(0, len(cipher), 16):
        blk = cipher[i:i + 16]
        out += bytes(a ^ b for a, b in zip(_dec_block(rk, blk), prev))
        prev = blk
    pad = out[-1]
    if not 1 <= pad <= 16 or out[-pad:] != bytes([pad]) * pad:
        raise ValueError("bad PKCS7 padding (wrong key or IV)")
    return out[:-pad]

# --------------------------------------------------------------------------- framing

def build_frame(command: int, sequence: int, payload: bytes, key_type: int, flags: int = 0x23) -> bytes:
    f = bytearray(11 + len(payload))
    f[0], f[1], f[2] = 0xA5, flags, sequence & 0xFF
    f[3:5] = (5 + len(payload)).to_bytes(2, "little")
    f[6] = 1                                   # command version
    f[7:9] = command.to_bytes(2, "little")
    f[9], f[10] = 0, key_type                  # sub-index, key type
    f[11:] = payload
    f[5] = (0xFF - (sum(f) & 0xFF)) & 0xFF     # so that sum(frame) & 0xFF == 0xFF
    return bytes(f)

def pop_frames(buf: bytearray) -> list[bytes]:
    """Frames can span notifications; cut complete ones off the front of buf."""
    frames = []
    while buf:
        start = buf.find(0xA5)
        if start < 0:
            buf.clear()
            break
        del buf[:start]
        if len(buf) < 6:
            break
        total = int.from_bytes(buf[3:5], "little") + 6
        if total < 11 or total > 8192:
            del buf[0]
            continue
        if len(buf) < total:
            break
        frames.append(bytes(buf[:total]))
        del buf[:total]
    return frames

def parse_frame(raw: bytes) -> dict:
    return {"flags": raw[1], "seq": raw[2], "command": int.from_bytes(raw[7:9], "little"),
            "key_type": raw[10], "payload": raw[11:], "checksum_ok": sum(raw) & 0xFF == 0xFF}

def derive_k1(shared: int, mac_reversed: bytes) -> bytes:
    return hashlib.sha256(str(shared).encode("ascii") + b"," + mac_reversed).digest()[:16]

def timezone_byte() -> int:
    # The reference's formula, kept bit for bit: standard-time offset, no DST.
    return int((-time.timezone * 1000 * 2) / 3600) & 0xFF

def is_prime(n: int) -> bool:
    return n > 1 and all(n % d for d in range(2, int(n ** 0.5) + 1))

def parse_measurement(p: bytes) -> dict:
    """0xA187 payload (and the first 7 bytes of an 0xA188 status reply)."""
    raw = int.from_bytes(p[1:4], "little")
    code = int.from_bytes(p[4:6], "little")
    unit = UNITS.get(code, f"0x{code:04x}")
    value = raw / (10 if unit in TENTHS else 100)
    return {"negative": p[0] == 1, "raw": raw, "unit_code": code, "unit": unit,
            "value": -value if p[0] == 1 else value, "stable": p[6] == 1}

def food_payload(name: str, per_100g: dict[str, float] | None = None) -> bytes:
    """The payload of 0x4444: what the scale shows as the food being weighed.

    One length byte, the name in UTF-8 (cut to 20 characters, as the VeSync
    app cuts it), then the eleven figures per 100 g. The scale multiplies
    each by the weight on it. See docs/cosori-protocol.md, "Display commands".
    """
    per_100g = per_100g or {}
    unknown = set(per_100g) - set(NUTRIENTS)
    if unknown:
        raise ValueError(f"not a nutrient: {', '.join(sorted(unknown))}")
    text = name[:FOOD_NAME_CHARS].encode("utf-8")
    out = bytearray([len(text)]) + text
    for key in NUTRIENTS:
        tenths = max(0, round(float(per_100g.get(key, 0.0)) * 10))
        if tenths > 0xFFFFFF:
            raise ValueError(f"{key} is too large to send")
        out += tenths.to_bytes(3, "little")
    return bytes(out)


def stored_food(seq: int, name: str, figures: dict[str, float], per_g: float = 100.0) -> bytes:
    """One entry of the scale's stored list: its place, the name, the weight
    the figures are for (100 g), and the same 33 bytes 0x4444 carries."""
    body = food_payload(name, figures)
    n = body[0]
    return bytes([seq]) + body[:1 + n] + round(per_g * 10).to_bytes(3, "little") + body[1 + n:]


def stored_food_pages(foods: list[tuple[str, dict[str, float]]]) -> list[bytes]:
    """The payloads of 0x4440 that replace the stored list with `foods`.

    Ten foods a page: page number, pages in all, foods on this page, then
    the foods, numbered from 1 through the whole list. An empty list is one
    empty page, which empties the scale's.
    """
    if len(foods) > MAX_FOODS:
        raise ValueError(f"the scale holds {MAX_FOODS} foods; {len(foods)} given")
    pages = [foods[i:i + FOODS_PER_PAGE] for i in range(0, len(foods), FOODS_PER_PAGE)] or [[]]
    out = []
    for p, page in enumerate(pages):
        body = bytearray([p + 1, len(pages), len(page)])
        for i, (name, figures) in enumerate(page):
            body += stored_food(p * FOODS_PER_PAGE + i + 1, name, figures)
        out.append(bytes(body))
    return out


def parse_food_page(payload: bytes) -> tuple[int, int, list[dict]]:
    """A reply to 0x4443: (this page, pages in all, the foods on it)."""
    page, pages, count = payload[0], payload[1], payload[2]
    at, foods = 3, []
    for _ in range(count):
        seq, n = payload[at], payload[at + 1]
        name, figures = parse_food(payload[at + 1:at + 2 + n + 36], with_daily=True)
        per_g = int.from_bytes(payload[at + 2 + n:at + 5 + n], "little") / 10
        foods.append({"seq": seq, "name": name, "per_g": per_g, **figures})
        at += 2 + n + 36
    return page, pages, foods


def load_foods(path: str) -> list[tuple[str, dict[str, float]]]:
    """A foods file: {"columns": ["name", ...], "foods": [[...], ...]}, or what
    `foods list -o` wrote: a list of {"name": ..., "calories": ...}."""
    data = json.loads(Path(path).read_text())
    if isinstance(data, list):
        return [(f["name"], {k: f.get(k, 0.0) for k in NUTRIENTS}) for f in data]
    columns = data["columns"]
    # A column that is not a figure (the app's file has each food's role) is skipped.
    return [(row[0], {k: v for k, v in zip(columns[1:], row[1:]) if k in NUTRIENTS})
            for row in data["foods"]]


def parse_food(payload: bytes, with_daily: bool = False) -> tuple[str, dict[str, float]]:
    """A food payload back into its name and figures. `with_daily` for the
    scale's own 0x4445 report, which carries three more bytes after the name."""
    n = payload[0]
    name = payload[1:1 + n].decode("utf-8", "replace")
    at = 1 + n + (3 if with_daily else 0)
    block = payload[at:at + 33]
    if len(block) != 33:
        raise ValueError("food payload is cut short")
    return name, {key: int.from_bytes(block[i * 3:i * 3 + 3], "little") / 10
                  for i, key in enumerate(NUTRIENTS)}


def describe(command: int, payload: bytes) -> str:
    if command == CMD_MEASUREMENT and len(payload) >= 7:
        m = parse_measurement(payload)
        return f"weight {m['value']:>8} {m['unit']:<10} {'STABLE' if m['stable'] else 'moving'}"
    if command == CMD_STATUS and len(payload) >= 9:
        m = parse_measurement(payload)
        return f"status {m['value']} {m['unit']} stable={m['stable']} tare={payload[7]} code={payload[8]}"
    if command == CMD_TARE_REPORT:
        return f"tare report {payload.hex(' ')}"
    if command == CMD_UNIT_REPORT:
        return f"unit report {UNITS.get(int.from_bytes(payload[:2], 'little'), payload.hex(' '))}"
    if command == CMD_BATTERY_REPORT and payload:
        return f"battery {payload[0]}%"
    if command == CMD_BUTTON_REPORT:
        return f"buttons set/left/right {payload.hex(' ')}"
    return f"payload {payload.hex(' ')}"

# --------------------------------------------------------------------------- selftest

def cmd_selftest(_args) -> None:
    # Published vectors from HA-Vesync-BT tests/test_protocol_vectors.py
    payload = bytes.fromhex("436aa16a" "d0" "06" "05e01508eace" "27ac" "1d" "1087")
    assert build_frame(CMD_KEY, 0, payload, 0).hex() == \
        "a5230016000e0101420000436aa16ad00605e01508eace27ac1d1087"
    assert pow(29, 13, 44071) == 34576 and pow(26808, 13, 44071) == 8304
    assert derive_k1(8304, bytes.fromhex("05e01508eace")).hex() == "cae40bb1e8cfbbe9174196c11573e010"
    # FIPS-197 appendix C.1
    rk = _expand(bytes(range(16)))
    ct = _enc_block(rk, bytes.fromhex("00112233445566778899aabbccddeeff"))
    assert ct.hex() == "69c4e0d86a7b0430d8cdb78070b4c55a"
    assert _dec_block(rk, ct).hex() == "00112233445566778899aabbccddeeff"
    # NIST SP 800-38A F.2.1 CBC-AES128, first two blocks (padding block ignored)
    key = bytes.fromhex("2b7e151628aed2a6abf7158809cf4f3c")
    iv = bytes(range(16))
    pt = bytes.fromhex("6bc1bee22e409f96e93d7e117393172a" "ae2d8a571e03ac9c9eb76fac45af8e51")
    out = aes_cbc_encrypt(key, iv, pt)
    assert out[:32].hex() == "7649abac8119b246cee98e9b12e9197d" "5086cb9b507219ee95db113a917678b2"
    for n in (1, 7, 15, 16, 17, 23, 40):
        msg = os.urandom(n)
        assert aes_cbc_decrypt(key, iv, aes_cbc_encrypt(key, iv, msg)) == msg
    buf = bytearray(b"\x00" + build_frame(0xA187, 3, b"abc", 1)[:9])
    assert pop_frames(buf) == []
    buf += build_frame(0xA187, 3, b"abc", 1)[9:] + build_frame(0xA101, 4, b"", 1)
    assert [parse_frame(f)["command"] for f in pop_frames(buf)] == [0xA187, 0xA101]
    # A food as the scale itself reported it (0x4445), captured by HA-Vesync-BT
    # (tests/test_cns_selected_food_vectors.py): the name, three bytes of
    # reference weight, then the same 33-byte block 0x4444 carries.
    banana = bytes.fromhex("0642616e616e65e803007a03000b0000030000010000000000e500001a00007a00000000000a0000030000")
    name, figures = parse_food(banana, with_daily=True)
    assert name == "Banane" and figures["calories"] == 89.0 and figures["protein"] == 1.1
    assert food_payload(name, figures) == banana[:7] + banana[10:]      # byte for byte, less those three
    assert food_payload("ADD 37 g") == b"\x08ADD 37 g" + bytes(33)
    assert len(food_payload("x" * 40)) == 1 + 20 + 33                    # cut to 20 characters
    assert food_payload("Hühnchen")[0] == 9                               # the length counts bytes
    assert food_payload("", {"calories": 100})[1:4] == bytes.fromhex("e80300")
    # The stored list: an entry is the same food with its place in front and
    # the three reference-weight bytes back in, which is exactly what the
    # scale reported for that banana.
    assert stored_food(3, name, figures) == b"\x03" + banana
    pages = stored_food_pages([(f"Food {i}", {"calories": i}) for i in range(1, 24)])
    assert [p[:3] for p in pages] == [b"\x01\x03\x0a", b"\x02\x03\x0a", b"\x03\x03\x03"]
    assert stored_food_pages([]) == [b"\x01\x01\x00"]
    page, total, back = parse_food_page(pages[2])
    assert (page, total) == (3, 3) and [f["seq"] for f in back] == [21, 22, 23]
    assert back[0]["name"] == "Food 21" and back[0]["calories"] == 21.0 and back[0]["per_g"] == 100.0
    try:
        stored_food_pages([("x", {})] * 51)
        raise AssertionError("51 foods should not fit")
    except ValueError:
        pass
    frame = build_frame(CMD_SET_FOOD, 2, aes_cbc_encrypt(bytes(16), bytes(16), food_payload("ADD 37 g")), 1)
    assert len(frame) == 11 + 48 and sum(frame) & 0xFF == 0xFF            # 42 bytes -> three AES blocks
    m = parse_measurement(bytes.fromhex("01" "fe0600" "0000" "01"))
    assert (m["value"], m["unit"], m["stable"]) == (-17.9, "oz", True)
    print("selftest OK")

# --------------------------------------------------------------------------- live

async def cmd_live(args) -> None:
    from bleak import BleakClient, BleakScanner

    out_path = Path(args.out or f"vsv3_{time.strftime('%Y%m%d_%H%M%S')}.jsonl")
    fh = out_path.open("a")
    t0 = time.time()

    def log(kind: str, **kw):
        fh.write(json.dumps({"t": round(time.time(), 3), "kind": kind, **kw}) + "\n")
        fh.flush()

    def say(msg: str):
        print(f"{time.time() - t0:8.2f}  {msg}", flush=True)

    # 1. Wait for the scale to advertise; its MAC is in the manufacturer data.
    say("waiting for the scale to advertise (wake it if the display is dark)")
    found: asyncio.Future = asyncio.get_running_loop().create_future()

    def on_adv(dev, adv):
        if dev.address.lower() == args.address.lower() and not found.done():
            found.set_result((dev, adv))

    scanner = BleakScanner(detection_callback=on_adv)
    await scanner.start()
    try:
        dev, adv = await asyncio.wait_for(found, timeout=args.wait)
    except asyncio.TimeoutError:
        sys.exit("scale never advertised")
    finally:
        await scanner.stop()
    mfr = bytes((adv.manufacturer_data or {}).get(COMPANY_ID, b""))
    if args.mac:
        mac_rev = bytes.fromhex(args.mac.replace(":", ""))[::-1]
    elif len(mfr) >= 7:
        mac_rev = mfr[1:7]
    else:
        sys.exit(f"no MAC in manufacturer data ({mfr.hex(' ')}); pass --mac AA:BB:CC:DD:EE:FF")
    say(f"adv mfr data {mfr.hex(' ')} -> MAC {mac_rev[::-1].hex(':')}")
    log("adv", hex=mfr.hex(" "), mac=mac_rev[::-1].hex(":"), rssi=adv.rssi)

    rx = bytearray()
    session = {"k1": None, "iv": None, "seq": 0, "n": 0}
    waiting: dict[tuple[int, int], asyncio.Future] = {}
    gone = asyncio.Event()

    def on_notify(_char, data: bytearray):
        log("rx_raw", hex=bytes(data).hex(" "))
        rx.extend(data)
        for raw in pop_frames(rx):
            f = parse_frame(raw)
            payload, err = f["payload"], None
            if f["key_type"] == 1 and payload:
                try:
                    payload = aes_cbc_decrypt(session["k1"], session["iv"], payload)
                except Exception as e:  # noqa: BLE001
                    err = str(e)
            session["n"] += 1
            if f["command"] == CMD_MEASUREMENT and not err and len(payload) >= 7:
                session["unit"] = int.from_bytes(payload[4:6], "little")
            log("frame", dir="rx", command=f"{f['command']:04x}", flags=f["flags"], seq=f["seq"],
                key_type=f["key_type"], checksum_ok=f["checksum_ok"], frame=raw.hex(" "),
                payload=payload.hex(" "), error=err)
            fut = waiting.get((f["command"], f["seq"]))
            if f["flags"] & 0x10 and fut and not fut.done():
                fut.set_result(payload)
                continue
            say(f"<- {f['command']:04X} " + (f"UNDECRYPTED {err}" if err else describe(f["command"], payload)))

    async def request(client, ch, command: int, payload: bytes, key_type: int, iv=None, timeout=8.0):
        seq = session["seq"]
        session["seq"] = (seq + 1) & 0xFF
        body = payload
        if key_type == 1 and payload:
            body = aes_cbc_encrypt(session["k1"], iv if iv is not None else session["iv"], payload)
        frame = build_frame(command, seq, body, key_type)
        fut = asyncio.get_running_loop().create_future()
        waiting[(command, seq)] = fut
        log("frame", dir="tx", command=f"{command:04x}", seq=seq, key_type=key_type,
            frame=frame.hex(" "), payload=payload.hex(" "))
        say(f"-> {command:04X} {payload.hex(' ')}")
        size = max(20, min(ch.max_write_without_response_size, client.mtu_size - 3))
        for i in range(0, len(frame), size):
            await client.write_gatt_char(ch, frame[i:i + size], response=False)
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            waiting.pop((command, seq), None)

    async with BleakClient(dev, timeout=args.timeout, disconnected_callback=lambda _c: gone.set()) as client:
        t_conn = time.time()
        say(f"connected, MTU {client.mtu_size}")
        log("meta", note="connected", mtu=client.mtu_size)
        ch = client.services.get_characteristic(WRITE_UUID)
        await client.start_notify(NOTIFY_UUID, on_notify)

        # 2. 0x4201: tiny Diffie-Hellman, in the clear.
        rng = random.SystemRandom()
        prime = next(p for p in iter(lambda: rng.randint(40000, 46340), None) if is_prime(p))
        base, private = rng.randint(10, 100), rng.randint(5, 20)
        public = pow(base, private, prime)
        payload = (int(time.time()).to_bytes(4, "little") + bytes([timezone_byte(), 6]) + mac_rev
                   + prime.to_bytes(2, "little") + bytes([base]) + public.to_bytes(2, "little"))
        try:
            resp = await request(client, ch, CMD_KEY, payload, key_type=0)
        except asyncio.TimeoutError:
            sys.exit("no reply to 0x4201 (wrong MAC, or this firmware speaks something else)")
        say(f"<- 4201 reply {resp.hex(' ')}")
        if len(resp) < 10 or resp[0] != 0 or resp[2:8] != mac_rev:
            sys.exit("0x4201 refused or MAC mismatch; stopping before the bind")
        device_public = int.from_bytes(resp[8:10], "little")
        shared = pow(device_public, private, prime)
        session["k1"] = derive_k1(shared, mac_rev)
        session["iv"] = os.urandom(16)
        # Enough to recompute this session by hand; none of it outlives the connection.
        log("session", prime=prime, base=base, private=private, public=public,
            device_public=device_public, shared=shared, k1=session["k1"].hex(), iv=session["iv"].hex())

        # 3. 0x4202: hand over the session IV, encrypted under K1 with a zero IV.
        try:
            resp = await request(client, ch, CMD_BIND, bytes([12]) + mac_rev + bytes([16]) + session["iv"],
                                 key_type=1, iv=bytes(16))
        except asyncio.TimeoutError:
            sys.exit("no reply to 0x4202")
        say(f"<- 4202 reply {resp.hex(' ')}")
        if not resp or resp[0] != 0:
            sys.exit("bind refused")
        say(f"session up {time.time() - t_conn:.2f}s after connect; listening {args.seconds:.0f}s")
        log("meta", note="session up", handshake_s=round(time.time() - t_conn, 3))

        if args.task_a:
            await task_a(lambda cmd, pl=b"", timeout=3.0: request(client, ch, cmd, pl, 1, timeout=timeout),
                         session, say, args.task_a)
        if args.query:
            resp = await request(client, ch, CMD_STATUS, b"", key_type=1)
            say(f"<- A188 {describe(CMD_STATUS, resp)}  [{resp.hex(' ')}]")
        if args.tare is not None:
            await asyncio.sleep(args.tare)
            resp = await request(client, ch, CMD_TARE, b"", key_type=1)
            say(f"<- A185 tare reply {resp.hex(' ')}")
        if getattr(args, "foods_action", None):
            async def read_list() -> list[dict]:
                foods, page, pages = [], 1, 1
                while page <= pages and page <= 6:
                    resp = await request(client, ch, CMD_QUERY_FOODS, bytes([page]), key_type=1, timeout=8.0)
                    _, pages, got = parse_food_page(resp)
                    foods += got
                    page += 1
                return foods

            before = await read_list()
            say(f"the scale holds {len(before)} foods: " + ", ".join(f["name"] for f in before))
            if args.backup:
                Path(args.backup).write_text(json.dumps(before, indent=1, ensure_ascii=False))
                say(f"saved to {args.backup}")
            if args.foods_action == "set":
                for n, body in enumerate(stored_food_pages(args.new_foods), 1):
                    try:
                        resp = await request(client, ch, CMD_SET_ALL_FOODS, body, key_type=1, timeout=4.0)
                        say(f"<- 4440 page {n} reply [{resp.hex(' ')}]")
                    except asyncio.TimeoutError:
                        say(f"   4440 page {n}: no reply")
                    await asyncio.sleep(0.3)
                after = await read_list()
                say(f"now {len(after)} foods: " + ", ".join(f["name"] for f in after))
                want = [name[:FOOD_NAME_CHARS] for name, _ in args.new_foods]
                say("the list on the scale matches" if [f["name"] for f in after] == want
                    else "THE LIST ON THE SCALE DOES NOT MATCH what was sent")
        if getattr(args, "food", None):
            # One named command (0x4444) with the given values and nothing
            # else: no other opcode is sent from here.
            for i, (name, figures) in enumerate(args.food):
                if i:
                    await asyncio.sleep(args.every)
                try:
                    resp = await request(client, ch, CMD_SET_FOOD, food_payload(name, figures),
                                         key_type=1, timeout=3.0)
                    say(f"<- 4444 reply [{resp.hex(' ')}] after {name!r}")
                except asyncio.TimeoutError:
                    say(f"   4444 {name!r}: no reply (the reference treats one as optional)")

        try:
            await asyncio.wait_for(gone.wait(), timeout=args.seconds)
            say(f"** scale disconnected after {time.time() - t_conn:.1f}s **")
            log("disconnect", after_s=round(time.time() - t_conn, 1))
        except asyncio.TimeoutError:
            pass
    fh.close()
    print(f"{session['n']} frames -> {out_path}")

async def task_a(req, session, say, out_path: str) -> None:
    """Handoff 2, task A: does the host's set-unit work, and the standby timeout?
    Leaves the scale in grams. Results go to a JSON file."""
    res: dict = {"when": time.strftime("%Y-%m-%d %H:%M:%S")}

    async def ask(cmd, payload=b""):
        try:
            r = await req(cmd, payload)
            return r.hex(" ") if r else ""
        except asyncio.TimeoutError:
            return None                      # None = the scale never answered

    async def unit_after(code: int, wait=1.5):
        reply = await ask(0xA180, code.to_bytes(2, "little"))
        await asyncio.sleep(wait)
        return {"sent": f"{code:04x}", "reply": reply, "streamed_unit": f"{session.get('unit', -1):04x}",
                "query": await ask(0xA181)}

    def save():
        Path(out_path).write_text(json.dumps(res, indent=2))

    await asyncio.sleep(0.5)
    res["status_before"] = await ask(CMD_STATUS)
    res["battery"] = await ask(0xA100)
    res["unit_before"] = f"{session.get('unit', -1):04x}"
    res["unit_query_before"] = await ask(0xA181)
    save()
    # Flip away from grams first, or "set grams" on a scale already in grams proves nothing.
    res["set_oz"] = await unit_after(0x0000)
    res["set_g"] = await unit_after(0x0002)
    res["set_unit_works"] = res["set_oz"]["streamed_unit"] == "0000" and res["set_g"]["streamed_unit"] == "0002"
    save()
    res["standby_before"] = await ask(0xA102)
    res["set_standby_300_reply"] = await ask(0xA104, (300).to_bytes(2, "little"))
    await asyncio.sleep(0.3)
    res["standby_after"] = await ask(0xA102)
    res["set_standby_works"] = res["standby_after"] is not None and res["standby_after"].startswith("2c 01")
    res["status_after"] = await ask(CMD_STATUS)
    save()
    say(f"task A: {json.dumps(res)}")

# --------------------------------------------------------------------------- show

def cmd_summary(args) -> None:
    t0 = None
    for line in Path(args.capture).read_text().splitlines():
        r = json.loads(line)
        t0 = t0 or r["t"]
        if r["kind"] == "frame":
            payload = bytes.fromhex(r["payload"].replace(" ", ""))
            arrow = "<-" if r["dir"] == "rx" else "->"
            print(f"{r['t'] - t0:8.2f} {arrow} {r['command'].upper()} [{r['payload']}]  "
                  f"{describe(int(r['command'], 16), payload)}")
        elif r["kind"] in ("meta", "disconnect", "adv"):
            print(f"{r['t'] - t0:8.2f}    {r['kind']} {({k: v for k, v in r.items() if k not in ('t', 'kind')})}")

def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("selftest")
    l = sub.add_parser("live")
    l.add_argument("address"); l.add_argument("-o", "--out")
    l.add_argument("--seconds", type=float, default=120)
    l.add_argument("--wait", type=float, default=120, help="how long to wait for an advertisement")
    l.add_argument("--timeout", type=float, default=20)
    l.add_argument("--mac", help="override the MAC taken from the advertisement")
    l.add_argument("--task-a", metavar="RESULT_JSON", help="test set-unit and standby; write results here")
    l.add_argument("--query", action="store_true", help="also send the 0xA188 status query")
    l.add_argument("--tare", type=float, metavar="AFTER_S", help="send tare (0xA185) this many seconds in")
    s = sub.add_parser("summary"); s.add_argument("capture")

    def display_parser(name: str, helptext: str):
        d = sub.add_parser(name, help=helptext)
        d.add_argument("address")
        d.add_argument("-o", "--out")
        d.add_argument("--seconds", type=float, default=20, help="how long to keep listening afterwards")
        d.add_argument("--wait", type=float, default=120)
        d.add_argument("--timeout", type=float, default=20)
        d.add_argument("--mac")
        d.add_argument("--every", type=float, default=1.0, help="seconds between texts when there are several")
        d.add_argument("--tare-first", action="store_true",
                       help="zero the scale first, so its figures count what is added from now")
        d.add_argument("--clear", action="store_true", help="finish by sending an empty food")
        return d

    fd = display_parser("foods", "read, or replace, the list of foods the scale's arrow keys step through")
    fd.add_argument("action", choices=["list", "set"])
    fd.add_argument("file", nargs="?", help="for `set`: a foods file (see baking_foods.json)")
    fd.add_argument("--backup", help="write the list the scale holds now to this file first")
    sh = display_parser("show", "put text on the scale's screen, as the name of the food being weighed")
    sh.add_argument("text", nargs="+", help="up to 20 characters; several are shown one after another")
    for key in NUTRIENTS:
        sh.add_argument(f"--{key.replace('_', '-')}", type=float, metavar="PER_100G", default=None)
    sn = display_parser("show-number", "show a number as the scale's kcal figure")
    sn.add_argument("number", type=float, help="what the kcal figure should read with `--at` grams on the scale")
    sn.add_argument("--at", type=float, default=100.0,
                    help="the weight at which it reads that (the scale scales the figure by weight)")
    sn.add_argument("--label", default="", help="text to show with it")
    args = p.parse_args()
    if args.cmd == "selftest":
        cmd_selftest(args)
    elif args.cmd == "summary":
        cmd_summary(args)
    elif args.cmd == "foods":
        if args.action == "set":
            if not args.file:
                sys.exit("foods set needs a file")
            args.new_foods = load_foods(args.file)
        args.foods_action, args.food, args.query, args.task_a, args.tare = args.action, None, True, None, None
        asyncio.run(cmd_live(args))
    elif args.cmd in ("show", "show-number"):
        if args.cmd == "show":
            figures = {k: getattr(args, k) for k in NUTRIENTS if getattr(args, k) is not None}
            foods = [(text, figures) for text in args.text]
        else:
            # kcal shown = calories per 100 g x weight / 100
            foods = [(args.label, {"calories": args.number * 100.0 / args.at})]
        if args.clear:
            foods.append(("", {}))
        args.food, args.query, args.task_a = foods, True, None
        args.tare = 0.5 if args.tare_first else None
        asyncio.run(cmd_live(args))
    else:
        asyncio.run(cmd_live(args))

if __name__ == "__main__":
    main()
