"""Settings → Supplies: the cupboard, one product to a row.

The list is the ingredient list (`services/ingredients.py`), which is also
the scale's food menu, so its order and its names are the scale's. Around
each product hang its details, its stock and its tag
(`services/supplies.py`, `services/jar_ident.py`). The older `/ingredients`
addresses still answer, for the station's forms and for bookmarks.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse

from app.models import Ingredient, Jar
from app.models.enums import PhotoOwner
from app.models.ingredient import ADJUST, COUNT, PURCHASE
from app.routes import forms as f
from app.routes.deps import ViewContext, get_view_context
from app.routes.station import snapshot
from app.services import alerts as alert_service
from app.services import barcode_image, barcode_lookup
from app.services import ingredients as ingredient_service
from app.data import station as station_words
from app.services import jar_ident, node_lines, settings_store, supplies
from app.services import photos as photo_service
from app.services import station as station_service
from app.templates_env import render

log = logging.getLogger("zakvaska.supplies")

router = APIRouter()

Ctx = Annotated[ViewContext, Depends(get_view_context)]

#: The headings the list is grouped under, in this order.
ROLE_TITLES = {
    "flour": "Flour", "water": "Water", "levain": "Starter", "salt": "Salt",
    "sweetener": "Sweeteners", "fat": "Fats", "other": "Everything else",
}


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _load(ctx: ViewContext, ingredient_id: int) -> Ingredient:
    ingredient = ingredient_service.get(ctx.session, ingredient_id)
    if ingredient is None:
        raise HTTPException(status_code=404, detail="No such supply")
    return ingredient


def _common(ctx: ViewContext) -> dict:
    return {
        "tab": "supplies",
        "fob_color": supplies.fob_color,
        "days_words": supplies.days_words,
        "initial": snapshot(ctx.weight_unit),
    }


# --- the list ----------------------------------------------------------------------


def _list_page(request: Request, ctx: ViewContext, errors=None, status_code: int = 200):
    everything = ingredient_service.all_ingredients(ctx.session, include_archived=True)
    live = [i for i in everything if not i.archived]
    stocks = supplies.all_stock(ctx.session, ctx.now)
    groups = [
        (role, ROLE_TITLES[role], [i for i in live if i.role == role])
        for role in ingredient_service.ROLES
    ]
    return render(
        request=request,
        ctx=ctx,
        name="supplies/list.html",
        context={
            "title": "Supplies",
            "groups": [group for group in groups if group[2]],
            "stocks": stocks,
            "put_away": [i for i in everything if i.archived],
            "roles": ingredient_service.ROLES,
            "send_figures": ingredient_service.send_figures(ctx.session),
            "lookups": barcode_lookup.enabled(ctx.session),
            "can_read_photos": barcode_image.available(),
            "on_scale": ingredient_service.MAX_ON_SCALE,
            "count": len(live),
            "errors": errors or [],
            **_common(ctx),
        },
        status_code=status_code,
    )


@router.get("/supplies", response_class=HTMLResponse)
def supplies_list(request: Request, ctx: Ctx):
    return _list_page(request, ctx)


@router.get("/ingredients")
def old_list():
    return _see_other("/supplies")


def _new_page(request: Request, ctx: ViewContext, values: dict, errors=None, status_code=200,
              looked_up=None):
    return render(
        request=request,
        ctx=ctx,
        name="supplies/new.html",
        context={
            "title": "New supply",
            "values": values,
            "looked_up": looked_up,
            "roles": ingredient_service.ROLES,
            "errors": errors or [],
            **_common(ctx),
        },
        status_code=status_code,
    )


@router.post("/supplies/scan")
async def scan(
    request: Request,
    ctx: Ctx,
    code: Annotated[str, Form()] = "",
    photo: Annotated[UploadFile | None, File()] = None,
):
    """Where every barcode ends up: typed, from a USB scanner (which types
    it and presses Enter), or read out of a photograph.

    A barcode the notebook knows is a restock: straight to that product's
    "Log purchase". One it does not know opens "New supply", filled in from
    a lookup if one answers. Nothing is saved here either way."""
    data = await photo.read() if photo is not None and photo.filename else None
    try:
        if data and not code.strip():
            code = barcode_image.decode(data) or ""
            if not code:
                raise supplies.SupplyError(
                    "No barcode could be read from that picture. Try closer and square on, "
                    "or type the digits."
                )
        wanted = supplies.normalise_barcode(code)
        if wanted is None:
            raise supplies.SupplyError("Scan or type a barcode first.")
    except (ValueError, barcode_image.NoDecoder) as exc:
        return _list_page(request, ctx, errors=[str(exc)], status_code=400)
    known = supplies.with_barcode(ctx.session, wanted)
    if known is not None:
        return _see_other(f"/supplies/{known.id}#purchase")
    found = barcode_lookup.lookup(ctx.session, wanted)
    values = {"barcode": wanted, "role": "other"}
    if found is not None:
        values.update(
            name=found.scale_name, product_name=found.product_name, brand=found.brand,
            package=f"{found.package_g:g} g" if found.package_g else "",
            figures=found.figures,
        )
    return _new_page(request, ctx, values, looked_up=found)


@router.post("/supplies/lookups")
def set_lookups(ctx: Ctx, on: Annotated[str | None, Form()] = None):
    """Whether an unknown barcode is looked up online."""
    settings_store.set_setting(
        ctx.session, barcode_lookup.LOOKUP_KEY, "1" if f.checkbox(on) else "0"
    )
    ctx.session.commit()
    return _see_other("/supplies")


@router.get("/supplies/new", response_class=HTMLResponse)
def new_supply_form(request: Request, ctx: Ctx, barcode: str = ""):
    return _new_page(request, ctx, {"barcode": barcode, "role": "other"})


@router.post("/supplies")
async def create_supply(request: Request, ctx: Ctx):
    form = await request.form()
    values = {key: str(form.get(key, "")) for key in
              ("name", "role", "product_name", "brand", "barcode", "package")}
    values["role"] = values["role"] or "other"
    name, role = values["name"], values["role"]
    found = None
    try:
        figures = {
            key: f.opt_float(str(form.get(key)), field=key) or 0.0
            for key in ingredient_service.FIGURES if key in form
        }
        values["figures"] = figures
        package_g = f.opt_weight(
            values["package"], ctx.weight_unit, field="One package", name=name, role=role
        )
        made = ingredient_service.create(ctx.session, name=name, role=role)
        if figures:
            ingredient_service.update(ctx.session, made, figures=figures)
        supplies.update_details(
            ctx.session, made, product_name=values["product_name"], brand=values["brand"],
            barcode=values["barcode"], package_g=package_g,
        )
        # If this barcode was looked up on the way here, the answer is kept
        # on the product exactly as it came.
        found = barcode_lookup.remembered(made.barcode)
        if found is not None:
            made.lookup_source, made.lookup_json = found.source, found.raw
    except ValueError as exc:  # IngredientError and SupplyError are both
        ctx.session.rollback()
        return _new_page(request, ctx, values, errors=[str(exc)], status_code=400,
                         looked_up=barcode_lookup.remembered(_quiet_code(values["barcode"])))
    ctx.session.commit()
    return _see_other(f"/supplies/{made.id}")


def _quiet_code(raw: str) -> str | None:
    try:
        return supplies.normalise_barcode(raw)
    except supplies.SupplyError:
        return None


# --- one product ---------------------------------------------------------------------


def _detail_page(request: Request, ctx: ViewContext, ingredient: Ingredient, errors=None,
                 status_code: int = 200, scan_ready: bool = False):
    photo = photo_service.get_photo(ctx.session, ingredient.photo_id) if ingredient.photo_id else None
    return render(
        request=request,
        ctx=ctx,
        name="supplies/detail.html",
        context={
            "title": ingredient.title,
            "supply": ingredient,
            "stock": supplies.stock_of(ctx.session, ingredient, ctx.now),
            "history": supplies.history(ctx.session, ingredient, ctx.now)[:60],
            "spec_fields": supplies.SPEC_FIELDS.get(ingredient.role, ()),
            # What the feeding station paints it when it has no colour of its own.
            "kind_colour": station_service.look_of(
                ingredient.name, station_service.kind_of(ingredient.name, ingredient.role)
            )["colour"],
            "roles": ingredient_service.ROLES,
            "figures": ingredient_service.FIGURES,
            "photo": photo,
            "now_local": f.utc_to_local_input(ctx.now, ctx.tz),
            "errors": errors or [],
            "scan_ready": scan_ready,
            "can_read_photos": barcode_image.available(),
            **_common(ctx),
        },
        status_code=status_code,
    )


@router.get("/supplies/{ingredient_id}", response_class=HTMLResponse)
def supply_detail(request: Request, ctx: Ctx, ingredient_id: int, scan: int = 0):
    """`?scan=1` puts the barcode scanner at the top: a phone sent here by
    the counter's tap tag, just after this product's fob was read."""
    return _detail_page(request, ctx, _load(ctx, ingredient_id), scan_ready=bool(scan))


@router.post("/supplies/{ingredient_id}")
async def save_supply(request: Request, ctx: Ctx, ingredient_id: int):
    """The product's details: its names, its role, and the rest."""
    ingredient = _load(ctx, ingredient_id)
    form = await request.form()

    def text(key: str) -> str:
        return str(form.get(key, ""))

    try:
        figures = {
            key: f.opt_float(text(key), field=key) or 0.0
            for key in ingredient_service.FIGURES if key in form
        }
        ingredient_service.update(
            ctx.session, ingredient, name=text("name") or ingredient.name,
            role=text("role") or ingredient.role, figures=figures,
        )
        weights = {"name": ingredient.name, "role": ingredient.role}
        supplies.update_details(
            ctx.session,
            ingredient,
            product_name=text("product_name"),
            brand=text("brand"),
            barcode=text("barcode"),
            package_g=f.opt_weight(text("package"), ctx.weight_unit, field="One package", **weights),
            notes=text("notes"),
            tag_label=text("tag_label"),
            specs={key: text(f"spec_{key}") for key, _, _ in
                   supplies.SPEC_FIELDS.get(ingredient.role, ())},
            reorder_days=f.opt_int(text("reorder_days"), field="Days of warning"),
            reorder_min_g=f.opt_weight(
                text("reorder_min"), ctx.weight_unit, field="Reorder weight", **weights
            ),
        )
        # The feeding station's colour for it: its own, or its kind's (None).
        ingredient.colour = (
            f.opt_color(text("colour"), field="Station colour")
            if text("colour_own") == "1" else None
        )
    except ValueError as exc:
        ctx.session.rollback()
        return _detail_page(request, ctx, ingredient, errors=[str(exc)], status_code=400)
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _see_other(f"/supplies/{ingredient.id}")


