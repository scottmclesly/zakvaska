# Node protocol: provisioning, pairing and firmware

How a Zakvaska node (the counter node first) gets onto Wi-Fi, proves who it
is, delivers its readings without a bridge, and has its firmware managed.
This file is the contract: the firmware (`firmware/counter-node/`) and the
app (`app/services/node_*.py`, `app/routes/nodes.py`) are both written to it.

Boards: ESP32-S3 (the counter node today, an Espressif border-router board)
and XIAO ESP32-C5 (built, not yet run).

The box node (`firmware/box-node/`, a XIAO ESP32-S3) speaks the same
protocol with the same code, and says `"node":"box-node"` in its `hello`.
Connect pairs whichever node is plugged in, if only one is. Its lines go to
`app/services/box_node.py`: a `box` line is a reading, and `image`, `chunk`
and `image_end` lines are a photograph, put back together across posts. The
answer to its posts carries one `commands` line of its own (`aim`, below),
and an `ota` offer; its bundle is `app/firmware_bundle/box-node/<chip>/`,
and an update for it is not held back by a feed in progress. Both show up on USB as `303a:1001`
(USB-Serial-JTAG), 115200 baud.

The one host line the box node takes from an answer's `commands` is
`aim <seconds>` (0 to 900; more is taken as 900): for that long it
photographs every five seconds and not every five minutes, so the camera
can be aimed by looking. `aim 0` stops it, and it always runs out by
itself. It changes how often a photograph is taken and nothing else; every
other line in `commands` is ignored by the box node.

## 1. USB: JSON lines

The node already prints one JSON object per line (`{"type":...}`) and takes
the plain host lines `tare` and `send <op> <hex> <sum>`. Added: a line that
is a JSON object with `"cmd"` is a command, and gets exactly one reply line
with `"re"` set to the command's name. Replies never have `"type"`, events
never have `"re"`. An unknown command answers `{"re":"<cmd>","ok":false,"error":"unknown"}`.
A command line may be up to 8 kB (an OTA piece).

### hello

    {"cmd":"hello"}
    {"re":"hello","ok":true,"node":"counter-node","fw":"0.5.0","chip":"esp32s3",
     "mac":"aa:bb:cc:dd:ee:ff","state":"online","route":"wifi",
     "ssid":"HomeNet","ip":"192.168.1.23","rssi":-52,
     "server_url":"http://host.local:8420","paired":true,"networks":2,
     "slot":"ota_0","pending":false,"flash_mb":4}

- `state`: `unprovisioned` (no network stored), `connecting`, `online`
  (joined Wi-Fi), `idle` (has networks, gave up for now: see "Giving up").
- `route`: `wifi` when the last post to the server succeeded, else `usb`.
- `ssid`, `ip`, `rssi` only when joined. `server_url` only when set. The
  token and passwords are never said back.
- `slot` is the running partition's label; `pending` is true while a new
  image has not yet proved itself (section 5).
- `mac` is the Wi-Fi station address, lower case with colons. It is the
  node's identity.

### scan

    {"cmd":"scan"}
    {"re":"scan","ok":true,"networks":[{"ssid":"HomeNet","rssi":-48,"ch":6,"secure":true}, ...]}

Visible networks the chip can join, strongest first, each SSID once (its
best RSSI), hidden ones left out, at most 24. Takes up to 8 s. On a
dual-band chip (C5) 5 GHz networks are listed too with their channel; the
host treats channel > 14 as 5 GHz.

### provision

    {"cmd":"provision","ssid":"HomeNet","psk":"...","server_url":"http://host.local:8421","server_id":"k3v9q2xw","token":"..."}
    {"re":"provision","ok":true,"ip":"192.168.1.23","rssi":-50}
    {"re":"provision","ok":false,"error":"auth"}

