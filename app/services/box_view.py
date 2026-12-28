"""What the box's page shows, worked out: how the air is, how each jar in
the box stands, the last day of both, and the one thing that is wrong if
something is. Setting any of it up is Settings' Proofing box tab.

Temperatures here are Celsius; the templates put them in the display unit.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.models import BoxFrame, Probe
from app.services import box, box_live, box_track, heater
from app.services.jars import JarCard

#: How far off its target the air may be, in Celsius, and still be right;
#: and how far before it is past a warning.
TEMP_RIGHT_C, TEMP_WARN_C = 1.5, 4.0
#: The air is judged against this when no jar's plan gives a target.
USUAL_C = 26.0
#: The gauges, end to end: the temperature's is this far either side of its
#: target, which so stands in the middle.
TEMP_GAUGE_C = 7.0
DAMP_GAUGE = (20.0, 100.0)
#: Humidity, in percent: under it a skin dries on the starter, over it the
#: box drips. Right between the middle two, a warning out to the outer two.
DAMP_LIMITS = (40.0, 55.0, 85.0, 95.0)


@dataclass(frozen=True)
class Zone:
    how: str          # "bad", "warn" or "ok": red, amber, green
    bottom: float     # percent of the gauge
    height: float


@dataclass(frozen=True)
class Gauge:
    """An upright gauge: its zones, and where the reading stands in them."""

    value: float | None
    at: float | None        # percent up the gauge
    how: str                # the zone it is in, or "" with no reading
    word: str               # the same in a word: "too cold", "right"
    zones: tuple[Zone, ...]
    target: float | None = None
    target_at: float | None = None


def _gauge(value, limits, ends, words, target=None) -> Gauge:
    low, high = ends

    def up(v: float) -> float:
        return round(min(max((v - low) / (high - low), 0.0), 1.0) * 100, 2)

    marks = [0.0, *(up(v) for v in limits), 100.0]
    names = ("bad", "warn", "ok", "warn", "bad")
    zones = tuple(
        Zone(name, a, round(b - a, 2)) for name, a, b in zip(names, marks, marks[1:], strict=False) if b > a
    )
    how = word = ""
    if value is not None:
        place = sum(value >= v for v in limits[:2]) + sum(value > v for v in limits[2:])
        how, word = names[place], words[place]
    return Gauge(
        value=value, at=None if value is None else up(value), how=how, word=word, zones=zones,
        target=target, target_at=None if target is None else up(target),
    )


def temperature(now: datetime, target_c: float | None) -> Gauge:
    """The air against what the jars' plans want, or the heater's own target."""
    reading = box_live.live.air(now)
    aim = target_c if target_c is not None else USUAL_C
    limits = (aim - TEMP_WARN_C, aim - TEMP_RIGHT_C, aim + TEMP_RIGHT_C, min(aim + TEMP_WARN_C, heater.CEILING_C))
    return _gauge(
        reading.value if reading else None, limits, (aim - TEMP_GAUGE_C, aim + TEMP_GAUGE_C),
        ("too cold", "cool", "right", "warm", "too hot"), target_c,
    )


def humidity(now: datetime) -> Gauge:
    reading = box_live.live.humidity(now)
    return _gauge(
        reading.value if reading else None, DAMP_LIMITS, DAMP_GAUGE,
        ("too dry", "dry", "right", "damp", "dripping"),
    )


@dataclass(frozen=True)
class Tile:
    """One jar in the box."""

    card: JarCard
    rise: box.RiseNow | None
    temp_c: float | None
    #: Just fed: the level it was fed at is not known yet, so there is no rise.
    settling: bool = False


@dataclass(frozen=True)
class Concern:
    """Something that needs the baker, in a few words, and where to go."""

    text: str
    action: str = ""
    href: str = ""


def tiles(session: Session, cards: list[JarCard], now: datetime) -> list[Tile]:
    """The jars the box knows of: marked in its picture, or wearing a probe.
    Left to right as they stand."""
    places = box.rois(session)
    probes: dict[int, list[Probe]] = {}
    for probe in box.probes(session):
        if probe.jar_id is not None:
            probes.setdefault(probe.jar_id, []).append(probe)
    found = []
    for card in cards:
        jar_id = card.jar.id
        if jar_id not in places and jar_id not in probes:
            continue
        reads = [
            probe.corrected(now_reads.value)
            for probe in probes.get(jar_id, [])
            if (now_reads := box_live.live.probe(probe.rom, now)) is not None
        ]
        found.append(Tile(
            card=card, rise=box.rise_now(session, card.jar, now),
            temp_c=sum(reads) / len(reads) if reads else None,
            settling=box.settling(session, card.jar, now),
        ))
    found.sort(key=lambda tile: places[tile.card.jar.id].x if tile.card.jar.id in places else 2.0)
    return found


_LEFT_OUT = {
    box_track.MOVED: ("The view has moved, so the levels are not read", "Line up the jars"),
    box_track.MISPLACED: ("A jar is in another jar's place, so the levels are not read", "See which"),
    box_track.BUSY_REASON: ("Something else is in the box, so the levels are not read", "Look"),
    box_track.DARK: ("The light is off, so the levels are not read", ""),
    box_track.BAKER: ("You left this photo out, so the levels are not read", "Change that"),
}


def concerns(session: Session, frame: BoxFrame | None, cards: list[JarCard], now: datetime, panel: dict) -> list[Concern]:
    found = []
    if frame is None:
        found.append(Concern("No photo from the box yet", "Connect it", "/settings/connections"))
    elif now - frame.taken_at > timedelta(minutes=30):
        hours = (now - frame.taken_at) / timedelta(hours=1)
        long = f"{round(hours * 60)} minutes" if hours < 2 else f"{round(hours)} hours" if hours < 48 else f"{round(hours / 24)} days"
        found.append(Concern(f"No photo from the box for {long}", "Check it", "/settings/connections"))
    elif box.expected(session, frame, now):
        pass  # the jars were just fed: of course the view has moved
    elif frame.unusual:
        text, action = _LEFT_OUT.get(frame.unusual, ("This photo was left out", "Look"))
        found.append(Concern(text, action, "/box/setup" if action else ""))
    elif cards and not box.rois(session):
        found.append(Concern("The box does not know its jars yet", "Show it", "/box/setup"))
    if frame is not None and not frame.unusual:
        for card in cards:
            if box.low_since(session, card.jar, now) is not None:
                found.append(Concern(
                    f"{card.jar.name} holds less than it was fed. Was some used?", "Open it", f"/jars/{card.jar.id}"
                ))
    if panel["running"] and panel["last_error"]:
        found.append(Concern("The heater's plug is not answering", "Heater", "/box/heater"))
    return found
