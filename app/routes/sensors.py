"""Sensor ingest. So far one sensor: the kitchen scale on the counter."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.db import get_session
from app.models.base import utcnow
from app.services import scale as scale_service
from app.services import scale_live

router = APIRouter(prefix="/api/sensors")

Db = Annotated[Session, Depends(get_session)]


@router.post("/scale", status_code=201)
def post_scale(payload: Annotated[Any, Body()], session: Db) -> JSONResponse:
    try:
        event = scale_service.record(session, payload)
    except scale_service.ScaleError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse({"ok": True, "id": event.id}, status_code=201)


@router.get("/scale/latest")
def scale_latest(session: Db) -> JSONResponse:
    return JSONResponse(scale_service.latest_json(session, utcnow()))


#: What the counter node says about its link to the scale. Anything else in a
#: `state` is ignored rather than refused: a newer node may say more.
NODE_STATES = frozenset(
    {"scanning", "connecting", "ready", "scale_off", "disconnected", "not_grams", "grams"}
)


@router.post("/scale/live")
def post_scale_live(payload: Annotated[Any, Body()]) -> JSONResponse:
    """The live weight, about five times a second, and the node's link state.

    `{"g": 412.0, "stable": false}` is a reading; `{"state": "scanning"}` is
    the node saying where it is with the scale. Neither is stored: see
    `app/services/scale_live.py`. The answer carries any command waiting for
    the scale (`{"commands": ["tare"]}`), which the bridge passes on.
    """
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="The body must be one JSON object.")
    hub = scale_live.hub
    if "g" in payload:
        grams = payload["g"]
        if (
            isinstance(grams, bool)
            or not isinstance(grams, (int, float))
            or not -scale_service.MAX_GRAMS <= grams <= scale_service.MAX_GRAMS
        ):
            raise HTTPException(status_code=422, detail='"g" must be a weight in grams.')
        hub.publish(float(grams), payload.get("stable") is True)
    elif isinstance(payload.get("state"), str):
        if payload["state"] in NODE_STATES - {"not_grams", "grams"}:
            hub.node_state(payload["state"])
    else:
        raise HTTPException(status_code=422, detail='Send "g" or "state".')
    return JSONResponse({"ok": True, "commands": hub.take_commands()})