The node tries the network **before** storing anything. On success it stores
the network in NVS (up to three; a known SSID is replaced, otherwise the
least recently joined is dropped), stores `server_url` and `token`, and
answers. Errors: `auth` (wrong password), `not_found`, `timeout` (20 s),
`bad_request` (missing or over-long field: ssid 1..32 bytes, psk 0 or 8..63,
server_url 8..120 starting `http://`, server_id 0 or 6..32 of `[a-z0-9]`,
token 16..64 of `[A-Za-z0-9_-]`; a server_url whose host is `localhost`,
`127.*`, `0.0.0.0` or `::1` is a bad request, and the app never sends one).
`psk` empty means an open network. A failed provision leaves what was stored
before untouched and the node goes back to it.

`{"cmd":"provision","server_url":"...","server_id":"...","token":"..."}` with
no `ssid` only replaces the server and token (the node must already be joined or have
networks).

### forget

    {"cmd":"forget"}  ->  {"re":"forget","ok":true}

Wipes networks, server_url and token (the `zk_net` NVS namespace only) and
goes to `unprovisioned`. The same as holding BOOT for 5 s.

### ota_begin / ota_chunk / ota_end (section 5)

## 2. On the board

- **BOOT held 5 s** (GPIO 0 on S3, GPIO 28 on C5): the same as `forget`.
  The node says `{"type":"status","state":"forgotten"}`.
- **Giving up.** At boot, and whenever the link drops, the node tries its
  stored networks, strongest visible first. After 3 rounds without joining
  it goes `idle`: radio quiet, USB still answering. It tries again every
  10 minutes, and at once on `provision`. There is never a SoftAP.
- **mDNS**: the node is `zakvaska-counter.local` and advertises
  `_zakvaska-node._tcp` port 80 (TXT `fw`, `mac`). It serves nothing over
  HTTP; the name is there to find it. (`_zakvaska._tcp` is the **app's**
  service, below; the node never advertises that.)
- The scale link (BLE) and the tag reader keep working through all of this.
- USB status lines for a watcher: `{"type":"status","state":"wifi_up","ip":..}`,
  `wifi_down`, `idle`, `route","route":"wifi|usb"`.

## 3. Wi-Fi: serial over HTTP

The node does not learn the app's endpoints. Its event lines (weight, live,
tare, tag, ack, food, status...) are exactly what it prints on USB, and over
Wi-Fi it posts those same lines:

    POST {server_url}/api/nodes/lines
    X-Node-Token: <token>
    X-Node-Mac: aa:bb:cc:dd:ee:ff
    X-Node-Fw: 0.5.0
    X-Node-Chip: esp32s3
    X-Node-Slot: ota_0
    X-Node-Pending: 0
    Content-Type: text/plain

    {"type":"live","g":518.0,"stable":true,"ts":123456}
    {"type":"tag","uid":"04a1b2c3","ts":123460}

    200 {"commands":["tare","send 4444 0a0b.. 5f"],"ota":{"url":"/api/nodes/firmware/esp32s3.bin","version":"0.5.1","size":1234567,"sha256":"..."}}

- Lines waiting are sent together every 200 ms while there are any; with
  none, an empty body goes every 10 s as a heartbeat. One connection, kept
  alive. At most 8 kB a post; if the queue overflows, `live` lines are
  dropped first (only the newest matters).
- `commands` are the same host lines the bridge writes today and go through
  the same guard (`lib/hostline`). `ota` is present only when the user has
  asked for an update (section 5).
- 401 means the token is not this node's: the node stops posting for 60 s
  and says `{"type":"status","state":"unpaired"}`.
- **One route at a time.** While posts succeed (`route: wifi`) event lines
  are **not** printed on USB, so a bridge on the same port forwards nothing
  twice. After 3 failed posts in a row the route is `usb`: lines are printed
  again, and a post is retried every 10 s. Replies to commands and `status`
  lines are always printed.