@router.post("/supplies/{ingredient_id}/stock")
def log_stock(
    request: Request,
    ctx: Ctx,
    ingredient_id: int,
    kind: Annotated[str, Form()],
    grams: Annotated[str, Form()] = "",
    packages: Annotated[str, Form()] = "",
    price: Annotated[str, Form()] = "",
    store: Annotated[str, Form()] = "",
    best_by: Annotated[str, Form()] = "",
    at: Annotated[str, Form()] = "",
    note: Annotated[str, Form()] = "",
    sign: Annotated[str, Form()] = "",
):
    """Bought some, counted what is left, or put the figure right."""
    ingredient = _load(ctx, ingredient_id)
    try:
        weight = f.opt_weight(
            grams, ctx.weight_unit, field="Weight", name=ingredient.name, role=ingredient.role
        )
        if kind == ADJUST and weight is not None and sign == "minus":
            weight = -weight
        supplies.log_event(
            ctx.session,
            ingredient,
            kind,
            grams=weight,
            packages=f.opt_float(packages, field="Packages") if kind == PURCHASE else None,
            price=f.opt_float(price, field="Price"),
            store=store,
            best_by=date.fromisoformat(best_by) if best_by.strip() else None,
            at=f.local_to_utc(at, ctx.tz, default=ctx.now),
            note=note,
            now=ctx.now,
        )
    except ValueError as exc:
        ctx.session.rollback()
        return _detail_page(request, ctx, ingredient, errors=[str(exc)], status_code=400)
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _see_other(f"/supplies/{ingredient.id}")


