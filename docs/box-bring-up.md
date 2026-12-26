# Bringing up the proofing box

Station 2: a camera, a light pad, an air sensor, five probes and a heater
plug. Everything here was built and tested **without any of the hardware**:
the firmware compiles and has never run, the level reader has only seen drawn
jars, and the heater has only switched a simulated plug. This is the order to
do the hands-on part in, and what should be seen at each step. Each step
stands on its own; stop after any of them and nothing is half-on.

Pages: `/box` (how the box and its jars are; press the box on the Jars page),
its settings under Settings, Proofing box (`/box/setup`, `/box/heater`,
`/box/calibrate`, `/box/label`), and each jar's own page (the chart).

## 0. Before anything is plugged in

- The update that carries all this adds six tables and changes none. It was
  rehearsed on a copy of the real notebook; it still needs installing.
- **Wi-Fi, as the counter node has it.** Plug the box node into the Mac on
  its own and press Connect (Settings → Connections): it is given the
  network and paired, then posts over the network listener (port 8421)
  without a bridge, and takes updates over Wi-Fi ("Update the box node").
  Firmware 0.3.1 and later. Before it has a network, its lines go down USB,
  where a bridge can take them:
  `python tools/counter-bridge/bridge.py --node box-node --url http://127.0.0.1:8420`.

## 1. The board alone

1. Unplug the counter node, or note its port. Both boards are ESP32-S3 with
   the same USB id, and the box firmware would flash onto the counter node
   without complaint. **Name the port; never let the upload choose.**
2. Plug in the XIAO ESP32-S3 Sense with its camera fitted. From
   `firmware/box-node/`: `chip-id` on that port must say ESP32-S3, then build
   and upload (`README.md` there has the commands).
3. Watch the port. Expect a `hello` line with `"camera":"ok"`, then a `box`
   line every thirty seconds (empty of sensors for now) and, every five
   minutes, a photograph.
4. Start the bridge as above. `/box` should show the first photograph.

If the camera says `absent`: reseat the ribbon. If photographs are dropped
over USB, say so; the piece size and pace are guesses.

## 2. Mount the camera and the light pad

1. Light pad **behind** the jars, camera in front, square on, lens at about
   the middle of the jars' height. The jars are read as silhouettes: the pad
   must fill the frame behind every jar from its floor to its rim.
2. Nothing between the jars and the pad, and no lamp or window lighting the
   jars from the front: front light turns a silhouette into a picture.
3. Fix the camera so it cannot be knocked; every jar's box is drawn against
   where the camera is now.
4. Keep the jars where they are from feed to feed (a mark on the shelf for
   each helps). A moved jar needs its box drawn again.
5. Look at `/box`: every jar whole, upright, not overlapping its neighbour,
   the pad bright and even behind it. The pad must be on whenever the camera
   looks; a frame taken in the dark is kept but reads nothing.

## 3. Mark the jars

On `/box/setup`, pick a jar and drag a box round the **inside** of it: bottom edge
on the jar's floor (above the thick glass base), top at the rim, sides just
inside the walls. Save. A line appears where the starter's top was read; if
it is not on the starter's top, the box is wrong or the reader is, and that
is worth a photograph sent back.

The black feeding band goes where it always goes. The reader knows it.

## 4. The air sensor and the probes

1. Wire the air sensor (any of the Grove ones in `firmware/box-node/README.md`):
   white (SDA) to D4, yellow (SCL) to D5, red to 3V3, black to GND. A DHT22
   is different: yellow to D1, white left loose. Not the Vision AI's own
   Grove port, which the XIAO cannot read. Firmware 0.3.2 or later.
2. Wire the five DS18B20 to D0, all on the one pin, three wires each, with
   **one 4.7 kΩ resistor from the data line to 3V3**. Without it none answer.
3. Restart the node. `hello` should name the sensor (`"air":"sht4x"` or another) and
   say `"probes":5`. If it says `"air":"absent"`, the `i2c` line after it lists what
   answered, and `i2c_stuck` means a wire is on the wrong pin, and `/box`
   should list five probes with readings and the air's temperature and
   humidity.
4. Find which is which: warm one in a hand and see which row moves. Name
   each and say which jar it stands in (or "the air").
5. Keep the air sensor away from the camera board and the heater: it should read
   the air the jars are in, not the electronics.

## 5. The ice bath

On `/box/calibrate`, with all five probes in one glass:

1. Fill the glass with crushed ice, add cold water to just cover it, stir.
2. Probes in the middle, tips together, off the glass. Wait three minutes.
3. Each row that says **steady at freezing** offers its offset. Press
   **Set from the ice** for each.

A probe more than a few tenths out before this is normal. One that will not
settle, or reads several degrees off in ice, is a bad joint or a bad probe.

## 6. The heater plug (last, and with a lamp first)

1. Set the Shelly Plug US Gen4 up in its own app and get it on the Wi-Fi.
   Give it a fixed address in the router. No cloud is needed; leave the
   plug's own authentication **off** (the client does not log in).
2. **Plug a lamp into it, not the heater.**
3. On `/box/heater`: type the plug's address, tick "Let Zakvaska
   switch the heater", save. Within a minute the page says what the plug is
   doing and why.
4. With the box's air under the target, the lamp should come on and stay on
   for at least three minutes. **Watch it for five minutes: it must not
   blink off and on at the 150-second mark.** That is the one thing about
   the plug that could not be checked without one: whether repeating "on,
   and off again in 150 s" each minute restarts the plug's timer.
5. The watchdog: with the lamp on, quit Zakvaska. The lamp must go off by
   itself within two and a half minutes.
6. Only then plug the heater in. The heater must have its own thermostat or
   thermal cut-out: the plug's timer is a second safety net, not the first.

The target follows the room temperature written on the jars' last feeds
unless a figure is typed in "Hold it at". The heater stays off whenever the
box has not reported for two minutes, or reads 35 °C (95 °F) or more.

## What to send back

- One photograph from `/box` with the jars in place and the pad on, and one
  an hour or two after a feed. Every threshold in the level reader is a
  first guess against drawn jars.
- What the lamp did in step 6.4.
- The `hello` line.