- **Finding the server.** The app advertises `_zakvaska._tcp` on the port
  it listens on for the network, with TXT `id=<server_id>`. The node finds
  its server by browsing that service and taking the instance whose `id`
  is its stored `server_id`: address and port both come from the answer,
  so neither a new DHCP lease nor a changed port needs a re-provision. It
  browses when it joins Wi-Fi, and again after 3 failed posts. Only when
  the browse finds nothing does it fall back to the stored `server_url`
  (a `.local` host there is resolved by mDNS too). Nothing resolved is
  written back to NVS.

The app's side (`app/services/node_lines.py`) does with each line what the
bridge does: `weight`/`tare` to the scale events, `live` to the live hub,
`tag`, `ack`, `food`, and the node's link state.

## 4. Pairing

**The password is only ever passed through.** A Wi-Fi password goes from
the Keychain (or nmcli, or the form) to the serial line and nowhere else:
never stored by the app, never logged, never in an exception's message or
arguments, never rendered back into a page. Code that sends a command must
not put the command into an error; a log of serial traffic writes `"psk"`
and `"token"` values as `***`.

**The network listener is for nodes only.** A node on Wi-Fi can only reach
an app that listens there, and the desktop app does not by default. Connect
asks first ("Let paired nodes reach Zakvaska over your home network?") and,
on yes, turns the setting on and starts the listener at once: no restart.
It is a second listener, on every address, on its own port (8421 by
default, the next free one otherwise), and it serves an allowlist and
nothing else:

    POST /api/nodes/lines              readings (section 3)
    GET  /api/nodes/health             200 {"ok":true} to a paired node
    GET  /api/nodes/firmware/<chip>.bin

Every one needs a paired node's token and matching `X-Node-Mac`; without
them 401. **Any other path or method is a 404**: no pages, no static files,
no docs, no other API, not the older sensor endpoints. The notebook's pages
and API stay on 127.0.0.1 as before. `tests/test_node_listener.py` asks the
listener for pages and API paths and expects 404 for each.

The same listener starts by itself on later launches while the setting is
on, and the mDNS service is advertised whenever it is up. `server_id` is
made once per notebook and kept in the settings table. Where the app
already listens on the network as a whole (Docker, `ZAKVASKA_HOST=0.0.0.0`)
there is no second listener and the node uses the main port; that is the
case the token rule on the bridge's endpoints below is for.

**Tokens.**
- The app makes a token (`secrets.token_urlsafe(24)`) when it provisions a
  node, sends it in `provision`, and keeps only its SHA-256 on the `node`
  row (`mac` unique). Re-provisioning makes a new one.
- `/api/nodes/lines`, `/api/nodes/health` and `/api/nodes/firmware/*`
  always need a valid token whose row's `mac` matches `X-Node-Mac`.
- **A bridge is paired like a node.** The older sensor endpoints
  (`/api/sensors/scale`, `/scale/live`, `/tag`, and `/api/nodes/bridge`)
  are what a bridge posts to. Once **anything** is paired, every request to
  them must carry a paired **bridge's** token in `X-Node-Token`, wherever
  it comes from: nothing is trusted for looking local. A node's token is
  not a bridge's, nor the other way about. A bridge's token is made in
  Settings ("Pair a bridge"), shown once, and kept by the bridge in a file
  only its user can read (`--token-file`, mode 0600; never on the command
  line, never logged). Its row in `node` has kind `bridge` and is keyed
  `bridge:<name>` (a name of up to ten of `a-z0-9-`) where a node has its
  address. With nothing
  paired at all the endpoints behave as before, so an install that has
  never paired anything keeps working. On a 401 the bridge says so once in
  its log and tries again once a minute.

## 5. Firmware

### The bundle

