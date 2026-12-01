# COSORI Nutrition Scale: BLE protocol

How to read live weight from the Cosori smart kitchen scale without the VeSync
app. This is what the counter-node firmware (XIAO ESP32C6) is built from.

**Short version.** The scale says nothing until the host completes a two-frame
session handshake. After that it pushes the displayed weight about 11 times a
second, AES-128-CBC encrypted under a key agreed in the handshake. No pairing or
bonding is involved and nothing is stored on the scale.

**Status.** Confirmed on one unit on 2026-11-30 from a Mac, in four sessions
that all completed the handshake, and then from the counter-node firmware on
an ESP32-S3. Two carried weights checked against the
display (one in ounces, one in grams) and one tested the unit and standby
commands. Each claim below is marked:

- **confirmed**: seen on this scale in those captures
- **reference**: taken from the public implementation, not exercised here

The protocol was not derived from scratch. It is VeSync's "VSV3" transport, as
implemented for this model in
[Chreece/HA-Vesync-BT](https://github.com/Chreece/HA-Vesync-BT) (MIT, commit
`0d22c3c`). The work here was checking it against this scale. The rig is in
`tools/scale-re/`: `scale_vsv3.py live` does everything this page describes, and
`scale_vsv3.py selftest` checks the framing and crypto against the published
vector. The firmware that uses all this is `firmware/counter-node/`; its
protocol code is tested on the host against the worked example below.

## This is not the 0x1910 scale

Two Cosori scales have public write-ups, and they are different protocols.

| | This scale | Older CNS-R101S / Etekcity ESN00 |
|---|---|---|
| Service | `0xFFF0` | `0x1910` |
| Frames start | `A5` | `FE EF` |
| Handshake | required, encrypted | none |
| Write-up | Chreece/HA-Vesync-BT | hertzg/metekcity, chrisbinnefeld/foodvisor-cosori-scale |

Both advertise as `COSORI Nutrition Scale`, so the name does not tell them
apart. The service UUID does.

## Device

All confirmed.

| | |
|---|---|
| Advertised name | `COSORI Nutrition Scale` |
| Manufacturer data | company ID `0x06D0` (1744), 9 bytes: `32` + MAC reversed (6) + `00 9B` |
| Device Information | manufacturer `lefu`, model `COSORI Nutrition Scale`, hardware `V1.1`, firmware `016.058.013` |
| Battery | standard Battery Service `0x180F`, readable with no handshake |
| MTU | 247 negotiated with macOS |

The advertisement carries **no weight**: the manufacturer data was identical in
every advertisement seen. It does carry the MAC address, which the handshake
needs. On an ESP32 the MAC is also the peer address; on macOS, which hides
addresses, the advertisement is the only place to get it.

### GATT

| Characteristic | Properties | Use |
|---|---|---|
| `0xFFF1` | read, write, notify | **notifications from the scale** |
| `0xFFF2` | read, write, write without response | **writes to the scale** (write without response) |
| `0xFFF3` | notify | unused |

Subscribe to `FFF1` only. Reading `FFF1` or `FFF2` returns the ASCII string
`V1.0` and is of no use.

## Frame format

Confirmed. Every frame, both directions:

```
offset  size  field
0       1     0xA5
1       1     flags
2       1     sequence
3       2     length, little-endian = 5 + payload length
5       1     checksum
6       1     command version, always 1
7       2     command, little-endian
9       1     sub-index, always 0
10      1     key type: 0 = payload in the clear, 1 = payload AES encrypted
11      n     payload
```

- Whole frame is `length + 6` bytes.
- **Checksum:** chosen so that the sum of every byte in the frame, modulo 256,
  is `0xFF`. All 6,294 frames received passed.
- **Flags:** `0x23` host request, `0x13` scale's reply to a request, `0x03`
  unsolicited report from the scale.
- **Sequence:** the host counts from 0 on each connection and the reply echoes
  the request's value. The scale keeps its own counter for unsolicited reports,
  which wraps at 255.
- **Reassembly is required.** The scale sends at most 20 bytes per notification
  whatever the MTU, so a 27-byte weight frame arrives as 20 bytes then 7.
  Accumulate bytes and cut frames using the length field.

### Encryption

Confirmed. Key type 1 payloads are AES-128-CBC with PKCS7 padding, using the
session key `K1` and the session IV from the handshake.

