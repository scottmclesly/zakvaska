"""The feeding station: its pages, its live stream, and a jar's settings for it.

The pages draw what `app/services/station.py` says and send button presses
back. The weight reaches the page over one long-lived request
(`GET /station/stream`, server-sent events), because a page that asks every
30 seconds, as the rest of the app does, is no use to someone pouring water.
"""

from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from app.data import station as words
from app.db import get_sessionmaker
from app.models import Ingredient, JarFeedFlour, JarType
from app.models.enums import IngredientRole
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.services import ingredients as ingredient_service
from app.services import jar_ident, scale_live, settings_store, station
from app.services import jars as jar_service
from app.templates_env import render, weigh_total

router = APIRouter()
Ctx = Annotated[ViewContext, Depends(get_view_context)]

#: The setting that silences the chime. Absent means it sounds.
CHIME_KEY = "station_chime"
#: The setting that turns on the tone while something is going in. Absent
#: means it is off: a page that beeps is something to ask for.
TONE_KEY = "station_tone"
#: Flours a jar's usual feed can list. Three is already an unusual jar.
FLOUR_ROWS = 3
#: The page is sent a fresh picture at most this often, and no less than
#: once every `KEEPALIVE_S` so it can tell a quiet scale from a dead link.
TICK_S = 0.1
KEEPALIVE_S = 2.0
#: A stream is ended after this long and the page reconnects by itself, so a
#: server shutting down never waits on a tab that was left open.
STREAM_S = 60.0
#: Lighter than this is not a jar: nothing is saved as an empty weight.
MIN_JAR_G = 20.0


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _weigher(unit: str):
    """Grams as the reader wants them, to the gram: the scale shows no finer."""
    return lambda grams: weigh_total(round(grams) + 0.0, unit)


def _load(ctx: ViewContext, jar_id: int):
    jar = jar_service.get_jar(ctx.session, jar_id)
    if jar is None:
        raise HTTPException(status_code=404, detail="No such jar")
    return jar


def snapshot(unit: str) -> dict[str, Any]:
    """The scale and the feed in progress, as the page draws them."""
    weigh = _weigher(unit)
    live = scale_live.hub.live()
    scale: dict[str, Any] = {"link": live.link}
    if live.reading is not None:
        scale["g"] = live.reading.g
        scale["text"] = weigh(live.reading.g)
        scale["settled"] = live.reading.settled(scale_live.hub.now())
    else:
        scale["title"], scale["help"] = words.LINK[live.link]
    session = station.current()
    view = None
    if session is not None:
        session.touch()
        view = session.view(weigh)
    def told(tag: jar_ident.OnReader) -> dict[str, Any]:
        return {
            "uid": tag.uid, "kind": tag.kind, "jar_id": tag.jar_id, "jar": tag.jar_name,
            "ingredient_id": tag.ingredient_id, "ingredient": tag.ingredient_name,
        }

    # `tag` is the one a page should talk about (see TagReader.current);
    # `tags` is everything on the reader, which can be a jar and an ingredient.
    on_reader = jar_ident.reader.current()
    return {
        "scale": scale,
        "session": view,
        "tag": told(on_reader) if on_reader is not None else None,
        "tags": [told(tag) for tag in jar_ident.reader.all()],
    }


def _chime_on(ctx: ViewContext) -> bool:
    return settings_store.get_setting(ctx.session, CHIME_KEY) != "0"


def _tone_on(ctx: ViewContext) -> bool:
    return settings_store.get_setting(ctx.session, TONE_KEY) == "1"


def _plan_text(plan: station.Plan) -> str:
    flours = " + ".join(flour.name for flour in plan.flours)
    return f"{station.ratio_text(plan.keep_g, plan.flour_g, plan.water_g)} · {flours}"


# --- pages --------------------------------------------------------------------


@router.get("/station", response_class=HTMLResponse)
def pick(request: Request, ctx: Ctx):
    """Step 0: which jar. A feed already under way is gone back to."""
    if station.current() is not None:
        return _see_other("/station/feed")
    who = jar_ident.identifier()
    # A jar whose tag is on the reader is put first and marked; which way to
    # feed it is still a person's choice, so nothing starts by itself.
    known = who.identified(ctx.session)
    jars = [
        {"jar": jar, "plan": _plan_text(station.plan_for(ctx.session, jar))}
        for jar in who.candidates(ctx.session)
    ]
    return render(
        request=request,
        ctx=ctx,
        name="station/pick.html",
        context={
            "title": "Feeding station",
            "jars": jars,
            "known_id": known.id if known is not None else None,
            "initial": snapshot(ctx.weight_unit),
        },
    )