@router.post("/supplies/{ingredient_id}/tag")
def tag_supply(
    request: Request,
    ctx: Ctx,
    ingredient_id: int,
    action: Annotated[str, Form()] = "give",
    uid: Annotated[str, Form()] = "",
    confirm: Annotated[str, Form()] = "",
):
    """Give this product the fob on the reader, or take its fob away.

    A fob that is already something else's is not moved without being
    asked: the page says whose it is and the same form comes back with
    `confirm`. Then the fob is the one that was asked about (`uid`), which
    may have been lifted off the reader while the question was read."""
    ingredient = _load(ctx, ingredient_id)
    if action == "remove":
        jar_ident.unassign(ctx.session, ingredient)
        ctx.session.commit()
        return _see_other(f"/supplies/{ingredient.id}")
    if ingredient.archived:
        raise HTTPException(status_code=409, detail="It is put away.")
    asked = jar_ident.clean_uid(uid) if f.checkbox(confirm) else None
    on_reader = jar_ident.reader.current()
    tag = asked or (on_reader.uid if on_reader is not None else None)
    if tag is None:
        return _detail_page(
            request, ctx, ingredient,
            errors=[station_words.TAG_ERRORS["down" if node_lines.registry.reader_down() else "none"]],
            status_code=400
        )
    owner = _owner_of(ctx, tag)
    if owner is not None and owner is not ingredient and asked is None:
        return render(
            request=request,
            ctx=ctx,
            name="supplies/confirm_tag.html",
            context={
                "title": "Move this fob?",
                "supply": ingredient,
                "owner_name": owner.name,
                "owner_is_jar": isinstance(owner, Jar),
                "uid": tag,
                **_common(ctx),
            },
        )
    jar_ident.assign_ingredient(ctx.session, ingredient, tag)
    ctx.session.commit()
    return _see_other(f"/supplies/{ingredient.id}")