- The same IV is used for every frame; there is no chaining between frames. Equal
  plaintexts therefore give equal ciphertexts within a session.
- An empty payload is sent as empty, not as a padding block.
- A 7-byte weight payload becomes one 16-byte block.

## Handshake

Confirmed, three sessions. It takes about half a second and must be done on
**every** connection. Nothing from one session can be replayed in another: the
first frame carries the time and fresh random numbers.

### 1. Key negotiation, command `0x4201`, in the clear

Host sends, key type 0, sequence 0:

```
unix time           4 bytes, little-endian
time zone           1 byte, see below
0x06                MAC length
MAC, reversed       6 bytes (CE:EA:08:15:E0:05 is sent as 05 E0 15 08 EA CE)
prime               2 bytes, little-endian, a random prime 40000..46340
base                1 byte, random 10..100
host public         2 bytes, little-endian = base ^ private mod prime, private random 5..20
```

The time zone byte is `(offset from UTC in seconds * 2000 / 3600) & 0xFF`,
using the standard-time offset. US Eastern gives `0xF0`. Whether the scale uses
the time or zone for anything was not tested.

Scale replies:

```
status              1 byte, 0 = ok
0x06                MAC length
MAC, reversed       6 bytes, must equal what was sent
scale public        2 bytes, little-endian
```

Then:

```
shared = scale_public ^ private mod prime
K1     = first 16 bytes of SHA-256( decimal_string(shared) + "," + reversed_mac )
```

The hash input is the shared secret written as ASCII decimal digits, a comma,
then the six raw reversed MAC bytes.

### 2. Bind, command `0x4202`, encrypted

The host picks 16 random bytes as the session IV and sends, key type 1,
sequence 1:

```
0x0C
MAC, reversed       6 bytes
0x10
session IV          16 bytes
```

This one frame is encrypted with `K1` and an **all-zero IV**. Everything after
it, including the scale's reply to it, uses the session IV.

Scale replies with `00 06` + reversed MAC. Byte 0 is the status, 0 = ok.

Weight reports start immediately. There is no "start measuring" command.

### Worked example

The key material is the test vector published by HA-Vesync-BT
(`tests/test_protocol_vectors.py`): its scale's MAC `CE:EA:08:15:E0:05`, the
Diffie-Hellman numbers, the `0x4201` request and the resulting `K1`. The
project publishes nothing past that point, so the remaining frames were
computed from it with a session IV of `00 01 .. 0f`, by the client that was
checked against the real scale. The weight payloads inside them are ones this
scale sent. The firmware's host tests assert every line.

```
prime 44071   base 29   private 13   host public 34576
scale public 26808   shared 8304
K1          ca e4 0b b1 e8 cf bb e9 17 41 96 c1 15 73 e0 10
session IV  00 01 02 03 04 05 06 07 08 09 0a 0b 0c 0d 0e 0f

-> 4201  a5 23 00 16 00 0e 01 01 42 00 00  43 6a a1 6a d0 06 05 e0 15 08 ea ce 27 ac 1d 10 87
<- 4201  a5 13 00 0f 00 14 01 01 42 00 00  00 06 05 e0 15 08 ea ce b8 68
-> 4202  a5 23 01 25 00 c4 01 02 42 00 01  ac 5a e2 b4 74 4f b0 d8 47 51 bf f3 d3 d7 82 9b
                                           37 76 3f 2a 95 6e 34 4c 7a 0a 1f 1c b9 b3 8b c0
<- 4202  a5 13 01 15 00 cc 01 02 42 00 01  38 33 6c 02 37 15 a9 90 b6 20 9e 54 d8 7d ec b8
         decrypts to 00 06 05 e0 15 08 ea ce

<- A187  a5 03 04 15 00 01 01 87 a1 00 01  ae 73 b6 aa a4 93 28 89 c2 7d 09 02 79 a5 04 3e
         decrypts to 00 3c 14 00 02 00 01     518.0 g, stable
<- A187  a5 03 05 15 00 61 01 87 a1 00 01  98 7f bc 83 bf 20 2b 75 28 74 d0 5f 1a ea eb 23
         decrypts to 01 3c 14 00 02 00 01     -518.0 g, stable
<- A187  a5 03 02 15 00 14 01 87 a1 00 01  79 36 07 d6 c8 b6 63 fc 88 0d 17 d5 e9 95 77 23
         decrypts to 01 1c 07 00 00 00 01     -18.20 oz, stable
<- A186  a5 03 07 15 00 5c 01 86 a1 00 01  ce 52 db f1 72 c8 ab 04 f3 b7 c2 18 7e 51 f8 96
         decrypts to 01                       tare applied
-> A180  a5 23 02 15 00 24 01 80 a1 00 01  f7 08 66 2e ae c7 b7 98 04 93 37 00 35 f0 ad e2
         payload 02 00                        set unit to grams
-> A185  a5 23 03 05 00 07 01 85 a1 00 01      tare (empty payload, sent empty)
```

