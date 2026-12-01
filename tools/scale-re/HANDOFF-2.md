# Handoff 2: finish the scale track, unattended

Scott is not available. **Don't ask him anything and don't wait on him.** Make every decision yourself using the rules below. Anything that truly needs his hands goes in the final TODO list. Assume an **ESP32-C3** board is plugged into the Mac over USB. The C6 batch hasn't arrived yet. If no C3 is connected, do everything except flashing, and add flashing to the TODO.

## Decisions already made
1. **MAC address in docs:** replace Scott's scale MAC in `docs/cosori-protocol.md` with the published test vector from Chreece/HA-Vesync-BT. Also scrub the MAC from any committed file and from the commit history of `cosori-scale-protocol` before pushing.
2. **License:** check HA-Vesync-BT's license.
   - If it's compatible with Zakvaska's license, port the logic and credit it in the doc and in code comments.
   - If it isn't, reimplement from `docs/cosori-protocol.md` only, without copying any code, and still credit it as the reference.
3. **Grams only:** the firmware always works in grams.
4. **Push:** once tests pass, push `cosori-scale-protocol` and merge it to main.

## Task A: opportunistic live tests (non-blocking)
Start a background listener with a long timeout that waits for the scale to advertise. Scott will wake it the next time he feeds. When it appears:
- Test the host set-unit-to-grams command.
- Test the standby-timeout command (try the longest value).
- Note the overload and low-battery codes if they come up.

Write the results into the doc as confirmed or failed. If the scale never shows up during your session, leave those items as reference-only and carry on. **Don't block on this.**

## Task B: counter-node firmware, milestone 1 (scale → Zakvaska, no NFC)
- **Project:** PlatformIO project at `firmware/counter-node/` with two build environments: `esp32c3` (primary, to be flashed now) and `esp32c6` (must build, but don't flash it: no C6 is attached). Use the standard espressif32 platform for the C3. For the C6, use pioarduino or ESP-IDF, whichever builds cleanly. Keep the board-specific code to pin definitions only.
- **BLE:** NimBLE client. Scan for the Cosori by its service or name; don't hard-code a MAC. Do the handshake, using AES from mbedtls (hardware-accelerated), and decode the weight. Reconnect automatically whenever the scale advertises again. Send set-unit = grams on connect if Task A confirmed it works.
- **Events:** debounced, and only on settled readings. `{"type":"weight","g":..., "stable":true, "ts":...}` and `{"type":"tare"}`.
- **Transport for milestone 1:** JSON lines over USB serial. **No Wi-Fi yet**, because the credentials need Scott. Leave a `secrets.h.example` and a compile-time switch for Wi-Fi to be added later.
- **Mac bridge:** `tools/counter-bridge/bridge.py` reads the serial port, finding the board by its USB VID/PID, and POSTs each event to Zakvaska. If Zakvaska has no sensor-ingest endpoint yet, add a minimal one (`POST /api/sensors/scale`, store the events, show the latest weight somewhere simple in the UI).
- **Tests:**
  - Unit-test the decoder and key derivation against the test vector, on the host.
  - Build the firmware.
  - Flash it, **only to the C3**. C3, C6 and S3 all report the same USB VID/PID, so before flashing, run `esptool.py --port <p> chip_id` and only flash if it reports **ESP32-C3**. Never flash an ESP32-S3: that's Scott's camera board.
  - Run the bridge in the background. If the scale wakes while you're running, check the whole path end to end. If it doesn't, say so in the report.

## Task C: Hackaday log draft
Write `docs/hackaday/03-cracked-the-scale.md`. Keep it short, casual and first person, in Scott's voice. Cover:
- it's silent until a handshake
- AES-128, readings about 11 times a second
- a 2-minute nap
- service 0xFFF0, not the Etekcity 0x1910 we expected
- credit Chreece/HA-Vesync-BT

No MAC address or serial numbers.

## Stop rules
- Never commit secrets, MAC addresses, serial numbers, or the names of nearby devices.
- Don't flash anything that esptool hasn't identified as an ESP32-C3.
- Don't open the VeSync app or the iPhone.

## Final report (short)
- What's done, with commits.
- What was confirmed live versus reference-only.
- A TODO list of things that need Scott's hands. Each item should be one line he can do in under a minute, for example "Wi-Fi credentials into secrets.h" or "wire the PN532".
