# scale-re — BLE scale reverse-engineering rig (Zakvaska V2)

Goal: get live weight readings off the Cosori smart kitchen scale over BLE, without the VeSync app, so the counter node (XIAO ESP32C6 + PN532) can feed Zakvaska.

## Result

Done: the protocol is in [`docs/cosori-protocol.md`](../../docs/cosori-protocol.md).
The scale needs an encrypted session handshake before it reports anything, so the
generic `scale_re.py` flow below (`capture`, `decode`, `pklg`) finds nothing on
it. What works:

```bash
python scale_vsv3.py selftest                          # framing + crypto vectors
python scale_vsv3.py live <ADDR> --seconds 120 -o run.jsonl   # handshake, then live weight
python summarize.py run.jsonl --stable                 # one line per distinct reading
```

To put text on the scale's own screen (the "food being weighed"; see
"Display commands" in the protocol doc):

```bash
python scale_vsv3.py show <ADDR> "ADD 37 g" --seconds 20
python scale_vsv3.py show-number <ADDR> 100 --at 30
```

The list the scale's own arrow keys step through is read and replaced the
same way; `app/data/baking_foods.json` is the baker's list Zakvaska starts with (the app
now keeps the scale's menu in step by itself; this is for doing it by hand):

```bash
python scale_vsv3.py foods <ADDR> list
python scale_vsv3.py foods <ADDR> set ../../app/data/baking_foods.json --backup before.json
```

The counter node normally holds the scale's one connection, so it has to let
go first: stop the bridge agent and hold the board in its bootloader
(`esptool --port <port> --after no-reset chip-id`), run the command, then
reset the board (`esptool --port <port> --before no-reset --after hard-reset
chip-id`) and start the agent again.

`live` waits for the scale to advertise, so start it and then wake the scale.
`--tare N` sends a tare N seconds in; `--query` asks for status once.
`scale_re.py listen <ADDR>` is a timed, hands-off version of `capture`.

The firmware built from this is in [`firmware/counter-node/`](../../firmware/counter-node/).

## Setup (Mac)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

- Give your terminal app Bluetooth permission: System Settings → Privacy & Security → Bluetooth.
- Close the VeSync app or turn off Bluetooth on the phone. The scale usually accepts only one connection.
- macOS shows a per-machine UUID instead of a MAC address. Use that as `<ADDR>`.
- Optional, only for `pklg`: `brew install --cask wireshark`, which provides `tshark`.

## Run order

| # | Command | What you get |
|---|---|---|
| 1 | `python scale_re.py scan --name cosori -o scan.json` | Address, name, advertising data. If the mfr/service data changes as you add weight, the scale broadcasts weight and you may not need to connect at all. |
| 2 | `python scale_re.py recon <ADDR> -o recon.json` | Full GATT map, with properties and the values of readable chars. |
| 3 | `python scale_re.py capture <ADDR> --adv --echo -o run1.jsonl` | Guided, labelled capture. At each step you type what the display shows (`105 g`, `-1003 g`, `3.70 oz`). |
| 4 | `python scale_re.py decode run1.jsonl` | Per-step packet table, the bytes that change, and ranked candidates for the weight field (offset, width, byte order, sign, scale factor). |

### If step 3 stays silent (handshake needed)

1. Record a VeSync session in PacketLogger: iPhone with the Bluetooth logging profile, File → New iOS Trace. Save the .pklg.
2. `python scale_re.py pklg session.pklg --writes-out handshake.txt`
3. In `handshake.txt`, replace each `HANDLE_xx` with the char UUID it maps to (look up the handle in `recon.json`).
4. `python scale_re.py capture <ADDR> --writes handshake.txt -o run2.jsonl`

## Tips for a clean capture

- Known weights: a US nickel is 5.000 g, and water is 1 g per ml (weigh the cup first and tare).
- Use 4+ distinct weights spread from 5 g to 1000 g. The decoder needs at least 3 distinct readings per unit.
- Wait for the display to settle before pressing Enter. Each label is matched to the last packet received before Enter.
- Run the capture twice. A field that decodes the same way in both runs is confirmed.
- Custom step list: `--steps mysteps.json` with `[{"id": "...", "prompt": "..."}, ...]`.

## Things to record in docs/cosori-protocol.md

- Weight field: offset, width, byte order, sign, scale factor
- Sign handling (signed int vs. flag byte)
- Unit byte
- Stable/unstable flag
- Tare and overload behaviour
- Any handshake bytes
- Auto-off and reconnect behaviour
- Whether pairing or bonding is required
