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

- a correction it made (edit_feeding, edit_note, edit_step, edit_jar,
  edit_bake_result): every field goes back to what it was before. A
  result the edit created is taken away again, and a bake it marked
  finished goes back to how it stood.

A recipe edit is not taken back: it made a new version and the old one is
still there, unchanged, to bake from or edit again.

Snoozing, dismissing and re-planning are not offered an Undo: the banner
and the bake page already put those right in one tap.

`before()` is taken just ahead of the write, `record()` just after, and the
two together are kept on the message as its `action_json`.
"""

from __future__ import annotations

import enum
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
from app.services import jars as jar_service

ASSISTANT = SOURCE_ASSISTANT

#: The tools whose writes are on a bake's steps.
_STEP_TOOLS = frozenset({"start_step", "finish_step", "answer_peak", "edit_step"})

#: The corrections whose rows are put back field by field: the model, the
#: argument naming the row, and the columns the tool may change.
_ROW_TOOLS: dict[str, tuple[type, str, tuple[str, ...]]] = {
    "edit_feeding": (Feeding, "feeding_id", (
        "fed_at", "starter_g", "flour_g", "water_g", "flour_type", "water_temp_c",
        "ambient_temp_c", "notes", "edited_by", "edited_at",
    )),
    "edit_note": (Observation, "observation_id", ("notes", "peaked", "edited_by", "edited_at")),
    "edit_jar": (Jar, "jar_id", (
        "name", "origin", "culture_name", "flour_type", "state", "feeds_per_day",
        "feed_interval_room_h", "feed_interval_fridge_h", "is_control", "cap_color", "notes",
    )),
}
_RESULT_FIELDS = ("rating", "crust", "crumb", "taste", "rise", "next_time")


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


def _plain(value: Any) -> Any:
    """A column's value as JSON: a time as ISO, an enum as its value."""
    if isinstance(value, datetime):
        return {"t": value.isoformat()}
    if isinstance(value, enum.Enum):
        return value.value
    return value


def _columns(row: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    return {key: _plain(getattr(row, key)) for key in fields}


def _restore(model: type, row: Any, values: dict[str, Any]) -> None:
    for key, value in values.items():
        if isinstance(value, dict) and "t" in value:
            value = datetime.fromisoformat(value["t"])
        else:
            enum_class = getattr(model.__table__.c[key].type, "enum_class", None)
            if enum_class is not None and value is not None:
                value = enum_class(value)
        setattr(row, key, value)


def _result_state(bake: Bake) -> dict[str, Any]:
    result = bake.result
    return {
        "result": None if result is None else {key: getattr(result, key) for key in _RESULT_FIELDS},
        "status": bake.status.value,
        "started_at": _iso(bake.started_at),
        "finished_at": _iso(bake.finished_at),
    }


def before(session: Session, name: str, args: dict[str, Any]) -> dict[str, Any] | None:
    """What a write is about to change, taken before it runs."""
    if name in _ROW_TOOLS:
        model, key, fields = _ROW_TOOLS[name]
        row = session.get(model, _int(args.get(key)))
        if row is None:
            return None
        return {"row": name, "id": row.id, "before": _columns(row, fields)}
    if name == "edit_bake_result":
        bake = session.get(Bake, _int(args.get("bake_id")))
        if bake is None:
            return None
        return {"result_of": bake.id, **_result_state(bake)}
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
    if name in _ROW_TOOLS and snapshot is not None and result.get("edited"):
        model, _key, fields = _ROW_TOOLS[name]
        row = session.get(model, snapshot["id"])
        if row is None:
            return None
        after = _columns(row, fields)
        if after == snapshot["before"]:
            return None
        return {"kind": "row", "tool": name, "id": row.id, "before": snapshot["before"], "after": after}
    if name == "edit_bake_result" and snapshot is not None and result.get("edited"):
        bake = session.get(Bake, snapshot["result_of"])
        if bake is None:
            return None
        session.refresh(bake)
        was = {k: v for k, v in snapshot.items() if k != "result_of"}
        return {"kind": "result", "bake_id": bake.id, "before": was, "after": _result_state(bake)}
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
    if kind == "row":
        return _undo_row(session, action, now)
    if kind == "result":
        return _undo_result(session, action)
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


def _undo_row(session: Session, action: dict[str, Any], now: datetime) -> Undone:
    found = _ROW_TOOLS.get(action.get("tool", ""))
    if found is None:
        raise UndoError("That cannot be undone here.")
    model, _key, fields = found
    row = session.get(model, _int(action.get("id")))
    if row is None:
        raise UndoError("That is not in the notebook any more.")
    if _columns(row, fields) != action.get("after"):
        raise UndoError("It has been changed again since, so it is left as it is.")
    if model is Jar:
        # Through the service, so a state put back is logged as the edit was.
        values = dict(action["before"])
        probe = Jar()
        _restore(Jar, probe, values)
        jar_service.update_jar(
            session, row, state_note="Undone in the assistant panel",
            **{key: getattr(probe, key) for key in values},
        )
    else:
        _restore(model, row, action["before"])
    session.flush()
    alert_service.reconcile(session, now)
    return Undone("Change taken back.")


def _undo_result(session: Session, action: dict[str, Any]) -> Undone:
    bake = session.get(Bake, _int(action.get("bake_id")))
    if bake is None:
        raise UndoError("That bake is not in the notebook any more.")
    if _result_state(bake) != action.get("after"):
        raise UndoError("The result has been changed again since, so it is left as it is.")
    was = action["before"]
    if was["result"] is None:
        if bake.result is not None:
            # The edit made this result; taking it back takes it away.
            session.delete(bake.result)
    else:
        for key, value in was["result"].items():
            setattr(bake.result, key, value)
    bake.status = BakeStatus(was["status"])
    bake.started_at = _parse(was["started_at"])
    bake.finished_at = _parse(was["finished_at"])
    session.flush()
    session.refresh(bake)
    return Undone("Result taken back.")
