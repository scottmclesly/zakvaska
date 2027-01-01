"""The proofing box: what its node posts, and the pages for setting it up.

Two endpoints take what the box node sends (readings as JSON, a frame as a
raw JPEG). The `/box` page says how the box and its jars are
(`services/box_view.py`) and changes nothing. Everything that sets it up is
Settings' Proofing box tab: `/box/setup` is where each jar's box is drawn on
the newest frame, `/box/heater` (`routes/heater.py`) its heater,
`/box/calibrate` the probes and their ice bath, `/box/label` where the
training set is kept and its labels made (`services/rise_dataset.py`).
"""

from __future__ import annotations

import json

from typing import Annotated, Any
from urllib.parse import urlencode

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.background import BackgroundTask

from app.models import BoxFrame, BoxTube, Probe
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import box, box_aim, box_chart, box_live, box_track, box_view, heater, rise_dataset, tubes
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
        kept = box.take_photo(
            ctx.session, data, ctx.now, request.headers.get("x-device", "")[:64] or None
        )
    except box.BoxError as exc:
        status = 413 if "too large" in str(exc) else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    if kept is None:  # the camera is being aimed: shown, not kept
        return JSONResponse({"ok": True, "frame": None, "jars": []})
    frame, readings = kept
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
def box_page(request: Request, ctx: Ctx):
    cards = jar_service.dashboard(ctx.session, ctx.now)
    panel = heater.panel(ctx.session, ctx.now)
    tiles = box_view.tiles(ctx.session, cards, ctx.now)
    glance = box.glance(ctx.session, ctx.now)
    frame = glance.frame if glance else None
    # Jars and tubes in one row, left to right as they stand in the box.
    places = box.rois(ctx.session)
    tube_marks = tubes.on_photo(ctx.session, frame, ctx.now) if frame else []
    row = sorted(
        [(places[t.card.jar.id].x * (frame.width if frame else 1) if t.card.jar.id in places else 1e9, "jar", t)
         for t in tiles]
        + [(m.mid, "tube", m) for m in tube_marks],
        key=lambda one: one[0],
    )
    return render(
        request=request,
        ctx=ctx,
        name="box/index.html",
        context={
            "title": "The box",
            "tube_marks": tube_marks,
            "row": [(kind, one) for _, kind, one in row],
            "box": glance,
            "view": box.wide_view(ctx.session, frame) if frame else None,
            "marks": box.level_marks(ctx.session, frame, [tile.card.jar for tile in tiles], ctx.now) if frame else [],
            "temperature": box_view.temperature(ctx.now, panel["target_c"]),
            "humidity": box_view.humidity(ctx.now),
            "heater": panel,
            "tiles": tiles,
            "concerns": box_view.concerns(ctx.session, frame, cards, ctx.now, panel),
            "charts": {
                name: box_chart.for_box(
                    ctx.session, [tile.card.jar for tile in tiles], ctx.now, ctx.tz, panel["target_c"], shape
                )
                for name, shape in (("strip", box_chart.STRIP), ("card", box_chart.CARD))
            },
        },
    )


@router.post("/box/level")
def level_save(
    ctx: Ctx, frame_id: Annotated[int, Form()], jar_id: Annotated[int, Form()], level: Annotated[str, Form()],
):
    """A jar's line on the photograph was dragged to where the starter's top
    really is: a mark like any on `/box/label`, and the rise follows it."""
    frame = ctx.session.get(BoxFrame, frame_id)
    if frame is None:
        raise HTTPException(status_code=404, detail="No such frame")
    try:
        rise_dataset.label(ctx.session, frame, jar_id, f.req_float(level, field="Level"), ctx.now)
    except rise_dataset.DatasetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _see_other("/box")


