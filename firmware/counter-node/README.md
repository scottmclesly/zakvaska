# Counter node

An ESP32 that sits by the kitchen scale, reads it over Bluetooth, reads the
NFC tag on whichever jar is on the counter, and tells Zakvaska both.
Milestone 1 was the scale; milestone 2 is the tag reader; 0.5.0 adds Wi-Fi:
the node is given a network over USB, posts its lines straight to Zakvaska,
and takes new firmware over USB or Wi-Fi, going back by itself if a new
image does not work.

```
Cosori scale --BLE--> counter node --USB serial--> tools/counter-bridge --HTTP--> Zakvaska
 PN532 (tags) --I2C-->              \--Wi-Fi: POST /api/nodes/lines------------->
```

One route at a time: while its posts succeed the node does not print its
event lines on USB.

The scale's protocol is in [`docs/cosori-protocol.md`](../../docs/cosori-protocol.md).
Everything about Wi-Fi, pairing and firmware is a contract with the app:
[`docs/node-protocol.md`](../../docs/node-protocol.md). This firmware is the
node's side of it.

## Status

| | |
|---|---|
| Protocol code (`lib/vsv3/`) | 26 host tests pass, and two real captures replay through it with no undecodable frame |
| Host tests | 104 in all (`pio test -e native`): the scale's protocol, the tag reader and its UART framing, the guard on host lines (sticker lines included), NDEF layouts, the LED stick, and the node protocol's logic (`lib/nodeproto/`) |
| Builds | `esp32s3` (the counter node), `esp32c6` (a XIAO ESP32-C6 on a Grove Base, with its own 4 MB table), `xiao_esp32c5`, and the two test-only `*_badimage` images. `esp32c3` still compiles, but its board has 4 MB of flash and the 8 MB table. |
| 0.6.0 (tap tag, LED stick, gift stickers, PN532 over UART) | **built and host-tested only.** Not yet run: the C6 at all, the UART reader, the ST25DV64, the stick, writing a sticker. |
| Run on a board | 0.4.2 on an ESP32-S3 since 2026-11-30: finds the scale, does the handshake, reported a nickel as 5.0 g and the empty platform as 0.0 g, and notices the scale switching off. |
| 0.5.0 (Wi-Fi, provisioning, OTA, rollback) | **built and host-tested only. None of it has run on a board yet**: not joining a network, not a post, not an update, not a rollback, and not BLE and Wi-Fi sharing the radio. |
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

Use `-e esp32s3` for the counter node's S3 and `-e xiao_esp32c5` for the XIAO
ESP32-C5.

**0.5.0 has its own partition table** (`partitions_zk.csv`: two 3 MB app
slots, 8 MB flash, frozen). A node coming from 0.4.x (`huge_app`) needs one
full flash over USB, bootloader, table and all, which is what `-t upload`
does; what was in its NVS is lost. After that, updates go into the spare
slot and nothing ever erases NVS.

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

- **status** also carries the Wi-Fi side: `wifi_up` (with `ip`), `wifi_down`,
  `idle`, `route` (with `route`: `wifi` or `usb`), `unpaired`, `forgotten`,
  `ota_start` / `ota_done` / `ota_failed` (with `error`), `image_valid`,
  `rollback`.

Send the line `tare` to the port to zero the scale. `send 4444 <hex> <sum>` and
`send 4440 <hex> <sum>` (the sum of the payload's bytes, two hex digits; a
line that does not add up is refused) pass one command on to the scale: the food shown on its
screen, and its stored food menu. Those two opcodes and no others; the
payload layouts are in the protocol doc under "Display commands".

## Commands on USB

A line that is a JSON object with `"cmd"` gets exactly one reply line with
`"re"`. The plain lines above (`tare`, `send ...`) work as before, through
the same guard. A command line may be 8 kB.

