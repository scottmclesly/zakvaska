"""Replay every feed in a notebook through the box's rise, as the pages
would have shown it photograph by photograph, and list every feed whose jar
showed a rise it cannot have had in its first hour.

    python scripts/replay_rises.py [path/to/zakvaska.db] [-v]

The notebook is opened read-only and nothing is written. Exit status 1 when
any feed jumps.
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.models import RiseReading  # noqa: E402
from app.services import box  # noqa: E402

#: No starter climbs this far within an hour of being fed...
FIRST_HOUR_PCT = 40.0
#: ...or by this much between two photographs.
STEP_PCT = 25.0
FIRST_HOUR = timedelta(hours=1)


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text)


def feeds(db: sqlite3.Connection) -> list[tuple[str, int, datetime, list[RiseReading], dict[int, tuple[float, datetime]]]]:
    """Each feed with the readings up to the next one, and the jar's marks."""
    found = []
    for jar_id, name in db.execute("select id, name from jar order by id"):
        fed = [_when(at) for (at,) in db.execute("select fed_at from feeding where jar_id = ? order by fed_at", (jar_id,))]
        rows = [
            RiseReading(jar_id=jar_id, frame_id=frame, taken_at=_when(at), level=level, confidence=confidence)
            for frame, at, level, confidence in db.execute(
                "select frame_id, taken_at, level, confidence from rise_reading where jar_id = ? order by taken_at",
                (jar_id,),
            )
        ]
        marks = {
            frame: (level, _when(at)) for frame, level, at in db.execute(
                "select frame_id, level, labelled_at from rise_label where jar_id = ? and level is not null", (jar_id,)
            )
        }
        for i, at in enumerate(fed):
            until = fed[i + 1] if i + 1 < len(fed) else datetime.max
            part = [r for r in rows if at <= r.taken_at < until]
            if part:
                found.append((name, jar_id, at, part, marks))
    return found


def shown(part: list[RiseReading], marks: dict[int, tuple[float, datetime]], upto: int, *, marked: bool):
    """The rise as it stood when photograph `upto` was the newest."""
    seen = part[: upto + 1]
    known = {f: level for f, (level, at) in marks.items() if at <= seen[-1].taken_at + box.KEEP_EVERY} if marked else {}
    rise = box._one_rise(box._corrected(seen, known))
    if getattr(rise, "settling", False) or rise.low_since is not None or not rise.points:
        return None
    return rise.points[-1].rise_pct if rise.points[-1].at == seen[-1].taken_at else None


def replay(path: str, verbose: bool = False) -> int:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    bad = total = 0
    for name, _, fed_at, part, marks in feeds(db):
        total += 1
        for marked in (False, True):
            before, worst = 0.0, None
            for i, reading in enumerate(part):
                if reading.taken_at - fed_at > FIRST_HOUR:
                    break
                pct = shown(part, marks, i, marked=marked)
                if pct is None:
                    continue
                if (pct > FIRST_HOUR_PCT or pct - before > STEP_PCT) and (worst is None or pct > worst[1]):
                    worst = (reading.taken_at, pct)
                before = pct
            if worst or verbose:
                first = [
                    f"{'-' if (p := shown(part, marks, i, marked=marked)) is None else round(p)}"
                    for i, r in enumerate(part) if r.taken_at - fed_at <= FIRST_HOUR
                ]
                print(f"{'JUMP' if worst else 'ok  '} {name:10} fed {fed_at:%Y-%m-%d %H:%M} "
                      f"{'marks' if marked else 'read '} {' '.join(first)}"
                      + (f"   <- {worst[1]:.0f}% at {worst[0]:%H:%M}" if worst else ""))
            if worst:
                bad += 1
                break
    print(f"{total} feeds with photographs, {bad} with a jump in the first hour")
    return 1 if bad else 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    sys.exit(replay(args[0] if args else "data/zakvaska.db", verbose="-v" in sys.argv))
