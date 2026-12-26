"""A cheese in the recipe book: its page, scaled to the milk in hand, and the
form that writes a new one or a new version. Under /recipes, where the
breads are; the figures are read by the cheese planner's own reader."""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.data import cheese as words
from app.models.cheese import CheeseRecipe, CheeseRecipeVersion
from app.routes import forms as f
from app.routes.cheese import field_context, read_mix
from app.routes.deps import ViewContext, get_view_context
from app.services import cheese as cheese_service
from app.services import cheese_recipes, measures
from app.templates_env import render

router = APIRouter(prefix="/recipes/cheese")

Ctx = Annotated[ViewContext, Depends(get_view_context)]


def _load(ctx: ViewContext, recipe_id: int) -> CheeseRecipe:
    recipe = cheese_recipes.get_recipe(ctx.session, recipe_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail="No such recipe")
    return recipe


# --- The form -----------------------------------------------------------------


def _form_context(ctx: ViewContext, recipe: CheeseRecipe | None, params, errors: list[str] | None = None) -> dict:
    latest = recipe.latest if recipe else None
    mix, notes = read_mix(ctx, params, latest)

    def said(name: str, otherwise) -> str:
        return params[name] if name in params else otherwise or ""

    return {
        **field_context(ctx, replace(mix, tablet_l=None)),
        "title": "Edit recipe" if recipe else "New cheese", "recipe": recipe,
        "notes_said": [*(errors or []), *notes],
        "typed": {
            "name": said("name", recipe and recipe.name), "about": said("about", recipe and recipe.about),
            "source": said("source", recipe and recipe.source), "notes": said("notes", latest and latest.notes),
            "difficulty": _difficulty(params.get("difficulty"), recipe.difficulty if recipe else 1),
        },
    }


def _difficulty(raw: str | None, otherwise: int) -> int:
    return int(raw) if raw in ("1", "2", "3") else otherwise


async def _save(request: Request, ctx: ViewContext, recipe: CheeseRecipe | None):
    params = {key: str(value) for key, value in (await request.form()).items()}
    mix, notes = read_mix(ctx, params, recipe.latest if recipe else None)
    errors = []
    # A figure that could not be read is put right before it is kept.
    if not notes:
        try:
            saved = cheese_recipes.save(
                ctx.session, recipe, mix, name=(f.opt_str(params.get("name")) or "")[:120],
                about=(f.opt_str(params.get("about")) or "")[:300] or None,
                difficulty=_difficulty(params.get("difficulty"), 1),
                source=(f.opt_str(params.get("source")) or "")[:200] or None,
                notes="\n".join((f.opt_str(params.get("notes")) or "").splitlines()) or None,
            )
            ctx.session.commit()
            return RedirectResponse(f"/recipes/cheese/{saved.id}", status_code=303)
        except ValueError as exc:
            errors = [str(exc)]
    return render(request=request, ctx=ctx, name="recipes/cheese_form.html",
                  context=_form_context(ctx, recipe, params, errors), status_code=400)


@router.get("/new", response_class=HTMLResponse)
def new_form(request: Request, ctx: Ctx) -> HTMLResponse:
    return render(request=request, ctx=ctx, name="recipes/cheese_form.html", context=_form_context(ctx, None, {}))


@router.get("/new/form", response_class=HTMLResponse)
def new_form_part(request: Request, ctx: Ctx) -> HTMLResponse:
    return render(request=request, ctx=ctx, name="recipes/cheese_form_part.html",
                  context=_form_context(ctx, None, dict(request.query_params)))


@router.post("/new")
async def create(request: Request, ctx: Ctx):
    return await _save(request, ctx, None)


@router.get("/{recipe_id}/edit", response_class=HTMLResponse)
def edit_form(request: Request, ctx: Ctx, recipe_id: int) -> HTMLResponse:
    return render(request=request, ctx=ctx, name="recipes/cheese_form.html",
                  context=_form_context(ctx, _load(ctx, recipe_id), {}))


@router.get("/{recipe_id}/edit/form", response_class=HTMLResponse)
def edit_form_part(request: Request, ctx: Ctx, recipe_id: int) -> HTMLResponse:
    return render(request=request, ctx=ctx, name="recipes/cheese_form_part.html",
                  context=_form_context(ctx, _load(ctx, recipe_id), dict(request.query_params)))


@router.post("/{recipe_id}/edit")
async def edit(request: Request, ctx: Ctx, recipe_id: int):
    return await _save(request, ctx, _load(ctx, recipe_id))


# --- One recipe ---------------------------------------------------------------


def _page(request: Request, ctx: ViewContext, recipe: CheeseRecipe, version: CheeseRecipeVersion, milk: str):
    mix, error = cheese_recipes.mix_of(version), None
    try:
        litres = measures.volume_from(milk, ctx.volume_unit, kept=mix.litres)
        if litres is not None:
            if not cheese_service.MIN_L <= litres <= cheese_service.MAX_L:
                raise ValueError("That is not an amount of milk to make cheese from.")
            mix = replace(mix, litres=litres)
    except ValueError as exc:
        error = str(exc)
    mix = replace(mix, tablet_l=cheese_service.tablet_sets(ctx.session, ctx.volume_unit) if mix.rennet else None)
    return render(request=request, ctx=ctx, name="recipes/cheese.html", context={
        "title": recipe.name, "recipe": recipe, "version": version, "words": words,
        "is_latest": version is recipe.latest, "mix": mix, "scale_error": error,
        "lines": cheese_service.lines(mix), "vessels": None, "steps": cheese_service.specs(mix),
        "dose_unit": measures.dose_unit(ctx.weight_unit, ctx.volume_unit),
        "batches": cheese_recipes.batches_of(ctx.session, recipe),
    })


@router.get("/{recipe_id}", response_class=HTMLResponse)
def recipe_page(request: Request, ctx: Ctx, recipe_id: int, milk: str = "") -> HTMLResponse:
    recipe = _load(ctx, recipe_id)
    return _page(request, ctx, recipe, recipe.latest, milk)


@router.get("/{recipe_id}/v/{number}", response_class=HTMLResponse)
def version_page(request: Request, ctx: Ctx, recipe_id: int, number: int, milk: str = "") -> HTMLResponse:
    recipe = _load(ctx, recipe_id)
    version = next((one for one in recipe.versions if one.version == number), None)
    if version is None:
        raise HTTPException(status_code=404, detail="No such recipe version")
    return _page(request, ctx, recipe, version, milk)


@router.post("/{recipe_id}/archive")
def archive(ctx: Ctx, recipe_id: int, archived: Annotated[str, Form()] = "1"):
    recipe = _load(ctx, recipe_id)
    recipe.archived = archived == "1"
    ctx.session.commit()
    return RedirectResponse(f"/recipes/cheese/{recipe.id}", status_code=303)