| | |
|---|---|
| `{"cmd":"hello"}` | who it is: firmware, chip, MAC, Wi-Fi state, route, slot, whether the image is still pending. Never a password or the token. |
| `{"cmd":"scan"}` | the networks in sight, strongest first, at most 24, within 8 s |
| `{"cmd":"provision",...}` | a network (tried **before** it is stored), the server's address and id, and the token. Up to three networks are kept. |
| `{"cmd":"forget"}` | wipes the networks, the server and the token (the `zk_net` NVS namespace and nothing else). Holding **BOOT for 5 s** does the same. |
| `ota_begin` / `ota_chunk` / `ota_end` | new firmware in 4096-byte pieces, a window of them at a time |

Fields, limits and errors are in `docs/node-protocol.md`. Passwords and the
token are stored in NVS and are never printed, logged or said back.

## Wi-Fi

- At boot, and whenever the link drops, it tries its stored networks,
  strongest in sight first (then any not in sight, most recent first, which
  is what finds a hidden one). Three rounds without joining and it goes
  `idle`; then one round every ten minutes, and at once on `provision`.
  There is never an access point of its own.
- It is `zakvaska-counter.local` and advertises `_zakvaska-node._tcp`. It
  serves nothing.
- It finds Zakvaska by browsing `_zakvaska._tcp` for the instance whose TXT
  `id` is the `server_id` it was given, and takes the address and the port
  from the answer: on joining, and again after every third post with no
  answer. Only if nobody with that id answers does it use the stored
  `server_url`. Nothing it finds is written to flash.
- Lines waiting go together every 200 ms to `POST /api/nodes/lines` on one
  kept-alive connection; with nothing to say, an empty post every 10 s.
  Commands in the answer (`tare`, `send ...`) go through the same guard as
  USB's, and only that: the server cannot provision, forget or flash by this
  road. Three posts in a row with no 2xx and the route is USB again: what
  was waiting is printed (stale `live` lines left out) and a post is tried
  every 10 s. A 401 stops posting for a minute.
- **None of this is in the scale's way.** Wi-Fi, mDNS and HTTP run in a task
  of their own (`src/net.cpp`); the loop that reads the scale only puts
  lines in a queue. If the queue fills, `live` lines are dropped first.
- **One radio.** While looking for the scale it listens for 45 ms in every
  150 ms (it was 60 in 100) so that Wi-Fi gets the rest. Once the scale is
  connected there is no scan.

## Firmware updates

Two slots (`ota_0`, `ota_1`); an update is written to the one not running.
Over USB it comes in pieces; over Wi-Fi the node fetches it when the answer
to a post offers one. Either way the slot is read back, and only if its
SHA-256 is the one promised is it made the slot to boot.

A new image boots *pending*. It keeps itself only after it has joined Wi-Fi
and had a 2xx from Zakvaska (with no network stored: after answering a
`hello`). Five minutes without that and it says `rollback` and the
bootloader goes back to the image before. Restarting or losing power while
still pending also goes back: that is the bootloader's rule, not this
firmware's. An image flashed whole by esptool is never pending.

`-e esp32s3_badimage` (and `-e xiao_esp32c5_badimage`) build an image for
watching that happen: the same firmware, calling itself `0.5.3-bad`, that
never keeps itself and gives up after 45 s. It is never part of a release.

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
| `lib/nodeproto/` | the node protocol's logic, plain C++: the JSON commands and their limits (`nodecmd`), the three networks and giving up (`netpolicy`), the line queue and the route (`linequeue`), the pieces of an update and proving an image (`otaflow`), the server's address, the browse and the headers (`nodehttp`), a small JSON reader and SHA-256 |
| `src/main.cpp` | the scale (BLE), the USB port, the BOOT button |
| `src/out.cpp` | every line the node says, and which route it takes |
| `src/net.cpp` | the Wi-Fi task: NVS, joining, mDNS, posts, the Wi-Fi update |
| `src/ota.cpp` | the spare slot, the USB update, keeping or rolling back an image |
| `src/nfc.cpp` | the PN532, never blocking: polls, presence, and writing a gift sticker |
| `src/pn532_link.cpp` | how bytes reach the PN532: I2C (the S3) or UART (the C6), per board |
| `src/bus.cpp` | the I2C bus, and the boot check for the ST25DV64 tap tag |
| `src/st25dv.cpp` | the phone tap tag: its one link to the notebook's `/tap`, written only where it differs |
| `src/leds.cpp` | the LED stick (10 x WS2813 on the RMT), capped at `LED_BRIGHTNESS` |
| `lib/ndef/` | one NDEF link record, laid out for an NTAG215 or an ST25DV. Plain C++. |
| `lib/ledbar/` | `led ...` lines into ten colours. Plain C++. |
| `partitions_zk.csv` | the partition table for 8 MB boards. Frozen. |
| `partitions_zk_4mb.csv` | the table for the 4 MB XIAO C6. Frozen from its first flash. |
| `include/pins.h`, `include/pins/` | the only board-specific code: one file per target, with the Grove port map for the C6 |
| `include/config.h` | compile-time switches |
| `test/test_native/` | host tests |
| `tools/replay.py` | run a capture from `tools/scale-re` through `lib/vsv3` on this computer |

