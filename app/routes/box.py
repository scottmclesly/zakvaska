"""The proofing box: what its node posts, and the pages for setting it up.

Two endpoints take what the box node sends (readings as JSON, a frame as a
raw JPEG). The `/box` page shows the newest frame and is where each jar's
box is drawn on it; `/box/calibrate` is the ice bath for the probes.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse

from app.models import BoxFrame, Probe
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import box, box_live
from app.services import jars as jar_service
from app.templates_env import render

router = APIRouter()
Ctx = Annotated[ViewContext, Depends(get_view_context)]


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


# --- what the node posts ---------------------------------------------------------


@router.post("/api/sensors/box")
def post_box(payload: Annotated[Any, Body()], ctx: Ctx) -> JSONResponse:
    """One report from the box node: `{"air_c": 24.3, "rh": 61.2,
    "probes": {"28ff641e0f3c4a11": 24.06}, "device": "box-node", "ts": 123}`.
    Celsius throughout, each probe by its own address, uncorrected. Held live
    every time and written down once in five minutes (`"kept"` says which)."""
    try:
        kept = box.record_reading(ctx.session, payload, ctx.now)
    except box.BoxError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse({"ok": True, "kept": kept is not None})


@router.post("/api/sensors/box/image", status_code=201)
async def post_box_image(request: Request, ctx: Ctx) -> JSONResponse:
    """One frame from the box's camera: the raw JPEG as the body. Kept, and
    every jar that has a box drawn for it is read. Answers what was read."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > box.MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="That image is too large.")
    data = await request.body()
    try:
        frame, readings = box.store_frame(
            ctx.session, data, ctx.now, request.headers.get("x-device", "")[:64] or None
        )
    except box.BoxError as exc:
        status = 413 if "too large" in str(exc) else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return JSONResponse(
        {
            "ok": True,
            "frame": frame.id,
            "jars": [
                {"jar_id": r.jar_id, "level": r.level, "confidence": r.confidence} for r in readings
            ],
        },
        status_code=201,
    )


# --- the box's page --------------------------------------------------------------


def _load_jar(ctx: ViewContext, jar_id: int):
    jar = jar_service.get_jar(ctx.session, jar_id)
    if jar is None:
        raise HTTPException(status_code=404, detail="No such jar")
    return jar


def _probe(ctx: ViewContext, probe_id: int) -> Probe:
    probe = ctx.session.get(Probe, probe_id)
    if probe is None:
        raise HTTPException(status_code=404, detail="No such probe")
    return probe


def _heater_panel(ctx: ViewContext) -> dict | None:
    """The heater's part of the page, if that part of the app is there."""
    try:
        from app.services import heater
    except ImportError:
        return None
    return heater.panel(ctx.session, ctx.now)


def _probe_rows(ctx: ViewContext) -> list[dict[str, Any]]:
    rows = []
    for probe in box.probes(ctx.session):
        now = box_live.live.probe(probe.rom, ctx.now)
        rows.append(
            {
                "probe": probe,
                "raw_c": now.value if now else None,
                "celsius": probe.corrected(now.value) if now else None,
                "bath": box.ice_bath(probe, ctx.now),
            }
        )
    return rows


@router.get("/box", response_class=HTMLResponse)
def box_page(request: Request, ctx: Ctx, error: str = ""):
    frame = box.latest_frame(ctx.session)
    jars = jar_service.list_jars(ctx.session)
    rois = box.rois(ctx.session)
    levels = {}
    if frame is not None:
        from sqlalchemy import select

        from app.models import RiseReading

        for reading in ctx.session.scalars(select(RiseReading).where(RiseReading.frame_id == frame.id)):
            levels[reading.jar_id] = reading
    air = box_live.live.air(ctx.now)
    humidity = box_live.live.humidity(ctx.now)
    return render(
        request=request,
        ctx=ctx,
        name="box/index.html",
        context={
            "title": "The box",
            "frame": frame,
            "jars": jars,
            "rois": rois,
            "levels": levels,
            "air_c": air.value if air else None,
            "rh_pct": humidity.value if humidity else None,
            "probes": _probe_rows(ctx),
            "heater": _heater_panel(ctx),
            "error": error,
        },
    )


@router.get("/box/frame/{frame_id}.jpg")
def box_frame(ctx: Ctx, frame_id: int) -> FileResponse:
    frame = ctx.session.get(BoxFrame, frame_id)
    if frame is None:
        raise HTTPException(status_code=404, detail="No such frame")
    try:
        path = box.frame_file(frame)
    except box.BoxError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="That frame is no longer kept")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.post("/box/roi")
def set_roi(
    ctx: Ctx,
    jar_id: Annotated[int, Form()],
    x: Annotated[float, Form()],
    y: Annotated[float, Form()],
    w: Annotated[float, Form()],
    h: Annotated[float, Form()],
):
    """Where a jar is in the frame: the box drawn round the inside of it."""
    jar = _load_jar(ctx, jar_id)
    try:
        box.set_roi(ctx.session, jar, x, y, w, h, ctx.now)
    except box.BoxError as exc:
        return _see_other(f"/box?error={str(exc)[:160]}")
    return _see_other("/box")


@router.post("/box/roi/clear")
def clear_roi(ctx: Ctx, jar_id: Annotated[int, Form()]):
    box.clear_roi(ctx.session, _load_jar(ctx, jar_id))
    return _see_other("/box")


@router.post("/box/probes/{probe_id}")
def save_probe(
    ctx: Ctx,
    probe_id: int,
    label: Annotated[str, Form()] = "",
    jar_id: Annotated[str, Form()] = "",
):
    """Name a probe, and say which jar it is taped to (or none: the air)."""
    probe = _probe(ctx, probe_id)
    probe.label = (f.opt_str(label) or probe.label or "")[:40] or None
    chosen = f.opt_int(jar_id, field="Jar")
    probe.jar_id = _load_jar(ctx, chosen).id if chosen is not None else None
    ctx.session.commit()
    return _see_other("/box")


# --- the ice bath ----------------------------------------------------------------


@router.get("/box/calibrate", response_class=HTMLResponse)
def calibrate_page(request: Request, ctx: Ctx, error: str = ""):
    return render(
        request=request,
        ctx=ctx,
        name="box/calibrate.html",
        context={"title": "Calibrate the probes", "probes": _probe_rows(ctx), "error": error},
    )


@router.get("/box/calibrate/readings", response_class=HTMLResponse)
def calibrate_readings(request: Request, ctx: Ctx):
    """The table alone, for the page to refresh itself with every few seconds."""
    return render(
        request=request,
        ctx=ctx,
        name="box/calibrate_rows.html",
        context={"probes": _probe_rows(ctx), "error": ""},
    )


@router.post("/box/calibrate/{probe_id}")
def calibrate(ctx: Ctx, probe_id: int, clear: Annotated[str | None, Form()] = None):
    """Take the offset from the ice bath the probe is in now, read here from
    what it has been reporting, not sent by the page. Or, with `clear`, forget it."""
    probe = _probe(ctx, probe_id)
    if f.checkbox(clear):
        box.clear_calibration(ctx.session, probe)
        return _see_other("/box/calibrate")
    try:
        box.calibrate(ctx.session, probe, ctx.now)
    except box.BoxError as exc:
        return _see_other(f"/box/calibrate?error={str(exc)[:160]}")
    return _see_other("/box/calibrate")