@router.post("/station/start")
def start(
    ctx: Ctx,
    jar_id: Annotated[int, Form()],
    mode: Annotated[str, Form()] = station.SAME,
):
    """Begin a feed: in the jar the starter is in (`same`), or into a clean
    one (`clean`), which is weighed as it goes on and needs nothing first."""
    jar = _load(ctx, jar_id)
    if mode not in (station.SAME, station.CLEAN):
        raise HTTPException(status_code=422, detail="No such way to feed.")
    if mode == station.SAME and jar.empty_weight_g is None:
        # It cannot say what is in a jar it has never weighed empty.
        return _see_other(f"/jars/{jar.id}/station?weigh=1")
    on_reader = jar_ident.reader.jar()
    by_tag = on_reader is not None and on_reader.jar_id == jar.id
    feed = station.start(ctx.session, jar, mode=mode, identified_by="tag" if by_tag else "hand")
    # Picked one jar with another on the reader, or just off it.
    feed.see_jar(on_reader or jar_ident.reader.recent_tap(station.JAR_TAP_S))
    return _see_other("/station/feed")


@router.get("/station/feed", response_class=HTMLResponse)
def feed(request: Request, ctx: Ctx):
    session = station.current()
    if session is None:
        return _see_other("/station")
    return render(
        request=request,
        ctx=ctx,
        name="station/feed.html",
        context={
            "title": f"Feeding {session.jar_name}",
            "initial": snapshot(ctx.weight_unit),
            "chime": _chime_on(ctx),
            "tone": _tone_on(ctx),
            "steps": [step.value for step in session.order],
            # Every card either way of feeding can show.
            "arts": ["clear", "jar_on", "discard", "starter", "water", "mix", "flour", "stir", "summary"],
            "mix_hints": ctx_hints(ctx, "station.mix"),
            "flour_hints": ctx_hints(ctx, "station.flour"),
        },
    )


def ctx_hints(ctx: ViewContext, place: str) -> list[str]:
    from app.services.hints import HintBook

    return [hint.text for hint in HintBook(ctx.session).at((place,))]


@router.post("/station/press")
def press(ctx: Ctx, action: Annotated[str, Form()]):
    session = station.current()
    if session is None:
        raise HTTPException(status_code=409, detail="No feed is under way.")
    try:
        if action == "save":
            station.save(ctx.session, session, now=ctx.now)
        else:
            session.press(action)
    except station.StationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return JSONResponse(snapshot(ctx.weight_unit))


@router.post("/station/cancel")
def cancel():
    """Stop, and save nothing. Also how a saved feed is left: the page goes
    here by itself as soon as it sees the feed is saved."""
    session = station.current()
    back = "/station"
    if session is not None and session.feeding_id is not None:
        back = f"/jars/{session.jar_id}"
    station.cancel()
    return _see_other(back)


@router.post("/station/chime")
def chime(ctx: Ctx, on: Annotated[str, Form()] = "1"):
    settings_store.set_setting(ctx.session, CHIME_KEY, "1" if on == "1" else "0")
    ctx.session.commit()
    return JSONResponse({"chime": on == "1"})


@router.post("/station/tone")
def tone(ctx: Ctx, on: Annotated[str, Form()] = "1"):
    settings_store.set_setting(ctx.session, TONE_KEY, "1" if on == "1" else "0")
    ctx.session.commit()
    return JSONResponse({"tone": on == "1"})


# --- the live channel ---------------------------------------------------------


@router.get("/api/station/state")
def state(ctx: Ctx):
    """The same picture the stream sends, once. For tools and tests."""
    return JSONResponse(snapshot(ctx.weight_unit))


@router.get("/api/station/trace")
def trace(seconds: float = 120.0):
    """The last live readings, from memory: `[seconds ago, grams, stable]`,
    oldest first. For working out what the scale really says when it is
    pressed; nothing reads it but a person."""
    return JSONResponse({"readings": scale_live.hub.trace(seconds)})


