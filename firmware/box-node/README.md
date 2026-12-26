# Box node

A Seeed XIAO ESP32-S3 on a Grove Vision AI V2, inside the proofing box. Every thirty seconds it
reads the air (temperature and humidity, from whichever Grove sensor is on
the I2C cable) and five DS18B20 probes
standing in the jars and the dough; every five minutes it photographs the
jars. It tells Zakvaska all of it, and is told nothing back but an update.

```
 air sensor  --I2C---->
 5 x DS18B20 --1-Wire-> box node --Wi-Fi, HTTP--> Zakvaska
 Vision AI V2 --I2C---->          --USB serial---> (a bridge, when there is no Wi-Fi)
 (its camera)
```

This is station 2. Station 1 is [`../counter-node/`](../counter-node/README.md).
The two share a toolchain, the frozen partition table, and the whole of the
Wi-Fi side: `src/net.cpp`, `ota.cpp` and `out.cpp` are the counter node's
(the node protocol, [`docs/node-protocol.md`](../../docs/node-protocol.md)),
over its pure library `nodeproto`, which is linked from
`../counter-node/lib`, not copied.

## Status

| | |
|---|---|
| Pure code (`lib/boxnode/`) | 33 host tests pass: the Sensirion checksum against the datasheet's example, each air sensor's conversions, probe names, base64, CRC-32, chunking, and every line and POST body as text |
| Builds | `xiao_esp32s3`, and `xiao_esp32s3_badimage` (test only: an image that never proves itself, to watch a rollback) |
| Run on a board | Since 2026-12-07 (0.2.0), on the XIAO ESP32-S3 on its Vision AI V2: photographs (640x480, about 14 kB) come over I2C whole, CRC checked. 0.3.1 (2026-12-07): given the home Wi-Fi by Connect, photographs reach Zakvaska over Wi-Fi, and an update over Wi-Fi went through; a bad image sent the same way rolled itself back. No air sensor has been read yet (it was on the Vision AI's Grove port, and 0.3.0 and 0.3.1 did not look for one; 0.3.2 does) and no probe is wired. |
| Zakvaska's side | `app/services/box_node.py`, through `POST /api/nodes/lines` |

What only a board can still show: that five probes on
one pin read through whatever length of cable the box needs; that the
camera's warmth does not reach the air sensor.

## Wiring

| Part | To | Notes |
|---|---|---|
| Grove Vision AI V2 | the XIAO sits on it | It answers on the XIAO's I2C (D4, D5) at 0x62, and also holds 0x28, D2, D3 and D7. Its own Grove port goes to its own chip, **not** to the XIAO: a sensor plugged in there cannot be read. |
| Air sensor, I2C kind: SDA (Grove white) | D4 (GPIO 5) | on the same bus as the Vision AI. Grove modules carry their own pull-ups. |
| Air sensor, I2C kind: SCL (Grove yellow) | D5 (GPIO 6) | |
| Air sensor, DHT22 (one wire): yellow | D1 (GPIO 2) | white left loose |
| Air sensor: VCC (red), GND (black) | 3V3, GND | |
| DS18B20 x 5: data | D0 (GPIO 1) | all five on the one pin, with **one 4.7 k resistor from the data line to 3V3**. Without it nothing on the bus answers. |
| DS18B20 x 5: VDD, GND | 3V3, GND | three wires each. Parasite power (two wires) is not supported: the node does not hold the line up through a conversion. |
| Camera | the Vision AI V2's own CSI connector | nothing to wire on the XIAO. Frames come over I2C (`src/camera_vision.cpp`): the node sends `AT+SENSOR=1,1,2` (640x480) at start and `AT+SAMPLE=1` for each photograph, and gets the JPEG back as base64. Seeed's SSCMA firmware must be on the board (it shipped with it). Build with `-DCAMERA_VISION_AI=0` for a XIAO Sense's OV5640 instead. |

Which air sensor it is is found at boot from what answers on the bus, by
asking each candidate for a reading, and looked for again every minute while
there is none:

| Said as | Sensor | Address | Notes |
|---|---|---|---|
| `sht4x` | SHT40/41/45 | 0x44 / 0x45 | tried first at those addresses |
| `sht3x` | SHT30/31/35 | 0x44 / 0x45 | if an SHT4x's command got no reading |
| `aht20` | AHT20, DHT20 (Grove Temp&Humi V2.0) | 0x38 | |
| `dht22` | DHT22/AM2302 (Grove Temp&Humi Pro) | not I2C: D1 | tried when nothing on I2C answers |

Every command sent is a measurement or a read: nothing is written into a
sensor's settings or calibration. An SCD4x cannot be used: it would share
0x62 with the Vision AI. A DHT11 is refused (its figures are whole numbers in
the same bytes).

The light pad behind the jars is a separate thing with its own supply and its
own switch. This node does not drive it and does not know whether it is on. Nor
does it drive the heater: that is a smart plug, switched by Zakvaska over the
network.

A probe is known by the 64-bit address made into it, sixteen hex digits such
as `28ff641e0f3c4a11`. Which jar each one stands in is Zakvaska's to know. The
bus is searched at boot and again every minute, so a probe can be plugged in
while it runs. Nothing is ever written to a probe.

## Build and flash

PlatformIO, from this folder, with the toolchain counter-node already uses, and its frozen partition table
(`../counter-node/partitions_zk.csv`)
(`firmware/.pio-core/`, several GB on a first build).

```bash
python3 -m venv ../.venv && ../.venv/bin/pip install platformio esptool pyserial
../.venv/bin/pio test -e native            # the pure code, on this computer
../.venv/bin/pio run -e xiao_esp32s3       # build
```

**Check the chip before flashing, and check which board it is.**

```bash
../.venv/bin/python -m esptool --port /dev/cu.usbmodemXXXX chip-id    # must say ESP32-S3
../.venv/bin/pio run -e xiao_esp32s3 -t upload --upload-port /dev/cu.usbmodemXXXX
../.venv/bin/pio device monitor --port /dev/cu.usbmodemXXXX
```

`chip-id` saying ESP32-S3 is necessary and **not enough**: the counter node is
an ESP32-S3 as well, with the same USB id, and this firmware would flash onto
it without complaint and take the scale off the air. Always name the port;
never let the upload pick one. If both are plugged in, unplug the counter
node, or unplug this board and see which port goes away.

Flashed once over USB, it takes every later update over Wi-Fi from
Zakvaska (Settings → Connections, "Update the box node"), or over USB from
the same button when it is plugged in. Its bundle is built with the counter
node's: `python scripts/build_node_firmware.py --node box-node`.

## Wi-Fi

Plugged into the computer on its own, it is connected by Zakvaska's Connect
button, as the counter node is: Zakvaska asks it `hello`, has it scan, hands
it the network and its password, and pairs it with a token. From then on it
finds Zakvaska on the network by its `server_id` (mDNS `_zakvaska._tcp`) and
posts its lines to `POST /api/nodes/lines` without a bridge. The password is
only passed through; it is kept in the node's NVS and nowhere else. Holding
BOOT for five seconds forgets the networks, the server and the token.

An update proves itself (joins Wi-Fi and gets an answer from Zakvaska, or
with no network stored answers a `hello` on USB) within five minutes, or the
board goes back to the image before.

Until it has a network, and whenever Wi-Fi is down long enough, its lines go
down USB instead, for a bridge (`tools/counter-bridge/bridge.py --node box-node`).

## What it prints

One JSON object per line, 115200 baud, over the board's own USB port while it
has no Wi-Fi; the same lines go in Zakvaska's posts when it has.

```
{"type":"hello","node":"box-node","fw":"0.3.1","board":"esp32s3","camera":"ok","air":"sht4x","probes":5}
{"type":"i2c","found":["44"],"ts":488}
{"type":"box","device":"box-node","ts":1805,"air_c":24.31,"rh":61.20,"probes":{"28ff641e0f3c4a11":24.06,"28ff0a00b201009c":23.90}}
{"type":"status","state":"probes","count":4,"ts":60012}
```

- **hello**: once, at boot, on USB only, with what was found then. `air` is the sensor's
  kind from the table above, or `absent`.
- **i2c**: every address that answered on the air sensor's bus, at boot and
  whenever an air sensor is found later. The first thing to read when the
  sensor will not come up.
- **box**: one per reading. `air_c` and `rh` are left out if the air sensor
  did not answer or its checksum was wrong. `probes` holds only the probes that read:
  one that answers -127 (not there) or exactly 85.00 (its power-on value,
  before a first conversion) is left out. Every figure has two decimals.
- **status**: a state is said when it changes, not every time: the Wi-Fi
  side's own (`docs/node-protocol.md`: the route, an update starting or
  failing, a rollback); `air_ok` / `air_absent`; `i2c_stuck` (a line of the bus is held low, so
  no scan is tried: a wiring fault) / `i2c_ok`; `probes` with the new
  `count`; `camera_ok` / `camera_absent`; `image_dropped`.
