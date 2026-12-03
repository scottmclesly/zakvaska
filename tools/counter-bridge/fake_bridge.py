#!/usr/bin/env python3
"""
fake_bridge.py - a scale and a pair of hands that are not there.

Posts a simulated scale's live readings to a running Zakvaska, exactly as
bridge.py would from the real counter node, and plays the baker: it watches
the feeding station (GET /api/station/state) and does what each step asks.
For trying the station, and for showing it, with no scale on the counter.

    python fake_bridge.py --url http://127.0.0.1:8421
    python fake_bridge.py --overshoot 12        # pour 12 g too much water
    python fake_bridge.py --lift-in water       # lift the jar mid-pour
    python fake_bridge.py --sleep-in flour      # the scale naps mid-step
    python fake_bridge.py --hold discard        # stop acting once that step is up
    python fake_bridge.py --hold water --hold-after 1   # ... after the first part of the pour
    python fake_bridge.py --press               # also press Done and Save
    python fake_bridge.py --knock               # ... by pressing the scale twice instead
    python fake_bridge.py --tap water=04aa01 --tap flour=04aa02   # tap ingredient tags

Start it, then pick a jar on /station, either way (same jar or clean jar). Without --press, Mix's "Done" and the
final "Save" are yours to tap. Needs nothing but Python.

A Zakvaska with anything paired wants a paired bridge's token from this too.
It reads the same file bridge.py does (--token-file, $ZAKVASKA_BRIDGE_TOKEN_FILE,
~/.config/zakvaska/bridge-token), and never takes one on the command line.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from bridge import TokenFileError, read_token, token_file, with_token
from scale_sim import SimScale

RATE_HZ = 5.0


class Zakvaska:
    def __init__(self, url: str, token: str | None = None) -> None:
        self.url = url.rstrip("/")
        self.token = token

    def _send(self, path: str, data: bytes | None, kind: str) -> dict:
        req = urllib.request.Request(self.url + path, data=data,
                                     headers=with_token({"Content-Type": kind} if data else {}, self.token))
        with urllib.request.urlopen(req, timeout=3) as resp:
            body = resp.read()
        return json.loads(body) if body.startswith(b"{") else {}

    def live(self, payload: dict) -> list[str]:
        answer = self._send("/api/sensors/scale/live", json.dumps(payload).encode(), "application/json")
        return answer.get("commands", [])

    def tag(self, uid: str) -> None:
        self._send("/api/sensors/tag", json.dumps({"uid": uid}).encode(), "application/json")

    def tag_gone(self, uid: str) -> None:
        self._send("/api/sensors/tag", json.dumps({"uid": uid, "present": False}).encode(), "application/json")

    def state(self) -> dict:
        return self._send("/api/station/state", None, "")

    def press(self, action: str) -> None:
        self._send("/station/press", urllib.parse.urlencode({"action": action}).encode(),
                   "application/x-www-form-urlencoded")


class Baker:
    """Does the next physical thing the station is waiting for."""

    def __init__(self, scale: SimScale, args) -> None:
        self.scale, self.args = scale, args
        self.done: set[str] = set()   # things done once per step
        self.step = None
        self.acts = 0                 # things done in the step in hand
        self.wait_until = 0.0

    def once(self, what: str) -> bool:
        key = f"{self.step}:{what}"
        if key in self.done:
            return False
        self.done.add(key)
        self.acts += 1
        return True

    def act(self, session: dict, zk: Zakvaska) -> None:
        scale, args = self.scale, self.args
        step = session["step"] + (":" + session["name"] if session["step"] == "flour" else "")
        if step != self.step:
            self.step = step
            self.acts = 0
            self.wait_until = scale.t + 1.2   # a person takes a moment to read the card
        name = session["step"]
        # A card is up ("up next", or the tick for the last step): read it.
        if session.get("phase", "measure") != "measure" and name != "summary":
            self.wait_until = scale.t + 0.6
            return
        if scale.t < self.wait_until or scale.moving:
            return
        if args.hold == name and self.acts >= args.hold_after:
            return
        if name == "clear":
            if self.once("lift"):
                scale.lift()
        elif name == "jar_on":
            if self.once("put"):
                if session.get("mode") == "clean":
                    scale.put(args.clean_jar, over=0.6)       # empty: just the jar
                else:
                    scale.put(session["empty_g"] + args.contents, over=0.6)
        elif name == "starter":
            if self.once("spoon-a"):
                scale.add(session["target_g"] * 0.6, over=2.0)
                self.wait_until = scale.t + 3.0
            elif self.once("spoon-b"):
                scale.add(session["target_g"] * 0.4 + args.discard_miss, over=2.0)
        elif name == "discard":
            if self.once("lift"):
                scale.lift()
                self.wait_until = scale.t + 3.0   # to the bin and back
            elif self.once("back"):
                scale.put(session["empty_g"] + session["target_g"] + args.discard_miss, over=0.6)
        elif name in ("water", "flour") and name in args.taps and self.once("tap"):
            # Tap the ingredient's tag before pouring, as a person would.
            zk.tag(args.taps[name])
            self.untap = (args.taps[name], scale.t + 1.0)
            self.wait_until = scale.t + 1.5
        elif name in ("water", "flour"):
            target = session["target_g"]
            over = args.overshoot if name == "water" else 0.0
            if name == "flour" and session["buttons"] and self.once("offer"):
                if args.press:
                    zk.press("scale_flour" if args.scale_flour else "keep_flour")
                return
            if self.once("pour-a"):
                scale.add(target * 0.6, over=3.0)
                self.wait_until = scale.t + 4.5
                if args.lift_in == name:
                    self.done.discard(f"{self.step}:lifted")
            elif args.lift_in == name and self.once("lifted"):
                self.before = scale.load
                scale.lift()
                self.wait_until = scale.t + 3.0
            elif args.lift_in == name and self.once("put-back"):
                scale.put(self.before, over=0.5)
                self.wait_until = scale.t + 2.0
            elif args.sleep_in == name and self.once("sleep"):
                scale.sleep()
                self.wait_until = scale.t + 8.0
            elif args.sleep_in == name and self.once("wake"):
                scale.wake()
                self.wait_until = scale.t + 2.5
            elif self.once("pour-b"):
                # Read the target again: the flour may have been scaled.
                scale.add(target - target * 0.6 + over, over=3.0)
            elif args.fidget == name:
                # A hand that will not keep still: the weight never settles,
                # so the step stays up to be looked at.
                self.flip = -getattr(self, "flip", 1)
                scale.add(self.flip, over=0.2)
                self.wait_until = scale.t + 0.5
        elif name in ("mix", "stir"):
            if self.once("spoon-in"):
                scale.wobble_g = 5.0
                scale.add(24.0, over=0.4)
                self.wait_until = scale.t + 4.0
            elif self.once("spoon-out"):
                scale.add(-25.0, over=0.4)
                scale.wobble_g = 0.0
                self.wait_until = scale.t + 1.5
            elif args.knock:
                self.knock()
            elif args.press and self.once("done"):
                zk.press("done")
        elif name == "summary":
            if args.knock:
                self.knock()
            elif args.press and self.once("save"):
                zk.press("save")

    def knock(self) -> None:
        """Press the scale twice, as a floury hand would for the button."""
        scale, grams = self.scale, self.args.knock_g
        # Left alone until it is at rest, then down and up, twice.
        moves = (("rest", 0.0, 1.6), ("down-1", grams, 0.4), ("up-1", -grams, 0.5),
                 ("down-2", grams, 0.4), ("up-2", -grams, 0.5))
        for what, by, wait in moves:
            if self.once(what):
                if by:
                    scale.add(by, over=0.1)
                self.wait_until = scale.t + wait
                return


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8420")
    ap.add_argument("--clean-jar", type=float, default=405.0, help="what the clean jar weighs, for a clean-jar feed")
    ap.add_argument("--contents", type=float, default=180.0, help="starter in the jar to begin with")
    ap.add_argument("--discard-miss", type=float, default=1.0, help="grams left over the keep amount")
    ap.add_argument("--overshoot", type=float, default=0.0, help="grams of water too many")
    ap.add_argument("--scale-flour", action="store_true", help="with --press: take the offer to scale the flour")
    ap.add_argument("--lift-in", choices=["water", "flour"], help="lift the jar part way through this step")
    ap.add_argument("--sleep-in", choices=["water", "flour"], help="let the scale switch off part way through")
    ap.add_argument("--fidget", choices=["water", "flour"],
                    help="after pouring in this step, keep the weight twitching so it never settles")
    ap.add_argument("--hold", help="stop acting when this step is reached (the scale keeps reading)")
    ap.add_argument("--hold-after", type=int, default=0, help="with --hold: do this many things in that step first")
    ap.add_argument("--press", action="store_true", help="press Done and Save as well")
    ap.add_argument("--knock", action="store_true",
                    help="press the scale twice for Done and Save, instead of the screen")
    ap.add_argument("--knock-g", type=float, default=300.0, help="how hard a press on the scale is")
    ap.add_argument("--start-load", type=float, default=0.0, help="grams on the scale to begin with")
    ap.add_argument("--drift", type=float, default=0.0, help="what the empty scale wrongly reads")
    ap.add_argument("--tap", action="append", default=[], metavar="STEP=UID",
                    help="tap this ingredient tag at the start of a step: water=04aa..., flour=04bb...")
    ap.add_argument("--tag", help="a jar tag's UID (hex) to hold on the reader the whole time")
    ap.add_argument("--seconds", type=float, default=0.0, help="stop after this long (0: run until Ctrl-C)")
    ap.add_argument("--token-file", metavar="PATH", default=None,
                    help="the file holding a paired bridge's token, as for bridge.py")
    args = ap.parse_args()
    token, path = None, token_file(args.token_file)
    if path is not None:
        try:
            token = read_token(path)
        except TokenFileError as e:
            raise SystemExit(f"fake_bridge: {e}") from None

    args.taps = dict(pair.split("=", 1) for pair in args.tap)
    zk = Zakvaska(args.url, token)
    scale = SimScale()
    scale.load, scale.zero = args.start_load, -args.drift
    baker = Baker(scale, args)
    dt = 1.0 / RATE_HZ
    was_on = True
    last_tag = float("-inf")
    started = time.monotonic()
    print(f"simulated scale -> {args.url}  (Ctrl-C to stop)")
    while not args.seconds or time.monotonic() - started < args.seconds:
        tick = time.monotonic()
        scale.advance(dt)
        try:
            if args.tag and tick - last_tag >= 5.0:   # as the node does while a tag stays
                zk.tag(args.tag)
                last_tag = tick
            reading = scale.read()
            if reading is None:
                if was_on:
                    zk.live({"state": "scale_off"})
                was_on = False
            else:
                if not was_on:
                    zk.live({"state": "connecting"})
                    zk.live({"state": "ready"})
                was_on = True
                for command in zk.live({"g": reading[0], "stable": reading[1]}):
                    if command == "tare":
                        scale.tare()
            untap = getattr(baker, "untap", None)
            if untap and scale.t >= untap[1]:
                zk.tag_gone(untap[0])
                baker.untap = None
            session = zk.state().get("session")
            if session:
                baker.act(session, zk)
            elif baker.step is not None:
                baker.__init__(scale, args)
        except (urllib.error.URLError, OSError) as e:
            print(f"cannot reach Zakvaska: {e}")
            time.sleep(2)
        time.sleep(max(0.0, dt - (time.monotonic() - tick)))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