## Live weight, command `0xA187`

Confirmed. Unsolicited, flags `0x03`, roughly every 90 ms (median 90 ms, worst
gap seen 360 ms) for as long as the scale is on, whether or not the weight is
changing. Decrypted payload, 7 bytes:

| Offset | Size | Field |
|---|---|---|
| 0 | 1 | **sign**: `00` positive, `01` negative |
| 1 | 3 | **weight magnitude**, unsigned, little-endian |
| 4 | 2 | **unit**, little-endian |
| 6 | 1 | **stable**: `01` settled, `00` still moving |

The weight is **what the display shows, in the display's unit**. It is not
always grams.

### Scale factor and units

| Unit code | Bytes on the wire | Unit | Value | Status |
|---|---|---|---|---|
| `0x0000` | `00 00` | oz | raw / 100 | confirmed |
| `0x0001` | `01 00` | lb:oz | raw / 100 | code confirmed, value layout reference |
| `0x0002` | `02 00` | g | raw / 10 | confirmed |
| `0x0103` | `03 01` | ml, water | raw / 10 | reference |
| `0x0203` | `03 02` | ml, milk | raw / 10 | reference |
| `0x0104` | `04 01` | fl oz, water | raw / 100 | reference |
| `0x0204` | `04 02` | fl oz, milk | raw / 100 | reference |

The raw value has more decimal places than the scale resolves. In grams it moves
in steps of 10 (1 g); in ounces in steps of 10 (0.1 oz, about 2.8 g).
**The firmware keeps the scale in grams**: it sends set-unit (below) when it
finds another unit, and drops readings whose unit code is not `0x0002`, because
converting an ounce reading back loses precision.

Readings checked against the display:

| Display | Payload | Decoded |
|---|---|---|
| 0.2 oz (nickel) | `00 14 00 00 00 00 01` | 0.20 oz |
| 18.0 oz (cup) | `00 08 07 00 00 00 01` | 18.00 oz |
| -18.2 oz (tared, cup lifted) | `01 1c 07 00 00 00 01` | -18.20 oz |
| 5 g (nickel) | `00 32 00 00 02 00 01` | 5.0 g |
| 518 g (cup) | `00 3c 14 00 02 00 01` | 518.0 g |
| -518 g (tared, cup lifted) | `01 3c 14 00 02 00 01` | -518.0 g |

The cup also read 519 g for a few seconds before settling on 518; both values
were on the wire with the stable flag set.

### Sign and negative readings

Confirmed. Sign is its own byte, not two's complement. The magnitude is always
positive. Negative readings behave like any other: they stream at the same rate
and set the stable flag.

### Stable flag

Confirmed. Byte 6 goes to `01` about 0.8 to 1.0 s after the value stops
changing, and back to `00` on the first changed reading.

At an empty, untared zero the flag is not dependable: one session showed 0.0
with stable `00` for 40 seconds, another showed 0.0 with stable `01` throughout.
Do not wait for "stable" to detect an empty platform; use the value, or the
`0xA178` report below.

## Other reports from the scale

All unsolicited, flags `0x03`, encrypted.

| Command | Payload | Meaning | Status |
|---|---|---|---|
| `0xA178` | 1 byte | `01` when the reading leaves zero, `00` when it returns to zero. Not in the reference; inferred from 23 occurrences that all fit. | confirmed, meaning inferred |
| `0xA186` | 1 byte, `01` seen | tare was applied, by button or by command | confirmed |
| `0xA182` | 2 bytes, unit code | the unit button was pressed; new unit | confirmed |
| `0xA101` | 1 byte | battery percent | reference |
| `0x444A` | 3 bytes | SET / LEFT / RIGHT buttons | reference |

## Commands to the scale