@router.get("/api/station/tap")
def tap():
    """The last jar whose tag was tapped with no feed under way. Every page
    but the station's own asks this while it is on screen and goes to that
    jar when `seq` moves. `quiet` is no counter node at all: ask rarely."""
    seq, jar_id = jar_ident.reader.tapped()
    quiet = scale_live.hub.live().link == scale_live.OFFLINE and not jar_ident.reader.all()
    return JSONResponse({"seq": seq, "jar_id": jar_id, "quiet": quiet})


@router.get("/station/stream")
async def stream(request: Request, limit: int = 0):
    """Server-sent events: one `data:` line of JSON whenever the picture
    changes, at most ten a second. `limit` ends it after that many events,
    which is for tests; a browser leaves it off."""
    with get_sessionmaker()() as db:
        unit = settings_store.weight_unit(db)

    async def events():
        loop = asyncio.get_running_loop()
        started = loop.time()
        last, last_at, sent = None, 0.0, 0
        yield "retry: 500\n\n"
        while loop.time() - started < STREAM_S:
            if await request.is_disconnected():
                return
            payload = json.dumps(snapshot(unit), separators=(",", ":"))
            now = loop.time()
            if payload != last or now - last_at >= KEEPALIVE_S:
                yield f"data: {payload}\n\n"
                last, last_at, sent = payload, now, sent + 1
                if limit and sent >= limit:
                    return
            await asyncio.sleep(TICK_S)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --- a jar's settings for the station -------------------------------------------


def _settings_context(ctx: ViewContext, jar, errors=None, values=None) -> dict[str, Any]:
    plan = station.plan_for(ctx.session, jar)
    flours = [(row.flour_type, row.grams) for row in jar.feed_flours]
    flours += [("", None)] * (FLOUR_ROWS - len(flours))
    return {
        "title": f"{jar.name} at the feeding station",
        "jar": jar,
        "types": ctx.session.query(JarType).order_by(JarType.name).all(),
        "plan": plan,
        "plan_text": _plan_text(plan),
        "flours": flours[:FLOUR_ROWS],
        "errors": errors or [],
        "values": values or {},
        "initial": snapshot(ctx.weight_unit),
        "min_jar_g": MIN_JAR_G,
        "flour_ingredients": [
            i for i in ingredient_service.all_ingredients(ctx.session) if i.role == "flour"
        ],
        "flour_picks": [row.ingredient_id for row in jar.feed_flours] + [None] * FLOUR_ROWS,
    }


@router.get("/jars/{jar_id}/station", response_class=HTMLResponse)
def jar_settings(request: Request, ctx: Ctx, jar_id: int):
    jar = _load(ctx, jar_id)
    return render(
        request=request, ctx=ctx, name="station/jar.html", context=_settings_context(ctx, jar)
    )


@router.post("/jars/{jar_id}/station")
async def save_jar_settings(request: Request, ctx: Ctx, jar_id: int):
    jar = _load(ctx, jar_id)
    form = await request.form()
    values = {key: str(form.get(key, "")) for key in form}
    errors: list[str] = []

    def weight(key: str, label: str, name: str, role) -> float | None:
        try:
            value = f.opt_weight(
                values.get(key, ""), ctx.weight_unit, field=label, name=name, role=role
            )
        except ValueError as exc:
            errors.append(str(exc))
            return None
        if value is not None and value < 0:
            errors.append(f"{label} cannot be negative.")
            return None
        return value

    empty = weight("empty_g", "Empty weight", "jar", IngredientRole.OTHER)
    keep = weight("feed_keep_g", "Starter kept", "starter", IngredientRole.LEVAIN)
    water = weight("feed_water_g", "Water", "water", IngredientRole.WATER)
    flours: list[tuple[str, float, int | None]] = []
    for row in range(FLOUR_ROWS):
        name = f.opt_str(values.get(f"flour_type_{row}"))
        grams = weight(f"flour_g_{row}", "Flour", name or "flour", IngredientRole.FLOUR)
        which = ingredient_service.get(
            ctx.session, f.opt_int(values.get(f"flour_ingredient_{row}"), field="Ingredient")
        )
        if which is not None and not name:
            name = which.name  # picking the ingredient names the flour
        if name and grams:
            flours.append((name[:80], grams, which.id if which else None))
        elif grams and not name:
            errors.append("A flour amount needs the flour's name beside it.")

    type_id = f.opt_int(values.get("jar_type_id"), field="Jar type") if not errors else None
    new_type = f.opt_str(values.get("new_type"))
    if errors:
        return render(
            request=request,
            ctx=ctx,
            name="station/jar.html",
            context=_settings_context(ctx, jar, errors=errors, values=values),
            status_code=400,
        )

    if new_type:
        kind = ctx.session.query(JarType).filter(JarType.name == new_type[:80]).first()
        if kind is None:
            kind = JarType(name=new_type[:80])
            ctx.session.add(kind)
            ctx.session.flush()
        type_id = kind.id
    jar.jar_type_id = type_id
    jar.empty_g = empty
    jar.feed_keep_g = keep
    jar.feed_water_g = water
    jar.feed_flours = [
        JarFeedFlour(position=i, flour_type=name, grams=grams, ingredient_id=which)
        for i, (name, grams, which) in enumerate(flours)
    ]
    fed = ingredient_service.get(
        ctx.session, f.opt_int(values.get("flour_ingredient_id"), field="Flour")
    )
    jar.flour_ingredient_id = fed.id if fed is not None else None
    ctx.session.commit()
    return _see_other(f"/jars/{jar.id}/station")