## The tag reader

A PN532 board on I2C, set to I2C on its mode switches (SEL0 on, SEL1 off;
"10"). Four wires: 3.3 V, ground, SDA, SCL. The IRQ and reset pins are not
used. On the ESP32-S3 the node runs on, SDA is GPIO 21 and SCL is GPIO 38;
the other boards' pins are in `include/pins.h` and have not been tried.

It reads ISO 14443-A tags (NTAG stickers, MIFARE cards) and reports only
their UID. The RF field is kept on: the chip switches it off whenever a poll
finds nothing (NXP UM0701, RFConfiguration MaxRetries), and a passive tag in
a field that is only ever switched on for the poll itself has no time to
power up and is missed, while a self-powered emulator (a Flipper, a phone)
still answers. So the field is switched on again after every empty poll, and
a poll makes three tries, not two. Two can be on the reader at once, each arriving and leaving on its
own: a jar sitting on it while an ingredient's tag is tapped. Build with `-DUSE_NFC=0` to leave
the reader out.

**On the XIAO ESP32-C6** the reader is a Seeed Grove NFC in its factory UART
(HSU) mode, unsoldered, on the Grove Base's UART port (D6 TX = GPIO 16, D7 RX =
GPIO 17, UART1 at 115200, the rate Seeed's own `PN532_HSU` uses). It is woken
with `55 55 00...` before the first command and after it stops answering. The
C6's `Serial` is its own USB, so the two never meet; the boot ROM's banner,
which goes out on GPIO 16 at every reset, is drained by the wake-up. Every
frame, poll and sticker above the transport is the same code for both.

**A gift sticker** is the one thing ever written by the reader (`sticker`
lines, from the app). Only to the tag with the UID asked for, only if it
answers selection as an NTAG (SAK 00, seven-byte UID: never a MIFARE Classic
fob), only if its capability container says a writeable NTAG215, from page 4,
never pages 0 to 3 or past 129, never locked, and read back whole before it
says `ok`.

## The tap tag and the LED stick

The **ST25DV64** (Grove NFC Tag) is alone on the I2C bus on the C6 and may
share it with the PN532 on the S3. At boot the node checks it answers at 0x53
and 0x57 and says so (`{"type":"i2c","device":"st25dv64","state":"present"}`
or `"missing"`); the reader is checked on its own transport. The tag holds one
NDEF link, `http://<server as last reached>/tap`, written when the address
changes, only the 4-byte blocks that differ, then read back.

The **LED stick** (Grove RGB LED Stick, 10 x WS2813 Mini) is on the C6's
Grove port D2 (GPIO 2). It shows what the app's `led` lines say, never brighter
than `LED_BRIGHTNESS` (64 of 255), and goes dark if no line has come for
25 s. On the S3 it has no pin yet (`PIN_LED_STICK -1` in `include/pins/esp32s3.h`).

Credit for the protocol: see [NOTICE.md](NOTICE.md).