- `ts` is milliseconds since the board started. It has no clock; whoever
  receives a reading records the real time.

Each photograph goes the same way, as lines:

```
{"type":"image","id":1,"bytes":183422,"chunks":60}
{"type":"chunk","id":1,"i":0,"b64":"/9j/4AAQSkZJRg..."}
   ... one line per chunk, in order, 3072 raw bytes each but the last ...
{"type":"image_end","id":1,"crc":"0a1b2c3d"}
```

`crc` is the CRC-32 of the raw JPEG (zlib's), eight lower-case hex digits. The
chunks go out one per pass of the loop so the sensors are not held up (over
Wi-Fi, only while the post queue has room), which means **a `box` or `status` line can arrive between two chunks**; put the
photograph together by `id` and `i`, not by what is next on the line. If no
piece can go out for a minute (a host that stopped reading, a queue that will
not drain), the node gives the photograph up and says `image_dropped`: there
is no `image_end`, and a new `image` line means the old one is not coming.

## How it behaves

- **It reports, and takes updates.** On USB it answers the node protocol's
  commands (`hello`, `scan`, `provision`, `forget`, an update); over Wi-Fi it
  takes an update when Zakvaska offers one. The lines Zakvaska sends back to
  the counter node are not sent to it, and any that reach it are ignored. It
  runs no web server and listens on nothing.
- Nothing waits. The air sensor and the probes are asked together and read 0.8 s
  later; the loop carries on in between. Joining, posting and updating are
  the Wi-Fi task's, on its own core.
- No photograph is taken within a minute of a USB command, so Connect and
  an update over USB are never left unanswered behind one.
- The camera is asked once every five minutes and the frame takes about a
  second over I2C; the readings wait for it. If the Vision AI does not
  answer, the hello line says `"camera":"absent"`, the sensors carry on, and
  it is tried again every three minutes.
- USB serial never blocks: with nobody listening, lines are dropped.

## Layout

| | |
|---|---|
| `lib/boxnode/src/airsensor.*` | which sensor an address means, what each is asked, its checksums and conversions. Plain C++, no Arduino. |
| `lib/boxnode/src/probes.*` | a probe's name from its ROM, and whether what it said is a temperature |
| `lib/boxnode/src/encode.*` | base64, CRC-32, chunk arithmetic |
| `lib/boxnode/src/boxline.*` | every line and the POST body, from plain values |
| `src/main.cpp` | when things happen |
| `src/sensors.cpp` | I2C and 1-Wire, never blocking |
| `lib/boxnode/src/sscma.*` | the Vision AI's I2C framing and its replies. Plain C++. |
| `src/camera_vision.cpp` | the Vision AI over I2C (the box's camera) |
| `src/camera.cpp` | a Sense board's OV5640 through `esp_camera.h` (`-DCAMERA_VISION_AI=0`) |
| `src/transport.cpp` | readings and photographs into lines, paced |
| `src/out.cpp`, `net.cpp`, `ota.cpp` | the counter node's: where a line goes, Wi-Fi and pairing, updates and rollback |
| `include/pins.h` | the only board-specific code |
| `include/config.h` | compile-time switches: intervals, frame size and JPEG quality, `USE_CAMERA`, `USE_AIR_SENSOR` |
| `test/test_native/` | host tests |

The air sensor drivers are this project's own (one command and one read each). The probes
use OneWire 2.3.8 and DallasTemperature 4.0.4; the camera driver comes with
the Arduino core.
