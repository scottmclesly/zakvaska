"""Sensor ingest. So far one sensor: the kitchen scale on the counter."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.db import get_session
from app.models.base import utcnow
from app.services import scale as scale_service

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
