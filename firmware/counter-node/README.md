# Counter node

An ESP32 that sits by the kitchen scale, reads it over Bluetooth, reads the
NFC tag on whichever jar is on the counter, and tells Zakvaska both.
Milestone 1 was the scale; milestone 2 is the tag reader. No Wi-Fi yet.

```
Cosori scale --BLE--> counter node --USB serial--> tools/counter-bridge --HTTP--> Zakvaska
 PN532 (tags) --I2C-->
```

The scale's protocol is in [`docs/cosori-protocol.md`](../../docs/cosori-protocol.md).

## Status

| | |
|---|---|
| Protocol code (`lib/vsv3/`) | 26 host tests pass, and two real captures replay through it with no undecodable frame |
| Builds | `esp32c3`, `esp32c6`, `esp32s3`, each with and without Wi-Fi |
| Run on a board | on an ESP32-S3 since 2026-11-30: finds the scale, does the handshake, reported a nickel as 5.0 g and the empty platform as 0.0 g, and notices the scale switching off. The C3 and C6 builds have not been flashed. |
| Bridge to Zakvaska | real readings arrive on the home page |

The firmware checks its own crypto at boot and says so in its first line:
`"selftest":"ok"`. Tare from the node, and the set-grams command on finding
the scale in another unit, have not been exercised on hardware.

## Build and flash

PlatformIO, from this folder. The first build downloads several GB of toolchain
into `firmware/.pio-core/`.

```bash
python3 -m venv ../.venv && ../.venv/bin/pip install platformio esptool pyserial
../.venv/bin/pio test -e native       # protocol tests, on this computer
../.venv/bin/pio run -e esp32c3       # build
```

**Check the chip before flashing.** C3, C6 and S3 boards all appear as the same
USB device.

```bash
../.venv/bin/python -m esptool --port /dev/cu.usbmodemXXXX chip-id    # must say ESP32-C3
../.venv/bin/pio run -e esp32c3 -t upload --upload-port /dev/cu.usbmodemXXXX
../.venv/bin/pio device monitor --port /dev/cu.usbmodemXXXX
```

Use `-e esp32c6` for the XIAO ESP32C6 and `-e esp32s3` for an S3.

## What it prints

One JSON object per line, 115200 baud, over the board's own USB port.

```
{"type":"hello","node":"counter-node","fw":"0.4.2","board":"esp32c3","selftest":"ok"}
{"type":"status","state":"scanning","ts":412}
{"type":"status","state":"connecting","ts":20533}
{"type":"status","state":"ready","ts":21390}
{"type":"live","g":431.0,"stable":false,"ts":24710}
{"type":"weight","g":518.0,"stable":true,"ts":25102}
{"type":"tare","ts":31544}
{"type":"weight","g":0.0,"stable":true,"ts":32050}
{"type":"status","state":"scale_off","ts":152880}
```

- **weight**: one per settled reading, in grams. A reading counts once the scale
  has called it stable for 0.4 s, so a brief flicker between two values is not
  reported, and neither is anything while the weight is moving.
- **tare**: the scale was zeroed, by its button or from here.
- **live**: the weight as it moves, about five a second, with the scale's own
  stable flag. This is what the feeding station's gauge follows. Not stored.
- **nfc**: the tag reader answered (`ready`, with the PN532's own firmware
  version) or did not (`absent`; tried again every 10 s).
- **tag** / **tag_gone**: a jar's tag arrived on the reader, or left it. `tag`
  is said again every 5 s while the tag stays. The `uid` is lower-case hex.
- **ack**: whether the scale took a command it was passed (see below).
- **food**: a food chosen on the scale itself, with its arrow keys and SET.
- **status**: for whoever is watching the port; the bridge does not forward it.
  `not_grams` means the scale was found in another unit and has been told to
  switch.
- `ts` is milliseconds since the board started. It has no clock; the bridge
  records the real time.

Send the line `tare` to the port to zero the scale. `send 4444 <hex> <sum>` and
`send 4440 <hex> <sum>` (the sum of the payload's bytes, two hex digits; a
line that does not add up is refused) pass one command on to the scale: the food shown on its
screen, and its stored food menu. Those two opcodes and no others; the
payload layouts are in the protocol doc under "Display commands".

## How it behaves

- It scans for the scale by its advertisement (VeSync's company ID with this
  model's ID, or the name `COSORI Nutrition Scale`). No address is hard-coded;
  the scale's MAC, which the handshake needs, is read from the advertisement.
- The scale switches itself off after its standby time with no weight change and
  stops advertising. The node notices the silence within 3 s, goes back to
  scanning and reconnects when someone wakes the scale: about 2 to 3 s from
  wake to first reading.
- It keeps the scale in grams.

## Layout

| | |
|---|---|
| `lib/vsv3/` | the protocol: frames, handshake, AES, weight decoding, the settled-weight filter. Plain C++, no Arduino. |
| `lib/pn532/` | the tag reader's frames, a tag's UID out of a reply, and arrive/leave from repeated polls. Plain C++. |
| `lib/hostline/` | which lines from the host go on to the scale: two commands, checksummed. Plain C++, and where that guard is tested. |
| `src/main.cpp` | BLE and serial glue |
| `src/nfc.cpp` | the PN532 over I2C, never blocking |
| `include/pins.h` | the only board-specific code |
| `include/config.h` | compile-time switches |
| `test/test_native/` | host tests |
| `tools/replay.py` | run a capture from `tools/scale-re` through `lib/vsv3` on this computer |

## The tag reader

A PN532 board on I2C, set to I2C on its mode switches (SEL0 on, SEL1 off;
"10"). Four wires: 3.3 V, ground, SDA, SCL. The IRQ and reset pins are not
used. On the ESP32-S3 the node runs on, SDA is GPIO 21 and SCL is GPIO 38;
the other boards' pins are in `include/pins.h` and have not been tried.

It reads ISO 14443-A tags (NTAG stickers, MIFARE cards) and reports only
their UID. Two can be on the reader at once, each arriving and leaving on its
own: a jar sitting on it while an ingredient's tag is tapped. Nothing is written to a tag. Build with `-DUSE_NFC=0` to leave
the reader out.

## Wi-Fi (later)

Copy `include/secrets.h.example` to `include/secrets.h`, fill it in and build
with `-DUSE_WIFI=1` (for example `PLATFORMIO_BUILD_FLAGS="-DUSE_WIFI=1" pio run`).
Each weight and tare is then also POSTed straight to Zakvaska's
`/api/sensors/scale` and the bridge is not needed. It compiles; it has never
run.

Credit for the protocol: see [NOTICE.md](NOTICE.md).
