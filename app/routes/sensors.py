"""Sensor ingest. So far one sensor: the kitchen scale on the counter."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.db import get_session
from app.models.base import utcnow
from app.services import ingredients as ingredient_service
from app.services import jar_ident, station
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
        # The scale is listening: if its food menu is out of date, now is
        # when it can be told. Costs nothing when there is nothing to send.
        ingredient_service.sync_if_needed(session, hub)
    elif isinstance(payload.get("ack"), str):
        ok = payload.get("ok") is True
        hub.ack(payload["ack"].lower(), ok)
        if payload["ack"].lower() == "4440" and not ok:
            ingredient_service.menu_refused(session)
    elif isinstance(payload.get("food"), str):
        # Chosen with the scale's own keys: as good as a tap of its tag.
        chosen = ingredient_service.by_name(session, payload["food"])
        feed = station.current()
        if chosen is not None and feed is not None:
            feed.on_ingredient(chosen.id, chosen.name, "scale")
    elif isinstance(payload.get("state"), str):
        if payload["state"] in NODE_STATES - {"not_grams", "grams"}:
            hub.node_state(payload["state"])
    else:
        raise HTTPException(status_code=422, detail='Send "g", "state", "ack" or "food".')
    return JSONResponse({"ok": True, "commands": hub.take_commands()})


@router.post("/tag")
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
    present = payload.get("present", True)
    if not isinstance(present, bool):
        raise HTTPException(status_code=422, detail='"present" must be true or false.')
    uid = jar_ident.clean_uid(payload.get("uid")) if "uid" in payload else None
    if "uid" in payload and uid is None:
        raise HTTPException(status_code=422, detail='"uid" must be 4 to 10 bytes of hex.')
    if not present:
        jar_ident.reader.left(uid)
        return JSONResponse({"ok": True, "jar": None, "ingredient": None})
    if uid is None:
        raise HTTPException(status_code=422, detail='Send the tag\'s "uid".')
    tag, tapped = jar_ident.reader.arrived(session, uid)
    feed = station.current()
    if tapped and tag.kind == jar_ident.INGREDIENT and feed is not None:
        feed.on_ingredient(tag.ingredient_id, tag.ingredient_name, "tag")
    return JSONResponse({"ok": True, "jar": tag.jar_name, "ingredient": tag.ingredient_name})