@router.post("/box/tube/level")
def tube_level_save(
    ctx: Ctx, frame_id: Annotated[int, Form()], tube_id: Annotated[str, Form()], level: Annotated[str, Form()],
):
    """A tube's line on the photograph was dragged to the dough's top, as a
    jar's is: the sample's rise, and the alert made from it, follow."""
    frame = ctx.session.get(BoxFrame, frame_id)
    if frame is None:
        raise HTTPException(status_code=404, detail="No such frame")
    try:
        tubes.mark_level(ctx.session, frame, _load_tube(ctx, tube_id), f.req_float(level, field="Level"), ctx.now)
    except tubes.TubeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _see_other("/box")


@router.get("/box/setup", response_class=HTMLResponse)
def setup_page(request: Request, ctx: Ctx, error: str = ""):
    frame = box.latest_frame(ctx.session)
    jars = jar_service.list_jars(ctx.session)
    rois = box.rois(ctx.session)
    levels = {}
    if frame is not None:
        from sqlalchemy import select

        from app.models import RiseReading

        for reading in ctx.session.scalars(select(RiseReading).where(RiseReading.frame_id == frame.id)):
            levels[reading.jar_id] = reading
    return render(
        request=request,
        ctx=ctx,
        name="box/setup.html",
        context={
            "title": "Jars in the box's view",
            "frame": frame,
            "jars": jars,
            "rois": rois,
            "levels": levels,
            "boxes": (rise_dataset.frame_rois(frame) if frame is not None else {}) or {
                r.jar_id: (r.x, r.y, r.w, r.h) for r in rois.values()
            },
            "reasons": box_track.REASONS,
            # Left out because the jars were just fed: said, and nothing asked.
            "expected": box.expected(ctx.session, frame, ctx.now),
            "misplaced": _misplaced(frame, jars),
            "followed": _followed(ctx, jars),
            "tubes": tubes.standing(ctx.session),
            "error": error,
        },
    )


def _misplaced(frame: BoxFrame | None, jars) -> list[tuple[str, str]]:
    """(the jar seen, whose place it is in) for a frame found "misplaced"."""
    if frame is None or frame.unusual != box_track.MISPLACED or not frame.track_json:
        return []
    names = {jar.id: jar.name for jar in jars}
    try:
        found = json.loads(frame.track_json).get("misplaced") or {}
    except ValueError:
        return []
    return [(names.get(int(seen), "a jar"), names.get(int(place), "a jar")) for place, seen in found.items()]


def _followed(ctx, jars) -> dict | None:
    """The jars that changed places and were followed, for a quiet line."""
    found = box.followed_swap(ctx.session)
    if found is None:
        return None
    frame, swap = found
    names = {jar.id: jar.name for jar in jars}
    return {"at": frame.taken_at, "pairs": [(names.get(seen, "a jar"), names.get(place, "a jar")) for place, seen in swap.items()]}


# --- aiming the camera ------------------------------------------------------------


@router.get("/box/aim", response_class=HTMLResponse)
def aim_page(request: Request, ctx: Ctx):
    return render(
        request=request,
        ctx=ctx,
        name="box/aim.html",
        context={
            "title": "Aim the box's camera",
            "aim": box_aim.state(ctx.session, ctx.now),
            "jars": {jar.id: jar.name for jar in jar_service.list_jars(ctx.session)},
            "rois": box.rois(ctx.session),
            "tubes": tubes.tubes(ctx.session),
        },
    )


@router.post("/box/aim")
def aim_start(ctx: Ctx):
    box_live.aim.start(ctx.now)
    box_aim.forget_best()
    return RedirectResponse("/box/aim", status_code=303)


@router.post("/box/aim/stop")
def aim_stop(ctx: Ctx):
    box_live.aim.stop()
    return RedirectResponse("/box/aim", status_code=303)


@router.get("/box/aim/state")
def aim_state(ctx: Ctx) -> JSONResponse:
    return JSONResponse(box_aim.state(ctx.session, ctx.now), headers={"Cache-Control": "no-store"})


@router.get("/box/aim/photo.jpg")
def aim_photo() -> Response:
    data, _, _ = box_live.view.get()
    if data is None:
        raise HTTPException(status_code=404, detail="No photograph yet")
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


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
        return _see_other(f"/box/setup?error={str(exc)[:160]}")
    return _see_other("/box/setup")


