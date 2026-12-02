# counter-bridge

Forwards the counter node's events from USB serial to Zakvaska, until the node
has Wi-Fi of its own.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python bridge.py                 # posts to http://127.0.0.1:8420
.venv/bin/python bridge.py --dry-run --verbose   # just show what the board says
```

It finds the board by its USB id, posts each `weight` and `tare` to
`POST /api/sensors/scale`, the live weight to `POST /api/sensors/scale/live`
(passing a `tare` in the answer back to the scale), a jar tag arriving or
leaving to `POST /api/sensors/tag`, and holds events in memory while Zakvaska is not
running. If more than one Espressif board is plugged in it stops and asks for
`--port`, because they all look alike.

## Pairing

A Zakvaska with nothing paired takes the bridge's posts as it always did.
Once anything is paired with it (a counter node on Wi-Fi, or a bridge), every
post has to carry a paired bridge's token, from the same computer as much as
from any other. So the bridge is paired too:

1. In Zakvaska: Settings, Counter node, **Pair a bridge**. The token is
   shown once. Zakvaska keeps only its SHA-256 and cannot show it again.
2. Give it to the bridge in a file only you can read:

   ```bash
   mkdir -p ~/.config/zakvaska
   pbpaste > ~/.config/zakvaska/bridge-token      # or paste it in an editor
   chmod 600 ~/.config/zakvaska/bridge-token
   ```

   `./install_agent.sh` does this for you: it asks for the token to be
   pasted (nothing shows as you paste) and points the agent at the file.

The bridge looks in `--token-file PATH`, else `$ZAKVASKA_BRIDGE_TOKEN_FILE`,
else `~/.config/zakvaska/bridge-token` if it is there, and sends the token as
`X-Node-Token` with every post, the heartbeat and the box's posts included.
It will not start on a token file that group or others can read, and says
how to put that right. There is no `--token` option: a command line can be
read by every program on the computer. The token is never written to the log.

A bridge that is turned away (401: not paired, or unpaired since) says so
once in its log and asks again once a minute. Settled weights wait in memory
meanwhile and go out when it is let in; the Settings card says "The bridge on
this computer needs pairing too". **Unpair** on that card stops a token
working. Pairing the same name again makes a new one.

## Trying the feeding station with no scale

`fake_bridge.py` is a simulated scale and a pair of hands. It posts live
readings exactly as the real bridge does and plays the baker, doing what
each step of the feeding station asks for:

```bash
python fake_bridge.py --url http://127.0.0.1:8421            # then pick a jar on /station
python fake_bridge.py --url http://127.0.0.1:8421 --press    # presses Done and Save too
python fake_bridge.py --overshoot 12 --lift-in water --sleep-in flour
```

It needs only Python. The scale itself is `scale_sim.py`, which the app's
tests drive too. Stop the real bridge first if it is posting to the same
Zakvaska: two scales at once make no sense to it. It reads the same token
file as the bridge, for a Zakvaska that has something paired.

## The box node, and two boards at once

The proofing box's node (`firmware/box-node/`) normally posts to Zakvaska
itself over Wi-Fi. Plugged into this computer instead (built with
`-DUSE_WIFI=0`), the same bridge carries it:

```bash
python bridge.py --node box-node --url http://127.0.0.1:8420
```

Its readings go to `/api/sensors/box`; its photographs arrive as numbered
pieces, are put back together, checked against their CRC-32 and posted to
`/api/sensors/box/image`. A photograph with a piece missing or damaged is
dropped and said, never posted.

Every Espressif board with native USB has the same USB id. With one plugged
in, it is taken to be the one. With several, each is asked who it is (a node
says its name in its first line) and `--node` picks; if that does not settle
it the bridge stops and asks for `--port`, because reading the wrong board
for hours is worse than not starting.

## Sharing the port with Zakvaska

The bridge opens the port for itself alone, and gives it up when asked.
Every two seconds it tells Zakvaska which port it is on
(`POST /api/nodes/bridge`); when Zakvaska needs the node itself (pairing,
an update, a flash) the answer is `{"release": seconds}`, and the bridge
closes the port, says so, and opens it again when the answer stops asking
or the time runs out. A Zakvaska from before this simply says 404 and the
bridge carries on as it always did.

A bridge started before this was written does neither. After updating,
restart it once (`./install_agent.sh` again does that).

## Running it all the time

```bash
./install_agent.sh                         # posts to http://127.0.0.1:8420
./install_agent.sh http://127.0.0.1:8421   # or to another Zakvaska
./install_agent.sh --token-from FILE       # take the pairing token from a file
./install_agent.sh --no-token              # do not ask for one
./uninstall_agent.sh                       # the token file is left alone
./uninstall_agent.sh --forget-token        # ... or deleted with it
```

`install_agent.sh` makes the venv here if there is none, installs pyserial and
registers a per-user launchd agent (`io.github.scottmclesly.zakvaska-bridge`)
that starts at login and is restarted if it exits. Run it again to change the
address or the token; a token already in place is kept unless a new one is
given. The token is written to `~/.config/zakvaska/bridge-token` with mode
0600 and the agent is started with `--token-file` naming it. Everything the bridge says, and each change in the board's state,
goes to `~/Library/Logs/zakvaska-bridge.log`:

```
21:03:13 board: {"type":"hello","node":"counter-node","fw":"0.1.0","board":"esp32s3","selftest":"ok"}
21:03:13 board: {"type":"status","state":"scanning","ts":374}
```

### A Zakvaska to post to, before the installed one can take it

The scale endpoint arrived in Zakvaska 1.4.0. Until the installed app is that
new, `./install_sandbox_agent.sh` runs a second Zakvaska from this checkout on
port 8421, with its own empty notebook in `data/counter-node-sandbox/`, as a
launchd agent of its own (log: `~/Library/Logs/zakvaska-sandbox.log`).
`./uninstall_sandbox_agent.sh` removes it.

If macOS refuses the agent access to a repo kept under `~/Documents`, the log
says "Operation not permitted": allow it under System Settings, Privacy &
Security, Files and Folders.

The latest weight then shows at the bottom of Zakvaska's home page, and at
`GET /api/sensors/scale/latest`.

Tests need only pytest: `python -m pytest tools/counter-bridge/test_bridge.py`
from the repo root.
