# Box node

A Seeed XIAO ESP32-S3 Sense inside the proofing box. Every thirty seconds it
reads the air (an SHT45: temperature and humidity) and five DS18B20 probes
standing in the jars and the dough; every five minutes it photographs the
jars. It tells Zakvaska all of it and is told nothing back.

```
 SHT45 (air) --I2C---->
 5 x DS18B20 --1-Wire-> box node --Wi-Fi, HTTP--> Zakvaska
 OV5640 (Sense board)->          --USB serial---> (a bridge, when there is no Wi-Fi)
```

This is station 2. Station 1 is [`../counter-node/`](../counter-node/README.md),
and the two share a toolchain and a way of doing things, not code.

## Status

| | |
|---|---|
| Pure code (`lib/boxnode/`) | 26 host tests pass: the SHT45's checksum against the datasheet's example, its conversions, probe names, base64, CRC-32, chunking, and every line and POST body as text |
| Builds | `xiao_esp32s3`, with Wi-Fi (the default) and with `-DUSE_WIFI=0` |
| Run on a board | **never**. Not flashed, not wired, no sensor has answered it and no photograph has been taken. Everything under `src/` is untried. |
| Zakvaska's side | not this folder's business; the two paths it POSTs to are below |

What only a board can show: that the camera starts and a 1600x1200 frame
comes out, how big it is and how long the POST takes; that five probes on
one pin read through whatever length of cable the box needs; that the
camera's warmth does not reach the SHT45; and that a photograph survives the
serial line whole.

## Wiring

| Part | To | Notes |
|---|---|---|
| SHT45: SDA | D4 (GPIO 5) | I2C, address 0x44. Breakout boards carry their own pull-ups. |
| SHT45: SCL | D5 (GPIO 6) | |
| SHT45: VIN, GND | 3V3, GND | |
| DS18B20 x 5: data | D2 (GPIO 3) | all five on the one pin, with **one 4.7 k resistor from the data line to 3V3**. Without it nothing on the bus answers. |
| DS18B20 x 5: VDD, GND | 3V3, GND | three wires each. Parasite power (two wires) is not supported: the node does not hold the line up through a conversion. |
| Camera (OV5640) | the Sense board's own connector | nothing to wire. Its pins are in `include/pins.h` because the driver must be told, not because they can be moved. |

The light pad behind the jars is a separate thing with its own supply and its
own switch. This node does not drive it and does not know whether it is on. Nor
does it drive the heater: that is a smart plug, switched by Zakvaska over the
network.

A probe is known by the 64-bit address made into it, sixteen hex digits such
as `28ff641e0f3c4a11`. Which jar each one stands in is Zakvaska's to know. The
bus is searched at boot and again every minute, so a probe can be plugged in
while it runs. Nothing is ever written to a probe.

## Build and flash

PlatformIO, from this folder, with the toolchain counter-node already uses
(`firmware/.pio-core/`, several GB on a first build).

