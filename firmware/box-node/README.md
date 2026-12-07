# Box node

A Seeed XIAO ESP32-S3 on a Grove Vision AI V2, inside the proofing box. Every thirty seconds it
reads the air (temperature and humidity, from whichever Grove sensor is on
the I2C cable) and five DS18B20 probes
standing in the jars and the dough; every five minutes it photographs the
jars. It tells Zakvaska all of it and is told nothing back.

```
 air sensor  --I2C---->
 5 x DS18B20 --1-Wire-> box node --Wi-Fi, HTTP--> Zakvaska
 Vision AI V2 --I2C---->          --USB serial---> (a bridge, when there is no Wi-Fi)
 (its camera)
```

This is station 2. Station 1 is [`../counter-node/`](../counter-node/README.md),
and the two share a toolchain and a way of doing things, not code.

## Status

| | |
|---|---|
| Pure code (`lib/boxnode/`) | 31 host tests pass: the Sensirion checksum against the datasheet's example, each air sensor's conversions, probe names, base64, CRC-32, chunking, and every line and POST body as text |
| Builds | `xiao_esp32s3`, with Wi-Fi (the default) and with `-DUSE_WIFI=0` |
| Run on a board | Since 2026-12-07 (0.2.0), on the XIAO ESP32-S3 on its Vision AI V2: photographs (640x480, about 14 kB) come over I2C and down USB whole, CRC checked. The bus is recovered when the Vision AI is left holding it. No air sensor has been read yet (it was on the Vision AI's Grove port) and no probe is wired. |
| Zakvaska's side | not this folder's business; the two paths it POSTs to are below |

What only a board can still show: how long a photograph's POST takes over
Wi-Fi; that five probes on
one pin read through whatever length of cable the box needs; that the
camera's warmth does not reach the air sensor; and that a photograph survives the
serial line whole.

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
{"type":"hello","node":"box-node","fw":"0.2.0","board":"xiao_esp32s3","camera":"ok","air":"sht4x","probes":5}
{"type":"i2c","found":["44"],"ts":488}
{"type":"box","device":"box-node","ts":1805,"air_c":24.31,"rh":61.20,"probes":{"28ff641e0f3c4a11":24.06,"28ff0a00b201009c":23.90}}
{"type":"status","state":"wifi_up","ts":2950}
{"type":"status","state":"posted","what":"reading","code":200,"ts":1870}
{"type":"status","state":"posted","what":"image","code":200,"ts":16420}
{"type":"status","state":"probes","count":4,"ts":60012}
```

- **hello**: once, at boot, with what was found then. `air` is the sensor's
  kind from the table above, or `absent`.
- **i2c**: every address that answered on the air sensor's bus, at boot and
  whenever an air sensor is found later. The first thing to read when the
  sensor will not come up.
- **box**: one per reading. `air_c` and `rh` are left out if the air sensor
  did not answer or its checksum was wrong; `co2_ppm` is there only from an
  SCD4x. `probes` holds only the probes that read:
  one that answers -127 (not there) or exactly 85.00 (its power-on value,
  before a first conversion) is left out. Every figure has two decimals.
- **status**: for whoever is watching the port. A state is said when it
  changes, not every time: `wifi_up` / `wifi_down`; `posted` / `post_failed`
  with `what` (`reading` or `image`) and the HTTP `code` (negative when
  nothing answered); `air_ok` / `air_absent`; `i2c_stuck` (a line of the bus is held low, so
  no scan is tried: a wiring fault) / `i2c_ok`; `probes` with the new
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
- Nothing waits. The air sensor and the probes are asked together and read 0.8 s
  later; the loop carries on in between. HTTP gives up after 1.5 s to connect
  and 2 s for a reading (8 s for a photograph), so a Zakvaska that is switched
  off costs a few seconds a minute and no readings on the serial port.
- Wi-Fi comes back by itself, and is asked for again every 20 s if the network
  was not there at boot.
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
| `src/transport.cpp` | serial lines, Wi-Fi and the two POSTs |
| `include/pins.h` | the only board-specific code |
| `include/config.h` | compile-time switches: intervals, frame size and JPEG quality, `USE_WIFI`, `USE_CAMERA` |
| `test/test_native/` | host tests |

The air sensor drivers are this project's own (one command and one read each). The probes
use OneWire 2.3.8 and DallasTemperature 4.0.4; the camera driver comes with
the Arduino core.