@router.post("/box/tube")
def set_tube(
    ctx: Ctx,
    tube_id: Annotated[str, Form()],
    x: Annotated[float, Form()],
    y: Annotated[float, Form()],
    w: Annotated[float, Form()],
    h: Annotated[float, Form()],
):
    """Where a sample tube stands in the frame; "new" for one more."""
    tube = None if tube_id == "new" else _load_tube(ctx, tube_id)
    try:
        tubes.set_place(ctx.session, tube, x, y, w, h, ctx.now, box.latest_frame(ctx.session))
    except tubes.TubeError as exc:
        return _see_other(f"/box/setup?error={str(exc)[:160]}")
    return _see_other("/box/setup")


@router.post("/box/tube/sample")
def name_tube_sample(ctx: Ctx, tube_id: Annotated[str, Form()], label: Annotated[str, Form()] = ""):
    """What is in a tube, until it is taken out."""
    try:
        tubes.name_sample(ctx.session, _load_tube(ctx, tube_id), label)
        ctx.session.commit()
    except tubes.TubeError as exc:
        return _see_other(f"/box/setup?error={str(exc)[:160]}")
    return _see_other("/box/setup")


@router.post("/box/tube/clear")
def clear_tube(ctx: Ctx, tube_id: Annotated[str, Form()]):
    if tube_id != "new":
        tubes.remove(ctx.session, _load_tube(ctx, tube_id), ctx.now)
    return _see_other("/box/setup")


def _load_tube(ctx, tube_id: str) -> BoxTube:
    tube = ctx.session.get(BoxTube, int(tube_id)) if tube_id.isdigit() else None
    if tube is None or tube.archived:
        raise HTTPException(status_code=404, detail="No such tube")
    return tube


@router.post("/box/roi/clear")
def clear_roi(ctx: Ctx, jar_id: Annotated[int, Form()]):
    box.clear_roi(ctx.session, _load_jar(ctx, jar_id))
    return _see_other("/box/setup")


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
    return _see_other("/box/calibrate")


# --- the ice bath ----------------------------------------------------------------