```bash
python3 -m venv ../.venv && ../.venv/bin/pip install platformio esptool pyserial
../.venv/bin/pio test -e native            # the pure code, on this computer
cp include/secrets.h.example include/secrets.h    # then fill it in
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

Without Wi-Fi, no `secrets.h` is needed:

```bash
PLATFORMIO_BUILD_FLAGS="-DUSE_WIFI=0" ../.venv/bin/pio run -e xiao_esp32s3
```

## What it prints

One JSON object per line, 115200 baud, over the board's own USB port, whether
or not there is Wi-Fi.

```
{"type":"hello","node":"box-node","fw":"0.1.0","board":"xiao_esp32s3","camera":"ok","sht45":"ok","probes":5}
{"type":"box","device":"box-node","ts":1805,"air_c":24.31,"rh":61.20,"probes":{"28ff641e0f3c4a11":24.06,"28ff0a00b201009c":23.90}}
{"type":"status","state":"wifi_up","ts":2950}
{"type":"status","state":"posted","what":"reading","code":200,"ts":1870}
{"type":"status","state":"posted","what":"image","code":200,"ts":16420}
{"type":"status","state":"probes","count":4,"ts":60012}
```

- **hello**: once, at boot, with what was found then.
- **box**: one per reading. `air_c` and `rh` are left out if the SHT45 did not
  answer or its checksum was wrong. `probes` holds only the probes that read:
  one that answers -127 (not there) or exactly 85.00 (its power-on value,
  before a first conversion) is left out. Every figure has two decimals.
- **status**: for whoever is watching the port. A state is said when it
  changes, not every time: `wifi_up` / `wifi_down`; `posted` / `post_failed`
  with `what` (`reading` or `image`) and the HTTP `code` (negative when
  nothing answered); `sht45_ok` / `sht45_absent`; `probes` with the new
  `count`; `camera_ok` / `camera_absent`; `image_dropped`.
- `ts` is milliseconds since the board started. It has no clock; whoever
  receives a reading records the real time.

With `-DUSE_WIFI=0` each photograph goes down the same port:

```
{"type":"image","id":1,"bytes":183422,"chunks":60}
{"type":"chunk","id":1,"i":0,"b64":"/9j/4AAQSkZJRg..."}
   ... one line per chunk, in order, 3072 raw bytes each but the last ...
{"type":"image_end","id":1,"crc":"0a1b2c3d"}
```

`crc` is the CRC-32 of the raw JPEG (zlib's), eight lower-case hex digits. The
chunks go out one per pass of the loop so the sensors are not held up, which
means **a `box` or `status` line can arrive between two chunks**; put the
photograph together by `id` and `i`, not by what is next on the line. If the
host stops reading part way, the node gives the photograph up and says
`image_dropped`: there is no `image_end`, and a new `image` line means the old
one is not coming.

## What it POSTs

With Wi-Fi (the default), to `ZAKVASKA_URL` from `secrets.h`:

| | |
|---|---|
| `POST /api/sensors/box` | `Content-Type: application/json`. The body is the `box` line without `type`: `{"device":"box-node","ts":1805,"air_c":24.31,"rh":61.20,"probes":{"28ff641e0f3c4a11":24.06}}` |
| `POST /api/sensors/box/image` | `Content-Type: image/jpeg`, `X-Device: box-node`. The body is the JPEG, nothing around it. |

Both carry `X-Device`. Anything in the 200s counts as taken. Nothing is
queued: a reading that could not be posted is gone (it was still printed), and
the next one goes in thirty seconds. A photograph is not taken at all while
Wi-Fi is down, and is taken as soon as it is back.

## How it behaves

- **It only reports.** There is no command of any kind: the firmware never
  reads the serial port, runs no web server, takes no update over the air and
  listens on nothing. The only way to change what it does is to flash it.
- Nothing waits. The SHT45 and the probes are asked together and read 0.8 s
  later; the loop carries on in between. HTTP gives up after 1.5 s to connect
  and 2 s for a reading (8 s for a photograph), so a Zakvaska that is switched
  off costs a few seconds a minute and no readings on the serial port.
- Wi-Fi comes back by itself, and is asked for again every 20 s if the network
  was not there at boot.
- The camera takes two frames and throws them away before the one it keeps, so
  the exposure has settled. If it does not start (a XIAO with no Sense board,
  or no PSRAM) the hello line says `"camera":"absent"`, the sensors carry on,
  and it is tried again every three minutes.
- USB serial never blocks: with nobody listening, lines are dropped.

## Layout

| | |
|---|---|
| `lib/boxnode/src/sht45.*` | the SHT45's checksum and conversions. Plain C++, no Arduino. |
| `lib/boxnode/src/probes.*` | a probe's name from its ROM, and whether what it said is a temperature |
| `lib/boxnode/src/encode.*` | base64, CRC-32, chunk arithmetic |
| `lib/boxnode/src/boxline.*` | every line and the POST body, from plain values |
| `src/main.cpp` | when things happen |
| `src/sensors.cpp` | I2C and 1-Wire, never blocking |
| `src/camera.cpp` | the OV5640 through `esp_camera.h` |
| `src/transport.cpp` | serial lines, Wi-Fi and the two POSTs |
| `include/pins.h` | the only board-specific code |
| `include/config.h` | compile-time switches: intervals, frame size and JPEG quality, `USE_WIFI`, `USE_CAMERA` |
| `test/test_native/` | host tests |

The SHT45 driver is this project's own (one command, six bytes). The probes
use OneWire 2.3.8 and DallasTemperature 4.0.4; the camera driver comes with
the Arduino core.