Flags `0x23`, key type 1.

| Command | Payload | Reply | Status |
|---|---|---|---|
| `0xA185` tare | empty | empty reply, then `0xA186` and a zero reading within 0.2 s | confirmed |
| `0xA188` status | empty | 10 bytes: the 7 weight bytes, then tare (1 = on), status code, one more byte | confirmed, bytes 7 to 9 were always 0 |
| `0xA180` set unit | 2 bytes, unit code | empty reply; the display and the stream change unit at once | confirmed, to ounces and back to grams |
| `0xA181` query unit | empty | 2 bytes, unit code | confirmed |
| `0xA102` query standby timeout | empty | seconds, 2 bytes little-endian | confirmed |
| `0xA104` set standby timeout | seconds, 2 bytes little-endian | empty reply | confirmed: see Auto-off |
| `0xA100` query battery | empty | 1 byte, percent | confirmed (94) |

Status codes per the reference: 0 or 1 normal, 2 overload, 3 low battery,
4 charging. Only 0 was ever seen here: nobody overloaded the scale and the
battery was at 94%.

Do not send `0xA087` (factory reset) or the `0x803x` family (firmware update).

## Display commands

Can the host put anything on the scale's screen? **Yes, one thing: the food
being weighed**, which is a name of up to 20 characters and eleven numbers.
There is no command for a free number, a target, a goal, a progress bar, an
icon or a message as such.

Status of each finding, and where it comes from:

| Finding | Status | Source |
|---|---|---|
| `0x4444` sets the food shown: name + nutrition per 100 g | **confirmed accepted** by this scale (five sends, each answered); **what the screen then showed has not been seen** | HA-Vesync-BT `devices/cns_r002s_s.py` (`set_food_context`); VeSync app 6.0.20, `CNSR001Command.buildSetFoodInfoToScaleCommand` (constant `SET_FOOD_INFO_TO_SCALE`) |
| The name is free text, UTF-8, cut to 20 characters | found, as above; display untested | same two; the reference captured `Hühnchenbrust` coming back from a scale |
| The eleven numbers are multiplied by the weight on the scale | found, untested | the manual's display diagram; the reference's "nutrient-mode weighing" |
| A stored list of up to 50 foods, chosen with the scale's own arrow keys: read with `0x4443`, replaced with `0x4440` | **confirmed**: read (the 5 it shipped with), replaced with 31, read back identical | app `QUERY_ALL_QUICK_WEIGHT_FOOD`, `SET_ALL_QUICK_WEIGHT_FOOD`; reference `query_quick_foods` |
| Adding one food (`0x4441`) and reordering or dropping (`0x4442`) | found, untested here | reference `add_quick_food`, `reorder_quick_foods`; app `ADD_QUICK_WEIGHT_FOOD`, `SORT_QUICK_WEIGHT_FOOD` |
| A target weight, goal, limit or percentage set by the host | **not present** | the app's command class for this scale has no such command; nor has the reference |
| A free number, message or icon code | **not present** | same |
| Brightness (`0xA105`: 40, 60 or 90) and language (`0x4447`) | found, untested here | reference; app `SET_BRIGHTNESS`, `SET_LANGUAGE`. Changing language restarts the scale |

The older Etekcity ESN00 and Cosori CNS-R101S (service `0x1910`) have a
different command for the same idea, `SET_NUTRITION` (`0xC2`, twelve values).
It does not apply to this scale.

### What the screen has

From the user manual's display diagram (models CNS-R001S-X and CNS-R002S-S).
It is a graphic screen, not seven-segment digits:

- a **food name**, as text, with a small "food identification number" beside
  it (the position in the stored list);
- the **weight** and its unit;
- an arc with a **kcal** figure in it and three percentages under it;
- a table of ten more figures: protein, total fat, saturated fat, trans fat,
  total carbs, dietary fibre, sugars (grams), cholesterol, sodium, iron
  (milligrams);
- battery, Bluetooth and tare indicators.

### `0x4444`: set the food shown

Flags `0x23`, key type 1, like any other command. Payload:

```
name length       1 byte, counts UTF-8 bytes
name              UTF-8, at most 20 characters
calories          3 bytes, little-endian, tenths (kcal per 100 g)
protein           3 bytes      \
total fat         3 bytes       |
saturated fat     3 bytes       |
trans fat         3 bytes       |  each in tenths, per 100 g:
total carbs       3 bytes       |  grams for the first seven,
dietary fibre     3 bytes       |  milligrams for the last three
sugars            3 bytes       |
cholesterol       3 bytes       |
sodium            3 bytes       |
iron              3 bytes      /
```