def _owner_of(ctx: ViewContext, uid: str) -> Jar | Ingredient | None:
    from sqlalchemy import select

    return (
        ctx.session.scalars(select(Jar).where(Jar.nfc_uid == uid)).first()
        or ctx.session.scalars(select(Ingredient).where(Ingredient.nfc_uid == uid)).first()
    )


@router.post("/supplies/{ingredient_id}/photo")
async def photo_supply(
    request: Request,
    ctx: Ctx,
    ingredient_id: int,
    photo: Annotated[UploadFile | None, File()] = None,
):
    """A picture of the bag, through the same pipeline as every other photo."""
    ingredient = _load(ctx, ingredient_id)
    data = await photo.read() if photo is not None and photo.filename else None
    if not data:
        return _see_other(f"/supplies/{ingredient.id}")
    try:
        stored = photo_service.attach(
            ctx.session, owner_type=PhotoOwner.INGREDIENT, owner_id=ingredient.id,
            data=data, now=ctx.now,
        )
    except photo_service.PhotoError as exc:
        ctx.session.rollback()
        return _detail_page(request, ctx, ingredient, errors=[str(exc)], status_code=400)
    ingredient.photo_id = stored.id
    ctx.session.commit()
    return _see_other(f"/supplies/{ingredient.id}")


@router.post("/supplies/{ingredient_id}/move")
def move_supply(ctx: Ctx, ingredient_id: int, direction: Annotated[str, Form()]):
    ingredient = _load(ctx, ingredient_id)
    if not ingredient.archived:
        ingredient_service.move_in_role(ctx.session, ingredient, up=direction == "up")
    ctx.session.commit()
    return _see_other("/supplies")


@router.post("/supplies/{ingredient_id}/archive")
def archive_supply(ctx: Ctx, ingredient_id: int, archived: Annotated[str, Form()] = "1"):
    """Put away, or brought back. Never deleted: a feeding may name it."""
    ingredient = _load(ctx, ingredient_id)
    ingredient_service.set_archived(ctx.session, ingredient, archived == "1")
    jar_ident.reader.relabel(ctx.session)
    alert_service.reconcile(ctx.session, ctx.now)
    ctx.session.commit()
    return _see_other("/supplies")


# --- the older addresses: the same things, as the station's forms post them -------------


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
        return _list_page(request, ctx, errors=[str(exc)], status_code=400)
    ctx.session.commit()
    return _see_other("/supplies")


@router.post("/ingredients/figures")
def set_send_figures(ctx: Ctx, on: Annotated[str | None, Form()] = None):
    """Whether the scale is sent real nutrition figures, or zeros."""
    settings_store.set_setting(
        ctx.session, ingredient_service.SEND_FIGURES_KEY, "1" if f.checkbox(on) else "0"
    )
    ctx.session.commit()
    ingredient_service.mark_changed()
    return _see_other("/supplies")


@router.post("/ingredients/{ingredient_id}")
async def change_ingredient(request: Request, ctx: Ctx, ingredient_id: int):
    """One form, several buttons: save, move, put away, tag."""
    ingredient = _load(ctx, ingredient_id)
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
        return _list_page(request, ctx, errors=[str(exc)], status_code=400)
    ctx.session.commit()
    return _see_other("/supplies")
