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
from app.services import box, box_live, box_track
from app.services.jars import JarCard

#: The thermometer's dial, end to end.
DIAL_C = (15.0, 35.0)
#: This near the target is on it.
NEAR_C = 1.5


@dataclass(frozen=True)
class Air:
    temp_c: float | None
    humidity: float | None
    target_c: float | None
    #: Where the needle and the target's mark stand on the dial, 0 to 1.
    temp_at: float | None
    target_at: float | None
    #: "cold", "right", "warm", or "" with nothing to compare.
    how: str


@dataclass(frozen=True)
class Tile:
    """One jar in the box."""

    card: JarCard
    rise: box.RiseNow | None
    temp_c: float | None


@dataclass(frozen=True)
class Concern:
    """Something that needs the baker, in a few words, and where to go."""

    text: str
    action: str = ""
    href: str = ""


def _on_dial(celsius: float | None) -> float | None:
    if celsius is None:
        return None
    low, high = DIAL_C
    return round(min(max((celsius - low) / (high - low), 0.0), 1.0), 4)


def air(now: datetime, panel: dict) -> Air:
    temp = box_live.live.air(now)
    humidity = box_live.live.humidity(now)
    temp_c = temp.value if temp else None
    target = panel["target_c"]
    how = ""
    if temp_c is not None and target is not None:
        off = temp_c - target
        how = "right" if abs(off) <= NEAR_C else "cold" if off < 0 else "warm"
    return Air(
        temp_c=temp_c, humidity=humidity.value if humidity else None, target_c=target,
        temp_at=_on_dial(temp_c), target_at=_on_dial(target), how=how,
    )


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
    elif frame.unusual:
        text, action = _LEFT_OUT.get(frame.unusual, ("This photo was left out", "Look"))
        found.append(Concern(text, action, "/box/setup" if action else ""))
    elif cards and not box.rois(session):
        found.append(Concern("The box does not know its jars yet", "Show it", "/box/setup"))
    if panel["running"] and panel["last_error"]:
        found.append(Concern("The heater's plug is not answering", "Heater", "/box/heater"))
    return found