So 34 bytes plus the name. The scale answers with an empty reply. Sent with
the name `ADD 37 g` and 100 kcal per 100 g, the plaintext payload is:

```
08 41 44 44 20 33 37 20 67  e8 03 00  00 00 00  (nine more groups of 00 00 00)
```

Encrypted that is three AES blocks, a 59-byte frame, one write at the MTU
this scale negotiates.

What was confirmed live (2026-12-01, from the Mac, scale awake and in grams):

- Five sends, each answered with an empty reply within 0.2 s: four with
  different names four seconds apart, and one with an empty name and all
  zeros.
- Weight reports carried on throughout at the usual rate and in grams, and
  the scale went back to the counter node normally afterwards.
- The scale sent no `0x4445` in response. That report follows the SET key,
  as the reference found, not a `0x4444`.
- Afterwards a host tare (`0xA185`) was answered as usual. The platform was
  empty, and with nothing on it the scale sent no tare report, so that check
  shows the command is still taken and not that a load is still zeroed.

What was **not** confirmed, because nobody was reading the screen:

- that the name appears, and how long a name fits on one line;
- that the numbers follow the weight;
- how fast the name can be changed without flicker (one every 4 s was
  accepted; nothing faster was tried);
- that an empty name puts the screen back to plain weighing. It is what was
  sent to tidy up, and it is a guess.

A second look, with someone watching (same day): four names eight seconds
apart made the screen "change modes a couple of times and blink", and no
text was read; afterwards it showed a steady 0 g. The connection had been
dropped 12 s after the last send, and the counter node had reconnected, so
the screen may simply have gone back to plain weighing. One name was then
held for a full minute with the connection up. What that showed is not yet
recorded here.

### Can the host choose which food is shown?

**Yes, by content; not by number.** Neither the app nor the reference has a
command that points at an entry of the stored list. What the app does when
you pick a food in it is send that food, name and figures, as `0x4444`. So
"select Bread flour" is: send `0x4444` with the name `Bread flour`.

Confirmed on this scale as far as the wire shows: `Whole rye flour`, `Water`
and an empty name were each answered with an empty reply, weight reporting
carried on, and the scale went back to the counter node normally. **What the
screen showed has still not been seen by anyone**: the one report from the
counter is that it "changed modes and blinked" on earlier sends.

The other direction is observed and needs nothing from the host: a food
chosen with the scale's own arrow keys and confirmed with SET is reported as
`0x4445`. The counter node passes that on, and the feeding station treats it
as the same check as a tag tap, so the check works whichever of the two the
screen turns out to honour.

**Nutrition as zeros.** The stored list and every `0x4444` are sent with all
eleven figures zero unless Zakvaska's "send nutrition figures" switch is on.
A list of 31 foods with zeros was accepted and read back identical. Whether
the screen is quieter for it (rows of 0.0, or the table hidden) has not been
seen either; zeros are the default on the reasoning that a calorie table
beside a jar of starter is noise, and it is one switch to change.

### The stored list: `0x4443` and `0x4440`

The foods the scale's arrow keys step through. Confirmed on this scale.

`0x4443`, payload one byte, the page wanted (from 1). The reply:

```
page, pages in all, foods on this page
then per food:  place (1 byte), name length, name,
                reference weight (3 bytes, tenths of a gram: 100.0 g),
                the eleven figures (33 bytes, as in 0x4444)
```

`0x4440` replaces the whole list, in pages of the same shape, ten foods a
page, places numbered from 1 through the whole list; each page is answered
with an empty reply. A page of ten is about 500 bytes, sent as several
writes. An empty list is one page saying `01 01 00`.

This scale shipped with five: Egg, Banana, Chicken Breast, Blueberry,
Avocado. It now holds the 31 in `app/data/baking_foods.json` (starter,
water, the flours, salt, sugar, malt and so on, with approximate figures per
100 g). The five are saved beside it, out of git, and go back with the same
command.

```bash
python scale_vsv3.py foods <ADDRESS> list
python scale_vsv3.py foods <ADDRESS> set ../../app/data/baking_foods.json --backup before.json
```