@router.post("/jars/{jar_id}/station/weigh")
def weigh_empty(ctx: Ctx, jar_id: int, for_type: Annotated[str | None, Form()] = None):
    """Take what is on the scale this moment as the jar's empty weight.

    Read here, from the hub, not sent by the page: the number saved is the
    one the scale gave, whatever the page was showing.
    """
    jar = _load(ctx, jar_id)
    live = scale_live.hub.live()
    reading = live.reading
    if reading is None:
        raise HTTPException(status_code=409, detail="The scale is not sending a weight.")
    if not reading.settled(scale_live.hub.now()):
        raise HTTPException(status_code=409, detail="Wait for the weight to settle.")
    if reading.g < MIN_JAR_G:
        raise HTTPException(status_code=409, detail="There is no jar on the scale.")
    jar.empty_g = float(reading.g)
    # The first jar of its kind to be weighed tells the others where to start.
    if jar.jar_type is not None and (f.checkbox(for_type) or jar.jar_type.empty_g is None):
        jar.jar_type.empty_g = float(reading.g)
    ctx.session.commit()
    return _see_other(f"/jars/{jar.id}/station")


@router.post("/jars/{jar_id}/station/tag")
def give_tag(ctx: Ctx, jar_id: int, remove: Annotated[str | None, Form()] = None):
    """Give the tag on the reader to this jar, or take this jar's tag away.

    Like the empty weight, the tag is read here from what the reader last
    said, not sent by the page.
    """
    jar = _load(ctx, jar_id)
    if f.checkbox(remove):
        jar_ident.unassign(ctx.session, jar)
        ctx.session.commit()
        return _see_other(f"/jars/{jar.id}/station")
    on_reader = jar_ident.reader.current()
    if on_reader is None:
        raise HTTPException(status_code=409, detail="There is no tag on the reader.")
    jar_ident.assign(ctx.session, jar, on_reader.uid)
    ctx.session.commit()
    return _see_other(f"/jars/{jar.id}/station")


# --- tags that mark nothing yet, and the ingredient list ---------------------------


@router.get("/station/tag", response_class=HTMLResponse)
def new_tag(request: Request, ctx: Ctx):
    """A tag on the reader: is it a jar's, or an ingredient's?"""
    return render(
        request=request,
        ctx=ctx,
        name="station/tag.html",
        context={
            "title": "A new tag",
            "on_reader": jar_ident.reader.current(),
            "jars": jar_service.list_jars(ctx.session),
            "ingredients": ingredient_service.all_ingredients(ctx.session),
            "initial": snapshot(ctx.weight_unit),
        },
    )


