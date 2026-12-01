# Handoff: Cosori scale BLE reverse engineering (for local Claude Code)

**Goal:** get live weight off the Cosori smart kitchen scale over BLE, without the VeSync app. Write the protocol up as `docs/cosori-protocol.md`. That doc is what the counter-node firmware (XIAO ESP32C6 + PN532) will be built from.

**Why this runs locally:** the rig needs the Mac's Bluetooth. Run it from Terminal, which has to be granted Bluetooth in System Settings → Privacy & Security → Bluetooth.

## Tools in this folder
`scale_re.py` has five subcommands: `scan`, `recon`, `capture`, `decode`, `pklg`. The README has the details. Only `decode` has been tested, against synthetic data. **Expect to fix small things in the BLE paths on first contact.**

## Steps
1. Create the venv: `python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt`
2. Ask Scott to turn off Bluetooth on his phone (or close VeSync) and wake the scale next to the Mac.
3. `python scale_re.py scan -o scan.json`. Find the scale (strongest signal, a Cosori/VeSync-like name). Have Scott add and remove a weight during a second scan: if the advertising data changes, the weight is broadcast.
4. `python scale_re.py recon <UUID> -o recon.json`. Expect a 0x1910 service with chars 0x2C10/0x2C11/0x2C12 if it's the same family as Etekcity. That's not confirmed for Cosori.
5. `python scale_re.py capture <UUID> --adv --echo -o run1.jsonl`. **Scott does the physical steps:** a nickel (5 g), then water in a tared cup (about 100/500/1000 g), tare, a negative reading, unit changes. He types what the display shows.
6. `python scale_re.py decode run1.jsonl`. Do a second capture run to confirm the result.
7. If there are no notifications: the scale needs a handshake. Scott records a VeSync session with PacketLogger, then run `pklg`, map handles to UUIDs from `recon.json`, and replay with `capture --writes`.

## Reference
- Etekcity ESN00 (also a VeSync brand) was reverse-engineered in github.com/hertzg/metekcity: service 0x1910, read 0x2C10, write 0x2C11, notify 0x2C12.
- github.com/chrisbinnefeld/foodvisor-cosori-scale may already cover this scale. **Read its README first.** If it does, check it against this scale instead of starting from scratch.

## Done when
`docs/cosori-protocol.md` documents:
- weight field (offset, width, byte order, sign, scale factor)
- unit byte
- stable flag
- tare and negative behaviour
- any handshake
- auto-off and reconnect behaviour
- whether pairing is required

It must be confirmed by two captures that agree.

## Rules
- Stop and ask Scott before anything irreversible, such as firmware or pairing changes.
- Don't commit `.venv`, and don't commit capture files containing anything personal.