Each release carries, per chip, under `app/firmware_bundle/<node>/<chip>/`
(a chip may also have a variant, `<chip>_<transport>`, such as `esp32c6_i2c`
for a C6 with the I2C PN532 board: an update over Wi-Fi picks it for a node
whose `nfc` line says that transport, and offers nothing until it has said):
`bootloader.bin`, `partitions.bin`, `boot_app0.bin`, `firmware.bin` and

    manifest.json
    {"node":"counter-node","chip":"esp32s3","version":"0.5.0","flash_size":"8MB",
     "flash_mode":"dio","flash_freq":"80m",
     "files":[{"name":"bootloader.bin","offset":"0x0","sha256":"..","size":..},
              {"name":"partitions.bin","offset":"0x8000",..},
              {"name":"boot_app0.bin","offset":"0xe000",..},
              {"name":"firmware.bin","offset":"0x10000",..}],
     "app":{"name":"firmware.bin","sha256":"..","size":..}}

(C5's bootloader is at `0x2000`.) `scripts/build_node_firmware.py` builds it
with PlatformIO; the directory is not in git. Nothing is fetched at run time.

### Partitions (8 MB boards; the C6 has its own 4 MB table)

Both boards have 8 MB (the S3 measured with `esptool flash-id`; the XIAO
C5 per its board file). **This table is permanent**: an OTA cannot change
it, so it is fixed now with room to spare, and changing it ever again means
a cable and a full flash for every unit.

    nvs      data nvs    0x9000    0x5000
    otadata  data ota    0xe000    0x2000
    ota_0    app  ota_0  0x10000   0x300000
    ota_1    app  ota_1  0x310000  0x300000
    nvs_ext  data nvs    0x610000  0x10000
    spare    data spiffs 0x620000  0x1D0000

No `factory`. `nvs_ext` and `spare` are unused headroom: a second NVS and
1.8 MB of data for whatever comes later.

The XIAO ESP32-C6 has 4 MB, so it has its own table
(`partitions_zk_4mb.csv`), as frozen as this one from its first flash: `nvs`
and `otadata` where they are here, two slots of `0x1F0000` (1.94 MB; the
0.6.0 image is 1.72 MB) at `0x10000` and `0x200000`, and `nvs_ext` at
`0x3F0000`. No `spare`: on 4 MB the room goes to the slots. No update of any kind erases
`nvs`. A node moving to this table from the old one (`huge_app`) needs one
full flash over USB; treat what was in its NVS as lost.

### Proving a new image

The bootloader has app rollback on. An image written by OTA boots
`pending`. It marks itself valid (`esp_ota_mark_app_valid_cancel_rollback`)
only after it has joined Wi-Fi **and** had a 2xx to a post to
`/api/nodes/lines`. A node with no network stored cannot do that, so for it
alone answering a `hello` over USB counts. If neither has happened 5 minutes
after boot, it marks itself invalid and reboots into the image before
(`{"type":"status","state":"rollback"}` first). An image flashed whole over
USB by esptool is not pending.

### Over USB (node on an older version)

    {"cmd":"ota_begin","size":1234567,"sha256":"<64 hex>"}
    {"re":"ota_begin","ok":true,"chunk":4096,"window":4}      after the slot is erased: seconds
    {"cmd":"ota_chunk","i":0,"b64":"..."}        raw pieces of `chunk` bytes, in order
    {"re":"ota_chunk","ok":true,"i":0}
    ...
    {"cmd":"ota_end"}
    {"re":"ota_end","ok":true}                   then it restarts into the new image

**Windowed.** `window` in the reply to `ota_begin` is how many pieces the
host may have sent and not yet had answered; the node answers every piece,
in order. The host keeps the window full and writes without pacing. `chunk`
is the piece size the node wants (the last piece is shorter); a command
line stays under 8 kB. The node sizes `window` so that a full window fits
its USB receive buffer with room to spare, because that buffer drops what
it cannot hold (0.5.1: four 5.5 kB lines in a 32 kB buffer). The slot is
erased whole before the reply to `ota_begin`, so the host waits up to 60 s
for it and sends nothing meanwhile; a piece sent during the erase answers
`busy`. An ok for piece `i` also stands for the pieces before it.

A piece out of turn answers `order` with `"want":k` and is not written; the
host goes back to `k` and carries on from there (pieces already in flight
after a lost one each answer `order` with the same `want`, and are ignored
until `k` has been resent).

**Falling back.** A reply to `ota_begin` with no `window` is firmware 0.5.0:
one piece at a time, each written in 128-byte parts 10 ms apart. The host
also drops to exactly that, for the rest of the update, after any piece
that times out, any write that fails, a `bad_request`, or four goings-back
that got nowhere. Slow and proven beats fast and
stuck; the SHA-256 check and the rollback are the same either way.

Errors: `too_big`, `busy`, `order`, `write`, `sha256` (the whole image did
not match: nothing is switched, the slot is left unbootable), `no_ota`
(running from a partition table without two slots: needs a full flash),
`bad_request`. 30 s without a piece abandons the update. The boot partition
is set only after the SHA-256 of what was written, read back from flash,
matches.

### Over Wi-Fi (the node pulls)

When the answer to a lines post carries `ota`, the node GETs
`{server_url}{ota.url}` with its `X-Node-Token` and `X-Node-Mac`, streams it
into the spare slot, checks size and SHA-256, sets the boot partition and
restarts. It reports progress as status lines (`ota_start`, `ota_done`,
`ota_failed` with `error`). The app offers `ota` once per request and stops
offering when the node reports the new version or fails.

### A blank or unknown board

No valid `hello` reply within 3 s of asking twice: the app (never the
browser) runs esptool, pinned in `requirements.txt`: `chip-id` first, and
only for a chip it has a bundle for, `write-flash` of the four files at
their offsets. Then it goes on to provisioning. This is the only update
that happens without being asked for, it only ever writes the counter
node's firmware, and it never touches a board that answered `hello`, or
named itself as it started, as some other node (`box-node`).

### When

Updates are started by a person, except that first flash. All of the
counter node's are refused while a guided feeding is in progress.

## 6. The weigh station's devices (firmware 0.6.0)

Lines the node says, on the same route as the rest:

    {"type":"nfc","state":"ready","transport":"uart","fw":"1.6","ts":..}   the reader, on its transport
    {"type":"nfc","state":"restarting","transport":"i2c","ts":..}          it answered, then stopped: the node restarts once (0.6.1)
    {"type":"nfc","state":"deaf","up_s":..,"rounds":..,"refreshes":..,"deaf":..,"why":"deaf","heap":..,"ts":..}
                                                                           it answers but stopped going round (tx, TxControl, is only noted):
                                                                           the node sleeps and wakes it (0.6.2). The minute's repeat of
                                                                           ready/absent carries the same counts; the app logs each change.
    {"type":"i2c","device":"st25dv64","state":"present","found":["53","57"],"missing":[],"ts":..}
    {"type":"taptag","state":"written","url":"http://192.168.1.20:8421/tap","ts":..}   or same, failed, absent
    {"type":"leds","state":"ready","count":10,"ts":..}                     or none, failed
    {"type":"sticker","uid":"04a1b2c3d4e5f6","ok":true,"bytes":96,"ts":..} or ok false with why

`led pulse` carries up to four colours as lowercase hex, one breath each in
turn (bare, it is amber): the due jars' lids, brightened by the app.

`leds` is said again when the route turns to Wi-Fi and once a minute; the
app sends the stick nothing until it has heard `ready`. A bridge passes the
device lines to `/api/sensors/scale/live` as `{"line": {...}}`.

Host lines for the node itself (in `commands`, through the bridge's
`allowed()` too), never passed to the scale:

    led off | led pulse [<rrggbb> ...] | led bar <0..100> <a|g|r>
    sticker <14 hex UID> <https link> <2 hex: the link's byte sum>

**The tap tag's link** is the node's own business: `http://<host>:<port>/tap`
of the server as last reached with a 2xx (or as given at provisioning, if
that is not a `.local` name), checked once a second and written only when it
changes. That is the listener phones use too (section 4), so with phone
access on, a phone that taps it reaches `/tap`: paired, it is sent on;
unpaired, it may ask, and a person at the notebook allows it.