@router.post("/station/tag")
def give_new_tag(
    ctx: Ctx,
    kind: Annotated[str, Form()],
    target: Annotated[int, Form()],
    back: Annotated[str, Form()] = "/station",
):
    """Give the tag on the reader to a jar or to an ingredient. The tag is
    read here, from what the reader last said, not sent by the page."""
    on_reader = jar_ident.reader.current()
    if on_reader is None:
        raise HTTPException(status_code=409, detail="There is no tag on the reader.")
    if kind == jar_ident.JAR:
        jar_ident.assign(ctx.session, _load(ctx, target), on_reader.uid)
    elif kind == jar_ident.INGREDIENT:
        ingredient = ingredient_service.get(ctx.session, target)
        if ingredient is None or ingredient.archived:
            raise HTTPException(status_code=404, detail="No such ingredient")
        jar_ident.assign_ingredient(ctx.session, ingredient, on_reader.uid)
    else:
        raise HTTPException(status_code=422, detail="A tag is a jar's or an ingredient's.")
    ctx.session.commit()
    return _see_other(back if back.startswith("/") else "/station")


def _ingredient(ctx: ViewContext, ingredient_id: int) -> Ingredient:
    ingredient = ingredient_service.get(ctx.session, ingredient_id)
    if ingredient is None:
        raise HTTPException(status_code=404, detail="No such ingredient")
    return ingredient


def _ingredients_page(request: Request, ctx: ViewContext, errors=None, status_code: int = 200):
    everything = ingredient_service.all_ingredients(ctx.session, include_archived=True)
    return render(
        request=request,
        ctx=ctx,
        name="station/ingredients.html",
        context={
            "title": "Ingredients",
            "ingredients": [i for i in everything if not i.archived],
            "put_away": [i for i in everything if i.archived],
            "roles": ingredient_service.ROLES,
            "figures": ingredient_service.FIGURES,
            "send_figures": ingredient_service.send_figures(ctx.session),
            "on_scale": ingredient_service.MAX_ON_SCALE,
            "errors": errors or [],
            "initial": snapshot(ctx.weight_unit),
        },
        status_code=status_code,
    )


@router.get("/ingredients", response_class=HTMLResponse)
def ingredients(request: Request, ctx: Ctx):
    return _ingredients_page(request, ctx)


@router.post("/ingredients")
def add_ingredient(
    request: Request,
    ctx: Ctx,
    name: Annotated[str, Form()] = "",
    role: Annotated[str, Form()] = "other",
):
    try:
        ingredient_service.create(ctx.session, name=name, role=role)
    except ingredient_service.IngredientError as exc:
        ctx.session.rollback()
        return _ingredients_page(request, ctx, errors=[str(exc)], status_code=400)
    ctx.session.commit()
    return _see_other("/ingredients")


@router.post("/ingredients/figures")
def set_send_figures(ctx: Ctx, on: Annotated[str | None, Form()] = None):
    """Whether the scale is sent real nutrition figures, or zeros."""
    settings_store.set_setting(
        ctx.session, ingredient_service.SEND_FIGURES_KEY, "1" if f.checkbox(on) else "0"
    )
    ctx.session.commit()
    ingredient_service.mark_changed()
    return _see_other("/ingredients")


@router.post("/ingredients/{ingredient_id}")
async def change_ingredient(request: Request, ctx: Ctx, ingredient_id: int):
    """One form, several buttons: save, move, put away, tag."""
    ingredient = _ingredient(ctx, ingredient_id)
    form = await request.form()
    action = str(form.get("action", "save"))
    try:
        if action == "save":
            figures = {}
            for key in ingredient_service.FIGURES:
                if key in form:
                    figures[key] = f.opt_float(str(form.get(key)), field=key) or 0.0
            ingredient_service.update(
                ctx.session,
                ingredient,
                name=str(form.get("name", ingredient.name)),
                role=str(form.get("role", ingredient.role)),
                figures=figures,
            )
        elif action in ("up", "down"):
            ingredient_service.move(ctx.session, ingredient, up=action == "up")
        elif action in ("archive", "restore"):
            ingredient_service.set_archived(ctx.session, ingredient, action == "archive")
            jar_ident.reader.relabel(ctx.session)
        elif action == "tag":
            on_reader = jar_ident.reader.current()
            if on_reader is None:
                raise ingredient_service.IngredientError("There is no tag on the reader.")
            jar_ident.assign_ingredient(ctx.session, ingredient, on_reader.uid)
        elif action == "untag":
            jar_ident.unassign(ctx.session, ingredient)
        else:
            raise HTTPException(status_code=422, detail="No such action")
    except (ingredient_service.IngredientError, ValueError) as exc:
        ctx.session.rollback()
        return _ingredients_page(request, ctx, errors=[str(exc)], status_code=400)
    ctx.session.commit()
    return _see_other("/ingredients")