@router.get("/box/calibrate", response_class=HTMLResponse)
def calibrate_page(request: Request, ctx: Ctx, error: str = ""):
    return render(
        request=request,
        ctx=ctx,
        name="box/calibrate.html",
        context={
            "title": "The box's probes", "probes": _probe_rows(ctx), "error": error,
            "jars": jar_service.list_jars(ctx.session),
        },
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


# --- the rise training set ----------------------------------------------------------


def _skips(raw: str) -> set[tuple[int, int]]:
    """"12-3,14-1": frame and jar pairs passed over in this sitting."""
    out = set()
    for part in raw.split(",")[:60]:
        frame, _, jar = part.partition("-")
        if frame.isdigit() and jar.isdigit():
            out.add((int(frame), int(jar)))
    return out


@router.post("/box/frame/{frame_id}/unusual")
def frame_unusual(
    ctx: Ctx, frame_id: int, on: Annotated[str | None, Form()] = None, back: Annotated[str, Form()] = "/box/setup",
):
    """The baker says this photograph was, or was not, the box as normal."""
    frame = ctx.session.get(BoxFrame, frame_id)
    if frame is None:
        raise HTTPException(status_code=404, detail="No such frame")
    box.set_unusual(ctx.session, frame, f.checkbox(on))
    return _see_other(back if back.startswith("/box/") else "/box/setup")


@router.post("/box/as-drawn")
def frame_as_drawn(ctx: Ctx):
    """"The box is like this now": the newest photograph's boxes become the
    drawn ones, and it what later photographs are matched to."""
    frame = box.latest_frame(ctx.session)
    if frame is not None:
        box.take_as_drawn(ctx.session, frame, ctx.now)
    return _see_other("/box/setup")


@router.post("/box/recheck")
def frame_recheck():
    """Check the kept photographs again against the boxes as drawn now."""
    box.start_recheck()
    return _see_other("/box/label#training")


@router.post("/box/dataset/collect")
def dataset_collect(ctx: Ctx, on: Annotated[str | None, Form()] = None):
    """Start or stop keeping every frame whole for the training set."""
    rise_dataset.set_collecting(ctx.session, f.checkbox(on), ctx.now)
    return _see_other("/box/label#training")


@router.get("/box/label", response_class=HTMLResponse)
def label_page(
    request: Request, ctx: Ctx, frame: int | None = None, jar: int | None = None,
    only: int | None = None, skip: str = "", saved: str = "",
):
    """One jar in one frame: click where the starter's top really is. With
    no frame given, the one most worth labelling next."""
    skips = _skips(skip)
    item = None
    if frame is not None and jar is not None:
        row = ctx.session.get(BoxFrame, frame)
        item = rise_dataset.item_for(ctx.session, row, jar) if row is not None else None
        if item is None:
            raise HTTPException(status_code=404, detail="That jar has no box on that frame")
    else:
        item = rise_dataset.next_item(ctx.session, jar_id=only, skip=skips)
    context: dict[str, Any] = {
        "title": "Mark the rise", "item": item, "only": only, "skip": skip, "saved": saved,
        "progress": rise_dataset.progress(ctx.session), "recheck": box.recheck_state,
    }
    if item is not None:
        jar_row = jar_service.get_jar(ctx.session, item.jar_id)
        existing = rise_dataset.label_for(ctx.session, item.frame.id, item.jar_id)
        context.update({
            "jar": jar_row,
            "reading": rise_dataset.reading_for(ctx.session, item.frame.id, item.jar_id),
            "existing": existing,
            "skip_next": ",".join(filter(None, [skip, f"{item.frame.id}-{item.jar_id}"])),
        })
    return render(request=request, ctx=ctx, name="box/label.html", context=context)


@router.post("/box/label")
def label_save(
    ctx: Ctx,
    frame_id: Annotated[int, Form()],
    jar_id: Annotated[int, Form()],
    level: Annotated[str, Form()] = "",
    unreadable: Annotated[str | None, Form()] = None,
    only: Annotated[str, Form()] = "",
    skip: Annotated[str, Form()] = "",
):
    frame = ctx.session.get(BoxFrame, frame_id)
    if frame is None:
        raise HTTPException(status_code=404, detail="No such frame")
    value = None if f.checkbox(unreadable) else f.req_float(level, field="Level")
    try:
        rise_dataset.label(ctx.session, frame, jar_id, value, ctx.now)
    except rise_dataset.DatasetError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    query = urlencode({k: v for k, v in {"only": only, "skip": skip, "saved": f"{frame_id}-{jar_id}"}.items() if v})
    return _see_other(f"/box/label?{query}")


@router.get("/box/frame/{frame_id}/jar/{jar_id}.jpg")
def box_frame_jar(ctx: Ctx, frame_id: int, jar_id: int) -> Response:
    """The inside of one jar's box on one frame, as it was drawn then."""
    frame = ctx.session.get(BoxFrame, frame_id)
    roi = rise_dataset.frame_rois(frame).get(jar_id) if frame is not None else None
    if roi is None:
        raise HTTPException(status_code=404, detail="That jar has no box on that frame")
    try:
        data = rise_dataset.crop_jpeg(frame, roi)
    except (OSError, box.BoxError) as exc:
        raise HTTPException(status_code=404, detail="That frame is no longer kept") from exc
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/box/dataset.zip")
def dataset_zip(ctx: Ctx, unlabelled: str | None = None) -> FileResponse:
    """The training set as one zip: frames, jar crops, labels and feeds."""
    path = rise_dataset.export_zip(ctx.session, ctx.now, unlabelled=f.checkbox(unlabelled))
    return FileResponse(
        path, media_type="application/zip",
        filename=f"zakvaska-rise-set-{ctx.now:%Y%m%d-%H%M}.zip",
        background=BackgroundTask(path.unlink, missing_ok=True),
    )
