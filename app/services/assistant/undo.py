"""Taking back what the assistant panel wrote.

Each write the panel's assistant makes is shown as one line ("Logged a feed
for Old Rye at 19:32") with an Undo. Undo puts back exactly what the write
changed, and only while nothing has been done on top of it since: a feed
that a later feed follows, or a step that has been tapped again on the bake
page, is left alone, because taking it back would undo the baker's work
too.

What can be taken back:

- a feed it logged (the row goes, and the jar's schedule returns to where
  it stood, since a late feed may have moved it);
- a note it wrote on a jar (the observation goes);
- a note it added to a bake's step, and a step it started or finished, or
  a peak it recorded (each step goes back to what it was, and the bake to
  planned if the assistant's tap was what started it).

Snoozing, dismissing and re-planning are not offered an Undo: the banner
and the bake page already put those right in one tap.

`before()` is taken just ahead of the write, `record()` just after, and the
two together are kept on the message as its `action_json`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.bake import Bake, BakeStageLog
from app.models.enums import BakeStatus
from app.models.feeding import SOURCE_ASSISTANT, Feeding
from app.models.jar import Jar
from app.models.observation import Observation
from app.services import alerts as alert_service

ASSISTANT = SOURCE_ASSISTANT

#: The tools whose writes are on a bake's steps.
_STEP_TOOLS = frozenset({"start_step", "finish_step", "answer_peak"})


class UndoError(ValueError):
    """It cannot be taken back. The message is fit to show the baker."""


def _iso(moment: datetime | None) -> str | None:
    return moment.isoformat() if moment is not None else None


def _parse(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _step_state(row: BakeStageLog) -> dict[str, Any]:
    return {
        "start": _iso(row.actual_start),
        "end": _iso(row.actual_end),
        "source": row.source,
        "notes": row.notes,
        "at_peak": row.at_peak,
    }


def _bake_state(bake: Bake) -> dict[str, Any]:
    return {
        "status": bake.status.value,
        "started_at": _iso(bake.started_at),
        "steps": {str(row.id): _step_state(row) for row in bake.stage_logs},
    }


def _int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def before(session: Session, name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """What a write is about to change, taken before it runs."""
    if name == "log_feeding":
        jar = session.get(Jar, _int(args.get("jar_id")))
        if jar is None:
            return None
        return {"jar_id": jar.id, "anchor": _iso(jar.schedule_anchor_utc)}
    if name in _STEP_TOOLS or (name == "add_note" and args.get("bake_id") is not None):
        bake = session.get(Bake, _int(args.get("bake_id")))
        if bake is None:
            return None
        return {"bake_id": bake.id, **_bake_state(bake)}
    return None


def record(
    session: Session,
    name: str,
    snapshot: dict[str, Any] | None,
    result: dict[str, Any],
) -> dict[str, Any] | None:
    """How to take back the write that just ran, or None if it cannot be."""
    if name == "log_feeding" and result.get("logged") and snapshot is not None:
        return {
            "kind": "feeding",
            "feeding_id": result.get("feeding_id"),
            "jar_id": snapshot["jar_id"],
            "anchor": snapshot["anchor"],
        }
    if name == "add_note" and result.get("observation_id") is not None:
        return {"kind": "observation", "observation_id": result["observation_id"]}
    if snapshot is not None and "steps" in snapshot:
        bake = session.get(Bake, snapshot["bake_id"])
        if bake is None:
            return None
        after = _bake_state(bake)
        changed = {
            key: {"before": was, "after": after["steps"][key]}
            for key, was in snapshot["steps"].items()
            if key in after["steps"] and after["steps"][key] != was
        }
        if not changed:
            return None
        return {
            "kind": "steps",
            "bake_id": bake.id,
            "bake_before": {"status": snapshot["status"], "started_at": snapshot["started_at"]},
            "bake_after": {"status": after["status"], "started_at": after["started_at"]},
            "steps": changed,
        }
    return None


@dataclass(frozen=True)
class Undone:
    text: str


def undo(session: Session, action: dict[str, Any], now: datetime) -> Undone:
    """Take one write back, or raise UndoError saying why not. Commits nothing."""
    kind = action.get("kind")
    if kind == "feeding":
        return _undo_feeding(session, action, now)
    if kind == "observation":
        return _undo_observation(session, action)
    if kind == "steps":
        return _undo_steps(session, action, now)
    raise UndoError("That cannot be undone here.")


def _undo_feeding(session: Session, action: dict[str, Any], now: datetime) -> Undone:
    feeding = session.get(Feeding, _int(action.get("feeding_id")))
    if feeding is None:
        raise UndoError("That feed is not in the notebook any more.")
    if feeding.source != ASSISTANT:
        raise UndoError("That feed has been changed since; put it right on the jar's page.")
    later = session.scalar(
        select(Feeding.id)
        .where(Feeding.jar_id == feeding.jar_id, Feeding.fed_at > feeding.fed_at)
        .limit(1)
    )
    if later is not None:
        raise UndoError("A later feed follows it, so it is left as it is.")
    jar = session.get(Jar, feeding.jar_id)
    session.delete(feeding)
    if jar is not None:
        jar.schedule_anchor_utc = _parse(action.get("anchor"))
    session.flush()
    alert_service.reconcile(session, now)
    return Undone("Feed taken back.")


def _undo_observation(session: Session, action: dict[str, Any]) -> Undone:
    seen = session.get(Observation, _int(action.get("observation_id")))
    if seen is None:
        raise UndoError("That note is not in the notebook any more.")
    if seen.source != ASSISTANT:
        raise UndoError("That note has been changed since.")
    session.delete(seen)
    session.flush()
    return Undone("Note taken back.")


def _undo_steps(session: Session, action: dict[str, Any], now: datetime) -> Undone:
    bake = session.get(Bake, _int(action.get("bake_id")))
    if bake is None:
        raise UndoError("That bake is not in the notebook any more.")
    rows = {str(row.id): row for row in bake.stage_logs}
    for key, change in action.get("steps", {}).items():
        row = rows.get(key)
        if row is None or _step_state(row) != change["after"]:
            raise UndoError("That step has been changed since; put it right on the bake page.")
    for key, change in action["steps"].items():
        row, was = rows[key], change["before"]
        row.actual_start = _parse(was["start"])
        row.actual_end = _parse(was["end"])
        row.source = was["source"]
        row.notes = was["notes"]
        row.at_peak = was["at_peak"]
    # The bake goes back to planned only if the assistant's tap began it and
    # nothing else has moved it on since.
    bake_before, bake_after = action.get("bake_before", {}), action.get("bake_after", {})
    if (
        bake.status.value == bake_after.get("status")
        and _iso(bake.started_at) == bake_after.get("started_at")
        and not any(row.actual_start for row in bake.stage_logs)
    ):
        bake.status = BakeStatus(bake_before.get("status", bake.status.value))
        bake.started_at = _parse(bake_before.get("started_at"))
    session.flush()
    alert_service.reconcile(session, now)
    return Undone("Taken back.")
