"""Sensor ingest. So far one sensor: the kitchen scale on the counter.

These are the endpoints the bridge posts to. A node on Wi-Fi posts its lines
to `/api/nodes/lines` instead (`routes/nodes.py`), and both end in the same
places. Once anything is paired, a post here has to carry a paired bridge's
token, from this machine as much as from any other
(`docs/node-protocol.md`, section 4; `services/bridges.py`).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.db import get_session
from app.models.base import utcnow
from app.services import bridges, node_lines, scale_live
from app.services import scale as scale_service

router = APIRouter(prefix="/api/sensors")

Db = Annotated[Session, Depends(get_session)]


def paired_bridge(request: Request, session: Db) -> None:
    """Turn away a post that no paired bridge sent, wherever it came from.
    With nothing paired at all, nothing changes."""
    host = request.client.host if request.client else None
    if not bridges.admit(session, request.headers.get("x-node-token"), host):
        raise HTTPException(status_code=401, detail="This needs a paired bridge's token.")


Guarded = Depends(paired_bridge)


@router.post("/scale", status_code=201, dependencies=[Guarded])
def post_scale(payload: Annotated[Any, Body()], session: Db) -> JSONResponse:
    try:
        event = scale_service.record(session, payload)
    except scale_service.ScaleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if event.kind == "tare":
        scale_live.hub.tared()  # a feed under way keeps its weights (`station`)
    return JSONResponse({"ok": True, "id": event.id}, status_code=201)


@router.get("/scale/latest")
def scale_latest(session: Db) -> JSONResponse:
    return JSONResponse(scale_service.latest_json(session, utcnow()))


#: What the counter node says about its link to the scale. Anything else in a
#: `state` is ignored rather than refused: a newer node may say more.
NODE_STATES = frozenset(
    {"scanning", "connecting", "ready", "scale_off", "disconnected", "not_grams", "grams"}
)


@router.post("/scale/live", dependencies=[Guarded])
def post_scale_live(payload: Annotated[Any, Body()], session: Db) -> JSONResponse:
    """The live weight, about five times a second, and the node's link state.

    `{"g": 412.0, "stable": false}` is a reading; `{"state": "scanning"}` is
    the node saying where it is with the scale; `{"ack": "4444", "ok": true}`
    is whether the scale took a command it was passed; and
    `{"food": "Bread flour"}` is a food confirmed on the scale itself, with
    its SET key. None of it is stored: see
    `app/services/scale_live.py`. The answer carries any command waiting for
    the scale (`{"commands": ["tare"]}`), which the bridge passes on.
    """
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="The body must be one JSON object.")
    try:
        node_lines.take_live(session, payload)
    except node_lines.LineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse({"ok": True, "commands": node_lines.counter_commands(session)})


@router.post("/tag", dependencies=[Guarded])
def post_tag(payload: Annotated[Any, Body()], session: Db) -> JSONResponse:
    """The NFC reader on the counter node: a jar's tag arrived, or left.

    `{"uid": "04a1b2c3d4e5f6"}` says the tag is on the reader (the node says
    so on arrival and every few seconds while it stays);
    `{"uid": "...", "present": false}` says it has gone, and
    `{"present": false}` alone says the reader has nothing on it. Not stored:
    see `app/services/jar_ident.py`. The answer names the jar or the
    ingredient the tag marks, if it has been given to one. An ingredient's
    tag arriving is a tap: the feed in progress is told.
    """
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="The body must be one JSON object.")
    try:
        tag = node_lines.take_tag(session, payload)
    except node_lines.LineError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if tag is None:
        return JSONResponse({"ok": True, "jar": None, "ingredient": None})
    return JSONResponse({"ok": True, "jar": tag.jar_name, "ingredient": tag.ingredient_name})