When a food is confirmed with the scale's SET key, the scale reports it
(`0x4445`: the entry without its place number). That is a way for the
counter node to learn which ingredient is being weighed, with no typing.

`tools/scale-re/scale_vsv3.py` has the single-food command too:

```bash
python scale_vsv3.py show <ADDRESS> "ADD 37 g"                 # text
python scale_vsv3.py show <ADDRESS> "WATER" --calories 100     # text, and kcal that reads the grams
python scale_vsv3.py show-number <ADDRESS> 100 --at 30         # kcal reads 100 with 30 g on the scale
```

### What it could show during a feed

The numbers are **proportional to the weight on the scale**, and nothing
else: figure shown = figure per 100 g x weight / 100. That rules some things
in and some out.

- **"Grams still to add" as a number: no.** It falls as the weight rises,
  and a proportional figure cannot.
- **"Grams still to add" as text: yes, if the name updates fast enough.**
  The name is ours to set, so `ADD 37 g` can be re-sent as the weight moves.
  Whether once or twice a second looks steady is the thing to try first.
- **The step and its target as text: yes.** `WATER 100 g`, `FLOUR 100 g`,
  `DISCARD TO 30 g`. Sent once a step; no speed question.
- **Percent of target as the kcal figure: yes, with the scale tared.** Zero
  the scale at the start of a pouring step (the host can), set calories per
  100 g to 10000 / target, and the big kcal figure reads 0 to 100 as the pour
  goes, 100.0 on target. Whether the arc around it fills with it is unknown.
- **Side effects to weigh up.** The station works by subtracting the jar's
  weight in software and never tares with the jar on; percent-of-target needs
  the opposite. And the manual says a scale with a food selected stores each
  measurement in its own memory (200 of them, oldest overwritten), which a
  feed would fill with entries named `WATER 100 g`. The app has a switch for
  that saving (`0x444C`); it was not touched.

A sensible first use is the least ambitious: the step's name and target as
text, sent once per step from the counter node, and cleared at the end.

## Tare

Confirmed, both ways.

- **Button:** the scale sends `0xA186 01`, and the reading goes to zero. Lifting
  the tared item gives a negative reading of the same size.
- **From the host:** `0xA185` with an empty payload does the same thing.
- The tare is the scale's own. The wire carries only the net (displayed) value;
  there is no gross weight or tare amount in the weight report.

## Auto-off and reconnecting

- **Auto-off is 2 minutes without a weight change by default**, connected or not
  (confirmed in all three sessions: reports stopped 118 to 119 s after the last
  change in the reading). A BLE connection does not keep the scale awake; a change in
  weight does.
- **It switches off without disconnecting.** Reports simply stop, and the link
  drops by supervision timeout 3 to 5 s later. Treat a gap of more than a second
  in `0xA187` as "scale off".
- **Asleep, it does not advertise.** Someone has to press a button or the
  platform. It then advertises at once and was connectable within 2 s.
- **Every connection needs the full handshake again.** No state carries over.
  From advertisement to first weight took 2.2 to 2.8 s on the Mac.
- **The unit is remembered** across power-off (confirmed for ounces: left in oz,
  it came back in oz twice).
- **The timeout can be changed.** It read back as 120 s, was set to 300 s (the
  longest of the values the reference lists: 30, 45, 60, 120, 180, 300) and read
  back as 300 s. This unit is now set to 300 s, and it holds: timed by the
  counter node, the scale switched off 300 s after the last change in weight
  (to within a second or two).

Firmware loop that follows from this: scan continuously for company ID `0x06D0`
and the known MAC; on sight, connect, subscribe `FFF1`,
handshake, stream; on silence or disconnect, go back to scanning.

## Pairing

Confirmed: **none.** The scale accepts a plain connection with no pairing
prompt, no bonding and no PIN. The handshake is the only gate, and it needs only
the scale's MAC address, which the scale advertises. Only one central can be
connected at a time, so the VeSync app must be closed or the phone's Bluetooth
off.

## Not yet checked

- Whether the VeSync app still connects normally after these sessions. Nothing
  suggests it would not, since the app does the same handshake on every connect.
- The value layout in lb:oz and the four volume units.
- Overload, low battery and charging status codes: none came up.
- Whether the 300 s standby setting survives a battery change.
- What the screen shows for a food set by the host: see "Display commands".
