"""What an AI assistant may read in the notebook and do to it: one registry.

Every tool is a name, a description written for the assistant, a JSON input
schema, whether it only reads, and a function that takes the same
`ViewContext` a page gets (a session, the clock, the zone and the display
units) and returns plain JSON. The functions are thin: each one calls the
services the pages call, in the order the pages call them, so an assistant
can never write a row a person could not have written from the page, and
never works anything out a second way.

Things to hold to:

* **No deleting.** There is no tool that archives, clears or removes
  anything. A wrong entry is put right on the page by a person.
* **Display units out, written quantities in.** Weights come back in the
  unit the baker reads, temperatures in °F or °C as set. A weight goes in
  through `measures.parse_quantity` ("250 g", "1 lb 2 oz", "1 ½ cups", or a
  bare number in the display unit), exactly as a form field does.
* **Times are the kitchen's.** A time going in is the wall clock of
  `ZAKVASKA_TZ` ("2026-12-11T07:30"), or ISO with an offset; times come back
  in that zone. Storage is UTC, as everywhere.
* **Marked.** A feeding, an observation or a bake step an assistant writes
  carries `source = "assistant"`, and the pages say "by assistant" beside it.

`call` runs one tool in one transaction: committed for a write, rolled back
for a read, so a read tool cannot leave anything behind.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.alert import Alert
from app.models.bake import Bake, BakeStageLog
from app.models.base import utcnow
from app.models.enums import BakeMethod, BakeStatus, IngredientRole
from app.models.feeding import SOURCE_ASSISTANT, Feeding
from app.models.jar import Jar
from app.models.recipe import EquipmentProgram, RecipeVersion
from app.routes import forms as f
from app.routes.deps import ViewContext
from app.services import alerts as alert_service
from app.services import bakeplan
from app.services import bakes as bake_service
from app.services import box as box_service
from app.services import derived, followalong, measures, scaling, settings_store
from app.services import hints as hint_service
from app.services import jars as jar_service
from app.services import plan as plan_service
from app.services import recipes as recipe_service
from app.services import supplies
from app.services.box_live import live as box_live
from app.services.units import format_temp, humanize_since, humanize_until, temp_to_celsius

log = logging.getLogger("zakvaska.assistant")

#: What an assistant's rows carry in their `source` column.
ASSISTANT = SOURCE_ASSISTANT

#: The longest snooze an assistant may ask for: a day. Longer than that is
#: not a snooze, it is ignoring the jar, and that is the baker's to decide.
MAX_SNOOZE_MIN = 24 * 60


class ToolError(ValueError):
    """Something the assistant asked that the notebook will not do, in words
    worth saying back to it: an unknown jar, an unreadable amount."""


@dataclass(frozen=True)
class Tool:
    """One thing an assistant can do."""

    name: str
    title: str
    description: str
    fn: Callable[[ViewContext, dict[str, Any]], dict[str, Any]]
    #: JSON Schema for each argument, by name.
    params: dict[str, dict[str, Any]] = field(default_factory=dict)
    required: tuple[str, ...] = ()
    read_only: bool = True
    #: The same call twice leaves the notebook as one call did.
    idempotent: bool = False

    @property
    def input_schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": self.params,
            "required": list(self.required),
            "additionalProperties": False,
        }


#: Every tool, by name, in the order they are listed to an assistant.
REGISTRY: dict[str, Tool] = {}


def tool(
    name: str,
    title: str,
    description: str,
    *,
    params: dict[str, dict[str, Any]] | None = None,
    required: tuple[str, ...] = (),
    read_only: bool = True,
    idempotent: bool | None = None,
):
    """Register the decorated function as a tool."""

    def register(fn):
        assert name not in REGISTRY, f"two tools called {name}"
        REGISTRY[name] = Tool(
            name=name,
            title=title,
            description=description,
            fn=fn,
            params=params or {},
            required=required,
            read_only=read_only,
            idempotent=read_only if idempotent is None else idempotent,
        )
        return fn

    return register


def context(session: Session, now: datetime | None = None) -> ViewContext:
    """What a tool sees: the same as a page does."""
    return ViewContext(
        session=session,
        now=now or utcnow(),
        tz=get_settings().tz,
        temp_unit=settings_store.temp_unit(session),
        weight_unit=settings_store.weight_unit(session),
    )


def call(
    name: str,
    arguments: dict[str, Any] | None,
    *,
    session: Session,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run one tool in one transaction and return what it answered.

    A `ToolError` is the tool saying no; anything else is a fault. Either
    way nothing it did is kept.
    """
    found = REGISTRY.get(name)
    if found is None:
        raise ToolError(f"There is no tool called {name!r}.")
    if arguments is not None and not isinstance(arguments, dict):
        raise ToolError("Arguments must be an object.")
    unknown = sorted(set(arguments or {}) - set(found.params))
    if unknown:
        raise ToolError(f"{name} takes no argument called {', '.join(unknown)}.")
    missing = [key for key in found.required if (arguments or {}).get(key) in (None, "")]
    if missing:
        raise ToolError(f"{name} needs {', '.join(missing)}.")
    ctx = context(session, now)
    try:
        result = found.fn(ctx, dict(arguments or {}))
    except BaseException:
        session.rollback()
        raise
    if found.read_only:
        session.rollback()
    else:
        session.commit()
    return result


# --- Reading arguments -------------------------------------------------------


def _int(args: dict, key: str) -> int | None:
    value = args.get(key)
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ToolError(f"{key} must be a whole number.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be a whole number.") from None
    if number != float(value):
        raise ToolError(f"{key} must be a whole number.")
    return number


def _num(args: dict, key: str) -> float | None:
    value = args.get(key)
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ToolError(f"{key} must be a number.")
    try:
        return float(value)
    except (TypeError, ValueError):
        raise ToolError(f"{key} must be a number.") from None


def _str(args: dict, key: str) -> str | None:
    value = args.get(key)
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = f"{value:g}"
    if not isinstance(value, str):
        raise ToolError(f"{key} must be text.")
    return value.strip() or None


def _bool(args: dict, key: str, default: bool | None = None) -> bool | None:
    value = args.get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "yes", "1"):
        return True
    if isinstance(value, str) and value.strip().lower() in ("false", "no", "0"):
        return False
    raise ToolError(f"{key} must be true or false.")


def _moment(ctx: ViewContext, args: dict, key: str) -> datetime | None:
    """A time the assistant gave: the kitchen's wall clock, or ISO with an
    offset. "now" is now."""
    raw = _str(args, key)
    if raw is None:
        return None
    if raw.lower() == "now":
        return ctx.now
    try:
        return f.local_to_utc(raw, ctx.tz, default=ctx.now)
    except ValueError:
        raise ToolError(
            f"{key}: {raw!r} is not a time I can read. Use the kitchen's clock "
            "as YYYY-MM-DDTHH:MM, e.g. 2026-12-11T07:30."
        ) from None


def _not_future(ctx: ViewContext, moment: datetime, what: str) -> datetime:
    if moment > ctx.now + timedelta(minutes=2):
        raise ToolError(f"{what} cannot be in the future.")
    return moment


# --- Saying things back ------------------------------------------------------


def _when(ctx: ViewContext, moment: datetime | None) -> str | None:
    """A moment as the kitchen reads it, with how far off it is."""
    if moment is None:
        return None
    local = moment.astimezone(ctx.tz)
    relative = (
        humanize_until(moment, ctx.now)
        if moment > ctx.now
        else humanize_since(moment, ctx.now)
    )
    return f"{local:%a %d %b %H:%M} ({relative})"


def _weight(
    ctx: ViewContext, grams: float | None, name: str | None = None, role=None
) -> str | None:
    shown = measures.measure(grams, ctx.weight_unit, name=name, role=role)
    if shown is None:
        return None
    return f"≈ {shown.text}" if shown.approximate else shown.text


def _temp(ctx: ViewContext, celsius: float | None) -> str | None:
    return None if celsius is None else format_temp(celsius, ctx.temp_unit)


def _units(ctx: ViewContext) -> dict[str, str]:
    return {
        "temperature": f"°{ctx.temp_unit}",
        "weight": measures.UNIT_LABELS.get(ctx.weight_unit, ctx.weight_unit),
    }


# --- Loading ------------------------------------------------------------------


def _jar(ctx: ViewContext, jar_id: int | None) -> Jar:
    jar = jar_service.get_jar(ctx.session, jar_id) if jar_id is not None else None
    if jar is None:
        raise ToolError(f"There is no jar {jar_id}. list_jars says which there are.")
    return jar


def _bake(ctx: ViewContext, bake_id: int | None) -> Bake:
    bake = bake_service.get_bake(ctx.session, bake_id) if bake_id is not None else None
    if bake is None:
        raise ToolError(f"There is no bake {bake_id}. list_bakes says which there are.")
    return bake


def _step(bake: Bake, step_id: int | None) -> BakeStageLog:
    found = bake_service.get_stage(None, bake, step_id) if step_id is not None else None
    if found is None:
        raise ToolError(
            f"Bake {bake.id} has no step {step_id}. get_bake lists its steps."
        )
    return found


def _version(ctx: ViewContext, version_id: int | None) -> RecipeVersion:
    version = ctx.session.get(RecipeVersion, version_id) if version_id is not None else None
    if version is None:
        raise ToolError(
            f"There is no recipe version {version_id}. list_recipes gives each "
            "recipe's version_id."
        )
    return version


# --- Jars ---------------------------------------------------------------------


def _jar_brief(ctx: ViewContext, card: jar_service.JarCard) -> dict[str, Any]:
    jar = card.jar
    made = plan_service.jar_plan(
        ctx.session, jar, now=ctx.now, until=ctx.now + timedelta(days=2)
    )
    readiness = made.readiness_at(ctx.now)
    band = readiness.band if readiness is not None else None
    life = jar_service.life_of(jar, band, card.status.is_overdue)
    last = card.last_feeding
    return {
        "jar_id": jar.id,
        "name": jar.name,
        "control": jar.is_control,
        "state": jar.state.value,
        "archived": jar.archived,
        "life": life.value,
        "readiness": f"{band.label}: {band.blurb}" if band else None,
        "peak_expected": (
            _when(ctx, made.last_cycle.peak_at) if made.last_cycle else None
        ),
        "peak_is_estimate": made.is_estimate,
        "last_fed": _when(ctx, last.fed_at) if last else None,
        "last_feed_ratio": (
            derived.feeding_ratio(last.starter_g, last.flour_g, last.water_g)
            if last
            else None
        ),
        "next_feed_due": _when(ctx, card.status.next_due_at),
        "feed_overdue": card.status.is_overdue,
    }


def _feeding(ctx: ViewContext, feeding: Feeding, jar: Jar) -> dict[str, Any]:
    flour_name = feeding.flour_type or jar.flour_type or "flour"
    return {
        "feeding_id": feeding.id,
        "fed": _when(ctx, feeding.fed_at),
        "starter": _weight(ctx, feeding.starter_g, "starter", IngredientRole.LEVAIN),
        "flour": _weight(ctx, feeding.flour_g, flour_name, IngredientRole.FLOUR),
        "water": _weight(ctx, feeding.water_g, "water", IngredientRole.WATER),
        "flour_type": feeding.flour_type,
        "ratio": derived.feeding_ratio(feeding.starter_g, feeding.flour_g, feeding.water_g),
        "water_temp": _temp(ctx, feeding.water_temp_c),
        "room_temp": _temp(ctx, feeding.ambient_temp_c),
        "notes": feeding.notes,
        "source": feeding.source,
    }


def _event(ctx: ViewContext, event: jar_service.TimelineEvent, jar: Jar) -> dict[str, Any]:
    if event.kind == "feeding":
        return {"kind": "feeding", **_feeding(ctx, event.obj, jar)}
    if event.kind == "observation":
        seen = event.obj
        rise = event.detail.get("rise_pct")
        return {
            "kind": "observation",
            "observation_id": seen.id,
            "at": _when(ctx, seen.observed_at),
            "peaked": seen.peaked,
            "rise_pct": round(rise) if rise is not None else None,
            "bubbles": seen.bubbles.value if seen.bubbles else None,
            "smell": seen.smell,
            "texture": seen.texture,
            "notes": seen.notes,
            "source": seen.source,
        }
    change = event.obj
    return {
        "kind": "state_change",
        "at": _when(ctx, change.changed_at),
        "from": change.from_state.value if change.from_state else None,
        "to": change.to_state.value,
        "note": change.note,
    }


@tool(
    "list_jars",
    "List starter jars",
    "Every starter jar, the ones needing attention first: how lively it is "
    "now, when it is expected to peak, and when its next feed is due.",
    params={
        "include_archived": {
            "type": "boolean",
            "description": "Also list jars put away for good. Default false.",
        }
    },
)
def list_jars(ctx: ViewContext, args: dict) -> dict:
    archived = _bool(args, "include_archived", False)
    jars = jar_service.list_jars(ctx.session, include_archived=bool(archived))
    cards = [jar_service.jar_card(ctx.session, jar, ctx.now) for jar in jars]
    return {"jars": [_jar_brief(ctx, card) for card in cards]}


@tool(
    "get_jar",
    "Read one jar",
    "One jar in full: what it is, how ready it is, its planned feeds, and its "
    "most recent feedings, observations and state changes, newest first.",
    params={
        "jar_id": {"type": "integer", "description": "From list_jars."},
        "events": {
            "type": "integer",
            "description": "How many timeline entries to include. Default 10, at most 50.",
            "minimum": 0,
            "maximum": 50,
        },
    },
    required=("jar_id",),
)
def get_jar(ctx: ViewContext, args: dict) -> dict:
    jar = _jar(ctx, _int(args, "jar_id"))
    events = _int(args, "events")
    events = 10 if events is None else max(0, min(50, events))
    card = jar_service.jar_card(ctx.session, jar, ctx.now)
    made = plan_service.jar_plan(
        ctx.session, jar, now=ctx.now, until=ctx.now + timedelta(days=2)
    )
    return {
        **_jar_brief(ctx, card),
        "origin": jar.origin.value,
        "culture_name": jar.culture_name,
        "flour_type": jar.flour_type,
        "feeds_per_day": settings_store.jar_feeds_per_day(ctx.session, jar),
        "parent_jar_id": jar.parent_jar_id,
        "notes": jar.notes,
        "planned_feeds": [_when(ctx, one.at) for one in made.planned[:4]],
        "peaks_recorded": made.peaks_recorded,
        "timeline": [
            _event(ctx, one, jar) for one in jar_service.timeline(ctx.session, jar)[:events]
        ],
    }


# --- Bakes --------------------------------------------------------------------


def _step_brief(ctx: ViewContext, log_row: BakeStageLog | None) -> dict | None:
    if log_row is None:
        return None
    return {
        "step_id": log_row.id,
        "name": log_row.name,
        "hands_on": log_row.hands_on,
        "planned_start": _when(ctx, log_row.planned_start),
        "planned_end": _when(ctx, log_row.planned_end),
        "planned_min": log_row.planned_min,
        "started": _when(ctx, log_row.actual_start),
        "finished": _when(ctx, log_row.actual_end),
    }


def _step_full(ctx: ViewContext, bake: Bake, log_row: BakeStageLog) -> dict:
    folds = followalong.fold_moments(log_row)
    lid_off = followalong.lid_off_moment(log_row)
    return {
        **_step_brief(ctx, log_row),
        "state": (
            "done" if log_row.is_done else "running" if log_row.is_running else "to do"
        ),
        "temp": _temp(ctx, log_row.planned_temp_c),
        "must_be_home": log_row.must_be_home,
        "took_min": log_row.actual_min,
        "drift_min": log_row.drift_min,
        "at_peak": log_row.at_peak,
        "notes": log_row.notes,
        "by_assistant": log_row.source == ASSISTANT,
        "folds_at": [_when(ctx, one) for one in folds] or None,
        "lid_off_at": _when(ctx, lid_off),
        "preheat_at": _when(ctx, followalong.preheat_moment(log_row)),
    }


def _now_view(ctx: ViewContext, bake: Bake) -> followalong.NowView:
    busy = (
        followalong.busy_for(ctx.session, bake, now=ctx.now, tz=ctx.tz)
        if followalong.has_plan(bake)
        else ()
    )
    return followalong.now_view(bake, now=ctx.now, busy=busy)


def _bake_brief(ctx: ViewContext, bake: Bake) -> dict[str, Any]:
    out: dict[str, Any] = {
        "bake_id": bake.id,
        "bake": bake.label,
        "recipe_id": bake.version.recipe_id,
        "version_id": bake.recipe_version_id,
        "dough": hint_service.dough_of(bake.version),
        "status": bake.status.value,
        "method": bake.method.value,
        "jar": bake.jar.name if bake.jar else None,
        "jar_id": bake.jar_id,
        "started": _when(ctx, bake.started_at),
        "finished": _when(ctx, bake.finished_at),
    }
    if bake.status in (BakeStatus.PLANNED, BakeStatus.IN_PROGRESS):
        view = _now_view(ctx, bake)
        out["now"] = {
            "running": _step_brief(ctx, view.running),
            "due_by_plan": _step_brief(ctx, view.due_now),
            "next_to_start": _step_brief(ctx, view.next_up),
            "next_hands_on": _step_brief(ctx, view.next_hands_on),
            "behind_min": round(view.behind_min) if view.is_behind else 0,
            "ends": _when(ctx, view.ends_at),
            "ask_was_levain_at_peak": _step_brief(ctx, view.ask_peak),
            "clashes": [
                {
                    "step_id": clash.log.id,
                    "step": clash.log.name,
                    "at": _when(ctx, clash.moment),
                    "busy": clash.label,
                }
                for clash in view.clashes
            ],
        }
    if bake.result is not None:
        out["rating"] = bake.result.rating
    return out


@tool(
    "list_bakes",
    "List bakes",
    "Bakes, newest first: planned, under way and finished, with what each "
    "is on now.",
    params={
        "status": {
            "type": "string",
            "enum": [one.value for one in BakeStatus],
            "description": "Only bakes in this state.",
        },
        "recipe_id": {"type": "integer", "description": "Only bakes of this recipe."},
        "jar_id": {"type": "integer", "description": "Only bakes raised by this jar."},
        "limit": {
            "type": "integer",
            "description": "At most this many. Default 15, at most 100.",
            "minimum": 1,
            "maximum": 100,
        },
    },
)
def list_bakes(ctx: ViewContext, args: dict) -> dict:
    raw = _str(args, "status")
    try:
        status = BakeStatus(raw) if raw else None
    except ValueError:
        raise ToolError(f"status must be one of {', '.join(BakeStatus)}.") from None
    limit = _int(args, "limit") or 15
    found = bake_service.list_bakes(
        ctx.session,
        recipe_id=_int(args, "recipe_id"),
        jar_id=_int(args, "jar_id"),
        status=status,
    )
    return {"bakes": [_bake_brief(ctx, bake) for bake in found[: max(1, min(100, limit))]]}


@tool(
    "get_bake",
    "Read one bake",
    "One bake in full: every step with its planned time and what really "
    "happened (started, finished, how long it took, drift from the plan), "
    "where the bake is now, the scaled ingredients and the result.",
    params={"bake_id": {"type": "integer", "description": "From list_bakes or whats_happening."}},
    required=("bake_id",),
)
def get_bake(ctx: ViewContext, args: dict) -> dict:
    bake = _bake(ctx, _int(args, "bake_id"))
    scaled = bake_service.scaled(bake)
    result = bake.result
    return {
        **_bake_brief(ctx, bake),
        "oven_temp": _temp(ctx, bake.oven_temp_c),
        "steps": [_step_full(ctx, bake, one) for one in bake.stage_logs],
        "ingredients": (
            [
                {
                    "name": one.name,
                    "baker_pct": round(one.baker_pct, 1),
                    "amount": _weight(ctx, one.grams, one.name, one.role),
                }
                for one in scaled.ingredients
            ]
            if scaled
            else None
        ),
        "result": (
            {
                "rating": result.rating,
                "crust": result.crust,
                "crumb": result.crumb,
                "taste": result.taste,
                "rise": result.rise,
                "next_time": result.next_time,
            }
            if result
            else None
        ),
    }


# --- Recipes ------------------------------------------------------------------


@tool(
    "list_recipes",
    "List recipes",
    "Every recipe in the notebook, with the version_id of its newest "
    "version (what plan_timing and plan_bake take) and whether it is a rye "
    "or a wheat dough.",
)
def list_recipes(ctx: ViewContext, args: dict) -> dict:
    out = []
    for recipe in recipe_service.list_recipes(ctx.session):
        latest = recipe.latest_version
        out.append(
            {
                "recipe_id": recipe.id,
                "name": recipe.name,
                "category": recipe.category.value,
                "source": recipe.source,
                "versions": len(recipe.versions),
                "latest_version": latest.version if latest else None,
                "version_id": latest.id if latest else None,
                "dough": hint_service.dough_of(latest) if latest else None,
                "stages": len(latest.stages) if latest else 0,
            }
        )
    return {"recipes": out}


@tool(
    "get_recipe",
    "Read a recipe",
    "A recipe version: its ingredients as baker's percentages, scaled to a "
    "batch, and its stages with their times and temperatures. Give flour "
    "(or dough) to scale it; without either, a recipe written as amounts "
    "shows its own batch and one written as percentages shows only those.",
    params={
        "recipe_id": {"type": "integer", "description": "From list_recipes."},
        "version": {
            "type": "integer",
            "description": "Which version (1, 2, ...). Default the newest.",
        },
        "flour": {
            "type": "string",
            "description": "Total flour to scale to, e.g. \"500 g\" or \"4 cups\"; a "
            "bare number is read in the display unit.",
        },
        "dough": {
            "type": "string",
            "description": "Total dough weight to scale to instead, e.g. \"900 g\".",
        },
    },
    required=("recipe_id",),
)
def get_recipe(ctx: ViewContext, args: dict) -> dict:
    recipe_id = _int(args, "recipe_id")
    recipe = recipe_service.get_recipe(ctx.session, recipe_id)
    if recipe is None:
        raise ToolError(f"There is no recipe {recipe_id}. list_recipes says which there are.")
    number = _int(args, "version")
    version = (
        recipe_service.get_version(ctx.session, recipe.id, number)
        if number is not None
        else recipe.latest_version
    )
    if version is None:
        raise ToolError(f"{recipe.name} has no version {number}.")

    scaled = None
    try:
        if flour := _str(args, "flour"):
            scaled = scaling.scale_to_flour(
                version.ingredients,
                f.opt_total_weight(flour, ctx.weight_unit, field="flour", flour=True),
            )
        elif dough := _str(args, "dough"):
            scaled = scaling.scale_to_dough_weight(
                version.ingredients,
                f.opt_total_weight(dough, ctx.weight_unit, field="dough"),
            )
        elif version.batch_flour_g:
            scaled = scaling.scale_to_flour(version.ingredients, version.batch_flour_g)
    except ValueError as exc:
        raise ToolError(str(exc)) from None

    lines = []
    for index, one in enumerate(version.ingredients):
        line = {
            "name": one.name,
            "role": one.role.value,
            "baker_pct": round(one.baker_pct, 1),
            "notes": one.notes,
        }
        if scaled is not None:
            grams = scaled.ingredients[index].grams
            line["amount"] = _weight(ctx, grams, one.name, one.role)
            line["grams"] = round(grams, 1)
        lines.append(line)
    return {
        "recipe_id": recipe.id,
        "name": recipe.name,
        "version": version.version,
        "version_id": version.id,
        "versions": [one.version for one in recipe.versions],
        "dough": hint_service.dough_of(version),
        "source": recipe.source,
        "notes": version.notes,
        "batch": (
            {
                "total_flour": measures.measure_total(
                    scaled.total_flour_g, ctx.weight_unit, flour=True
                ).text,
                "total_dough": measures.measure_total(
                    scaled.total_dough_g, ctx.weight_unit
                ).text,
                "hydration_pct": (
                    round(scaled.hydration_pct) if scaled.hydration_pct is not None else None
                ),
                "warnings": scaled.warnings,
            }
            if scaled
            else None
        ),
        "ingredients": lines,
        "stages": [
            {
                "name": stage.name,
                "minutes": stage.duration_min,
                "temp": _temp(ctx, stage.temp_c),
                "notes": stage.notes,
            }
            for stage in version.stages
        ],
    }


# --- Planning -----------------------------------------------------------------

_PLAN_PARAMS: dict[str, dict[str, Any]] = {
    "version_id": {
        "type": "integer",
        "description": "The recipe version to bake, from list_recipes or get_recipe.",
    },
    "jar_id": {
        "type": "integer",
        "description": "The jar the levain is built from, so its own speed is used.",
    },
    "ready_by": {
        "type": "string",
        "description": "Plan backwards: when the loaf should be cool and done, "
        "kitchen time YYYY-MM-DDTHH:MM.",
    },
    "start_at": {
        "type": "string",
        "description": "Plan forwards from this kitchen time instead. Default now.",
    },
    "flour": {
        "type": "string",
        "description": "Total flour for the loaf, e.g. \"500 g\". Default the recipe's batch.",
    },
    "levain_ratio": {
        "type": "number",
        "description": "Levain build as flour per part starter (2 is 1:2:2).",
    },
    "levain_temp": {
        "type": "number",
        "description": "Where the levain will rise, in the display temperature unit.",
    },
    "method": {
        "type": "string",
        "enum": [one.value for one in BakeMethod],
        "description": "How it is baked; decides the preheat.",
    },
    "program_id": {
        "type": "integer",
        "description": "A bread-maker program, for a machine loaf.",
    },
    "levain_built_at": {
        "type": "string",
        "description": "The levain is already built: when (kitchen time, or \"now\").",
    },
}


def _plan(ctx: ViewContext, args: dict):
    """The planner's own reading of the inputs and the plan it builds.

    The arguments are put into the same mapping the /plan page reads its
    query string from, and go through the page's own `_read_inputs`, so a
    plan here and a plan on the page cannot differ.
    """
    from app.routes.plan import _read_inputs

    version = _version(ctx, _int(args, "version_id"))
    jar = _jar(ctx, _int(args, "jar_id")) if args.get("jar_id") is not None else None
    ready_by = _moment(ctx, args, "ready_by")
    start_at = _moment(ctx, args, "start_at")
    if ready_by is not None and start_at is not None:
        raise ToolError("Give ready_by or start_at, not both.")
    built_at = _moment(ctx, args, "levain_built_at")
    if built_at is not None:
        _not_future(ctx, built_at, "levain_built_at")
    method = _str(args, "method")
    if method is not None and method not in {one.value for one in BakeMethod}:
        raise ToolError(f"method must be one of {', '.join(BakeMethod)}.")
    program_id = _int(args, "program_id")
    if program_id is not None and ctx.session.get(EquipmentProgram, program_id) is None:
        raise ToolError(f"There is no bread-maker program {program_id}.")

    params: dict[str, str] = {}

    def put(key: str, value) -> None:
        if value is not None:
            params[key] = value if isinstance(value, str) else f"{value:g}"

    put("jar", str(jar.id) if jar else None)
    put("flour", _str(args, "flour"))
    put("ratio", _num(args, "levain_ratio"))
    put("temp", _num(args, "levain_temp"))
    put("method", method)
    put("program", str(program_id) if program_id is not None else None)
    local = "%Y-%m-%dT%H:%M"
    if ready_by is not None:
        params.update(mode="ready", at=ready_by.astimezone(ctx.tz).strftime(local))
    elif start_at is not None:
        params.update(mode="start", at=start_at.astimezone(ctx.tz).strftime(local))
    if built_at is not None:
        params.update(built="1", built_at=built_at.astimezone(ctx.tz).strftime(local))

    inputs, notes = _read_inputs(ctx, params, version=version)
    if notes:
        raise ToolError(" ".join(notes))
    program = ctx.session.get(EquipmentProgram, inputs.program_id) if inputs.program_id else None
    made, _, workable = bakeplan.build(
        ctx.session,
        version=version,
        jar=jar,
        inputs=inputs,
        now=ctx.now,
        tz=ctx.tz,
        program=program,
    )
    return version, jar, inputs, program, made, workable


def _plan_answer(ctx: ViewContext, version, jar, inputs, made, workable) -> dict:
    lead = settings_store.preheat_lead_min(ctx.session, inputs.method)
    if made.step(followalong.PREHEAT_STEP) is not None:
        lead = None
    baking = made.first_bake
    steps = [one for one in made.steps if one.key not in followalong.NOT_A_STEP]
    jar_plan = (
        plan_service.jar_plan(ctx.session, jar, now=ctx.now, until=ctx.now + timedelta(days=3))
        if jar
        else None
    )
    return {
        "recipe": f"{version.recipe.name} v{version.version}",
        "version_id": version.id,
        "dough": hint_service.dough_of(version),
        "method": inputs.method.value,
        "total_flour": (
            measures.measure_total(inputs.total_flour_g, ctx.weight_unit, flour=True).text
            if inputs.total_flour_g
            else None
        ),
        "levain": _weight(ctx, made.levain_g, "levain", IngredientRole.LEVAIN),
        "levain_peak_h": round(made.levain_peak_h, 1) if made.levain_peak_h else None,
        "starts": _when(ctx, steps[0].start if steps else made.start),
        "ready": _when(ctx, made.end),
        "takes": made.total_label,
        "steps": [
            {
                "name": one.name,
                "start": _when(ctx, one.start),
                "end": _when(ctx, one.end),
                "minutes": round(one.duration_min),
                "hands_on": one.hands_on,
                "must_be_home": one.must_be_home,
                "clashes_with": one.conflict.label if one.conflict else None,
                "note": one.spec.note or one.spec.stage_note,
            }
            for one in steps
        ],
        "preheat_at": (
            _when(ctx, baking.start - timedelta(minutes=lead)) if lead and baking else None
        ),
        "works": made.works,
        "earliest_start_that_works": (
            _when(ctx, workable.start) if workable is not None else None
        ),
        "warnings": list(made.warnings),
        "jar_speed_is_estimate": bool(
            jar_plan is not None and jar_plan.last_cycle is not None and jar_plan.is_estimate
        ),
    }


@tool(
    "plan_timing",
    "Work out a bake's times",
    "When each step of a bake would happen, without writing anything down: "
    "forwards from a start, or backwards from when the loaf should be ready "
    "(when to build the levain, when the oven goes on). Checks the baker's "
    "busy times and says what clashes and the earliest start that works.",
    params=_PLAN_PARAMS,
    required=("version_id",),
)
def plan_timing(ctx: ViewContext, args: dict) -> dict:
    version, jar, inputs, _program, made, workable = _plan(ctx, args)
    return _plan_answer(ctx, version, jar, inputs, made, workable)


@tool(
    "plan_bake",
    "Write a bake plan down",
    "The same plan as plan_timing, written down as a bake with a planned time "
    "on every step, as \"Start this bake\" on the planner does. Its alerts "
    "will ring at those times. Check the times with plan_timing and the "
    "baker first.",
    params=_PLAN_PARAMS,
    required=("version_id",),
    read_only=False,
)
def plan_bake(ctx: ViewContext, args: dict) -> dict:
    version, jar, inputs, program, made, workable = _plan(ctx, args)
    bake = followalong.start_from_plan(
        ctx.session,
        version=version,
        plan=made,
        now=ctx.now,
        jar_id=jar.id if jar else None,
        method=inputs.method,
        equipment_program_id=program.id if program else None,
        crust_setting=version.default_crust,
        loaf_size=version.default_loaf_size,
        oven_temp_c=inputs.bake_temp_c,
        total_flour_g=inputs.total_flour_g,
        levain_built_at=inputs.levain_built_at,
    )
    return {
        "written": True,
        "bake_id": bake.id,
        "plan": _plan_answer(ctx, version, jar, inputs, made, workable),
        "bake_state": _bake_brief(ctx, _bake(ctx, bake.id)),
    }


# --- The proofing box ---------------------------------------------------------


@tool(
    "box_readings",
    "Read the proofing box",
    "The proofing box: its air temperature and humidity now, each probe's "
    "temperature and the jar it stands in, and how far each jar under the "
    "camera has risen since its last feed.",
    params={
        "hours": {
            "type": "integer",
            "description": "How far back to read rise and temperature. Default 6, at most 48.",
            "minimum": 1,
            "maximum": 48,
        }
    },
)
def box_readings(ctx: ViewContext, args: dict) -> dict:
    hours = max(1, min(48, _int(args, "hours") or 6))
    since = ctx.now - timedelta(hours=hours)
    air = box_live.air(ctx.now)
    humidity = box_live.humidity(ctx.now)
    probes = []
    jars_by_id = {jar.id: jar for jar in jar_service.list_jars(ctx.session)}
    for probe in box_service.probes(ctx.session):
        sample = box_live.probe(probe.rom, ctx.now)
        probes.append(
            {
                "probe": probe.label or probe.rom,
                "jar": jars_by_id[probe.jar_id].name if probe.jar_id in jars_by_id else None,
                "temp": _temp(ctx, probe.corrected(sample.value)) if sample else None,
            }
        )
    jars = []
    for jar in jars_by_id.values():
        rise = box_service.rise_series(ctx.session, jar, since)
        temps = box_service.temperature_series(ctx.session, jar, since)
        if not rise and not temps:
            continue
        top = max(rise, key=lambda one: one.rise_pct) if rise else None
        jars.append(
            {
                "jar_id": jar.id,
                "jar": jar.name,
                "rise_now_pct": round(rise[-1].rise_pct) if rise else None,
                "rise_read": _when(ctx, rise[-1].at) if rise else None,
                "highest_rise_pct": round(top.rise_pct) if top else None,
                "highest_at": _when(ctx, top.at) if top else None,
                "temp_now": _temp(ctx, temps[-1].celsius) if temps else None,
            }
        )
    return {
        "reporting": air is not None or bool(probes),
        "air": _temp(ctx, air.value) if air else None,
        "humidity_pct": round(humidity.value) if humidity else None,
        "probes": probes,
        "jars": jars,
    }


# --- Hints --------------------------------------------------------------------


@tool(
    "hints_for_step",
    "Tips for a bake step",
    "The notebook's own tips for one step of a bake (the ones the bake page "
    "shows beside it), fitted to the method and to the dough: a rye gets "
    "rye's tips and never the folding, shaping or poke-test ones. Default "
    "the step the bake is on.",
    params={
        "bake_id": {"type": "integer", "description": "The bake."},
        "step_id": {"type": "integer", "description": "One of its steps. Default the current one."},
    },
    required=("bake_id",),
)
def hints_for_step(ctx: ViewContext, args: dict) -> dict:
    bake = _bake(ctx, _int(args, "bake_id"))
    step_id = _int(args, "step_id")
    log_row = _step(bake, step_id) if step_id is not None else _now_view(ctx, bake).current
    if log_row is None:
        return {"bake_id": bake.id, "step": None, "hints": []}
    book = hint_service.HintBook(ctx.session)
    return {
        "bake_id": bake.id,
        "step_id": log_row.id,
        "step": log_row.name,
        "dough": hint_service.dough_of(bake.version),
        "hints": [
            {"hint_id": one.id, "text": one.text, "more": one.more}
            for one in book.step(log_row, bake)
        ],
    }


# --- Now ----------------------------------------------------------------------


@tool(
    "whats_happening",
    "What is happening now",
    "Start here. The time in the kitchen and the units the baker reads, every "
    "bake under way or planned with the step it is on and what comes next, "
    "the alerts showing now, and each jar's state and next feed.",
)
def whats_happening(ctx: ViewContext, args: dict) -> dict:
    local = ctx.now.astimezone(ctx.tz)
    return {
        "now": f"{local:%a %d %b %Y %H:%M}",
        "now_iso": local.isoformat(timespec="minutes"),
        "time_zone": str(ctx.tz),
        "units": _units(ctx),
        "bakes": [
            _bake_brief(ctx, bake_service.get_bake(ctx.session, bake.id))
            for bake in followalong.live_bakes(ctx.session)
        ],
        "alerts": [_alert(ctx, one) for one in alert_service.showing(ctx.session, ctx.now)],
        "jars": [_jar_brief(ctx, card) for card in jar_service.dashboard(ctx.session, ctx.now)],
    }


def _alert(ctx: ViewContext, alert: Alert) -> dict:
    return {
        "alert_id": alert.id,
        "what": alert_service.headline(alert, ctx.temp_unit),
        "kind": alert.kind.value,
        "due": _when(ctx, alert.due_at),
        "jar_id": alert.jar_id,
        "bake_id": alert.stage_log.bake_id if alert.stage_log else None,
        "step_id": alert.stage_log_id,
    }


# --- Writing: jars ------------------------------------------------------------


@tool(
    "log_feeding",
    "Log a feeding",
    "Write down that a jar was fed, as the Fed-it form does: it settles the "
    "jar's feed alert and keeps the usual feed times unless told to shift "
    "them. Amounts may be written out (\"50 g\", \"1/4 cup\"); a bare number "
    "is read in the display unit. Marked \"by assistant\" in the notebook.",
    params={
        "jar_id": {"type": "integer", "description": "From list_jars."},
        "starter": {"type": "string", "description": "Starter kept, e.g. \"20 g\"."},
        "flour": {"type": "string", "description": "Flour added, e.g. \"40 g\"."},
        "water": {"type": "string", "description": "Water added, e.g. \"40 g\"."},
        "flour_type": {"type": "string", "description": "Which flour, if not the jar's usual."},
        "water_temp": {"type": "number", "description": "Water temperature, display unit."},
        "room_temp": {"type": "number", "description": "Room temperature, display unit."},
        "fed_at": {
            "type": "string",
            "description": "When, kitchen time YYYY-MM-DDTHH:MM. Default now.",
        },
        "notes": {"type": "string", "description": "Anything worth keeping."},
        "schedule": {
            "type": "string",
            "enum": ["keep", "shift"],
            "description": "For a feed off its planned time: keep the usual times "
            "(default) or shift the schedule to this feed.",
        },
        "request_id": {
            "type": "string",
            "description": "Any unique text for this one feed. Sending the same "
            "call again with it logs nothing twice.",
            "maxLength": 64,
        },
    },
    required=("jar_id", "starter", "flour", "water"),
    read_only=False,
    idempotent=False,
)
def log_feeding(ctx: ViewContext, args: dict) -> dict:
    jar = _jar(ctx, _int(args, "jar_id"))
    flour_type = _str(args, "flour_type")
    flour_name = flour_type or jar.flour_type or "flour"
    try:
        starter = f.req_weight(
            _str(args, "starter"), ctx.weight_unit,
            field="starter", name="starter", role=IngredientRole.LEVAIN,
        )
        flour = f.req_weight(
            _str(args, "flour"), ctx.weight_unit,
            field="flour", name=flour_name, role=IngredientRole.FLOUR,
        )
        water = f.req_weight(
            _str(args, "water"), ctx.weight_unit,
            field="water", name="water", role=IngredientRole.WATER,
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    for label, value in (("starter", starter), ("flour", flour), ("water", water)):
        if value < 0:
            raise ToolError(f"{label} cannot be negative.")
    when = _not_future(ctx, _moment(ctx, args, "fed_at") or ctx.now, "fed_at")
    schedule = _str(args, "schedule") or "keep"
    if schedule not in ("keep", "shift"):
        raise ToolError("schedule must be keep or shift.")
    key = _str(args, "request_id")
    key = f"assistant:{key}"[:64] if key else None

    if key is not None:
        saved = ctx.session.scalar(select(Feeding).where(Feeding.idempotency_key == key))
        if saved is not None:
            if saved.jar_id != jar.id:
                raise ToolError("That request_id was already used for another jar.")
            return {"logged": False, "already_logged": True, **_feeding(ctx, saved, jar)}

    # The same steps as the Fed-it form (routes/jars.py), in its order.
    water_id = getattr(supplies.water_for(ctx.session, jar.id), "id", None)
    late = plan_service.feed_against_plan(ctx.session, jar, fed_at=when, now=ctx.now)
    if late is not None and late.is_off_plan:
        if schedule == "shift":
            plan_service.shift_schedule(ctx.session, jar, late=late)
        else:
            plan_service.keep_usual_times(ctx.session, jar, late=late)
    fields: dict[str, Any] = dict(
        fed_at=when,
        starter_g=starter,
        flour_g=flour,
        water_g=water,
        flour_type=flour_type,
        water_temp_c=temp_to_celsius(_num(args, "water_temp"), ctx.temp_unit),
        ambient_temp_c=temp_to_celsius(_num(args, "room_temp"), ctx.temp_unit),
        notes=_str(args, "notes"),
        water_ingredient_id=water_id,
        source=ASSISTANT,
    )
    if key is not None:
        fields["idempotency_key"] = key
    try:
        feeding = jar_service.log_feeding(ctx.session, jar, **fields)
    except IntegrityError:
        raise ToolError("That request_id was already used.") from None
    alert_service.reconcile(ctx.session, ctx.now)
    card = jar_service.jar_card(ctx.session, jar, ctx.now)
    return {
        "logged": True,
        **_feeding(ctx, feeding, jar),
        "off_plan": bool(late is not None and late.is_off_plan),
        "schedule": schedule if late is not None and late.is_off_plan else None,
        "next_feed_due": _when(ctx, card.status.next_due_at),
    }


# --- Writing: bakes -----------------------------------------------------------


@tool(
    "start_step",
    "Start a bake step",
    "Tick a step of a bake started, as its Start button does (which also "
    "starts a planned bake). Default the next step not yet begun. Give at "
    "for a step that began a little while ago.",
    params={
        "bake_id": {"type": "integer"},
        "step_id": {"type": "integer", "description": "Default the next step not yet begun."},
        "at": {"type": "string", "description": "When it began, kitchen time. Default now."},
    },
    required=("bake_id",),
    read_only=False,
    idempotent=True,
)
def start_step(ctx: ViewContext, args: dict) -> dict:
    bake = _bake(ctx, _int(args, "bake_id"))
    step_id = _int(args, "step_id")
    log_row = (
        _step(bake, step_id)
        if step_id is not None
        else next((one for one in bake.stage_logs if one.actual_start is None), None)
    )
    if log_row is None:
        raise ToolError(f"Every step of bake {bake.id} has been started.")
    if log_row.is_done:
        raise ToolError(
            f"{log_row.name} is already done. Undo it on the bake page to start it again."
        )
    if log_row.is_running:
        return {"step_started": False, "already_running": True, "step": _step_full(ctx, bake, log_row)}
    when = _not_future(ctx, _moment(ctx, args, "at") or ctx.now, "at")
    bake_service.start_stage(ctx.session, bake, log_row, when, source=ASSISTANT)
    alert_service.acknowledge_for_stage(ctx.session, log_row.id, ctx.now)
    return {
        "step_started": True,
        "step": _step_full(ctx, bake, log_row),
        "bake_state": _bake_brief(ctx, bake),
    }


@tool(
    "finish_step",
    "Finish a bake step",
    "Tick a step of a bake done, as its Done button does. Default the step "
    "that is running. After a levain rise, ask the baker whether it was at "
    "its peak and record it with answer_peak.",
    params={
        "bake_id": {"type": "integer"},
        "step_id": {"type": "integer", "description": "Default the running step."},
        "at": {"type": "string", "description": "When it finished, kitchen time. Default now."},
    },
    required=("bake_id",),
    read_only=False,
    idempotent=True,
)
def finish_step(ctx: ViewContext, args: dict) -> dict:
    bake = _bake(ctx, _int(args, "bake_id"))
    step_id = _int(args, "step_id")
    log_row = (
        _step(bake, step_id)
        if step_id is not None
        else next((one for one in bake.stage_logs if one.is_running), None)
    )
    if log_row is None:
        raise ToolError(f"No step of bake {bake.id} is running. Give step_id.")
    if log_row.is_done:
        return {"step_finished": False, "already_done": True, "step": _step_full(ctx, bake, log_row)}
    when = _not_future(ctx, _moment(ctx, args, "at") or ctx.now, "at")
    if log_row.actual_start is not None and when < log_row.actual_start:
        raise ToolError(f"{log_row.name} cannot finish before it started.")
    bake_service.end_stage(ctx.session, bake, log_row, when, source=ASSISTANT)
    alert_service.acknowledge_for_stage(ctx.session, log_row.id, ctx.now)
    return {
        "step_finished": True,
        "step": _step_full(ctx, bake, log_row),
        "ask_was_levain_at_peak": followalong.peak_to_ask(bake) is log_row,
        "bake_state": _bake_brief(ctx, bake),
    }


@tool(
    "answer_peak",
    "Say whether the levain was at its peak",
    "After a levain rise has finished: was it at its peak when it was used? "
    "This is how the notebook learns how fast the jar really is, so ask the "
    "baker rather than guessing.",
    params={
        "bake_id": {"type": "integer"},
        "at_peak": {"type": "boolean", "description": "True if it was at its peak."},
        "step_id": {
            "type": "integer",
            "description": "The levain rise. Default the one waiting to be asked about.",
        },
    },
    required=("bake_id", "at_peak"),
    read_only=False,
    idempotent=True,
)
def answer_peak(ctx: ViewContext, args: dict) -> dict:
    bake = _bake(ctx, _int(args, "bake_id"))
    at_peak = _bool(args, "at_peak")
    step_id = _int(args, "step_id")
    if step_id is not None:
        log_row = _step(bake, step_id)
        if log_row.step_key != followalong.LEVAIN_STEP or not log_row.is_done:
            raise ToolError(f"{log_row.name} is not a finished levain rise.")
    else:
        log_row = followalong.peak_to_ask(bake)
        if log_row is None:
            raise ToolError(f"Bake {bake.id} has no finished levain rise waiting to be asked about.")
    followalong.answer_peak(ctx.session, log_row, at_peak=bool(at_peak), source=ASSISTANT)
    return {"recorded": True, "step": _step_full(ctx, bake, log_row)}


@tool(
    "replan_bake",
    "Re-plan the rest of a bake from now",
    "Move every step not yet done so the rest of the day runs on from now, "
    "as \"Re-plan from now\" does. What already happened is never touched. "
    "Use when the bake has drifted behind or ahead.",
    params={"bake_id": {"type": "integer"}},
    required=("bake_id",),
    read_only=False,
)
def replan_bake(ctx: ViewContext, args: dict) -> dict:
    bake = _bake(ctx, _int(args, "bake_id"))
    if bake.status not in (BakeStatus.PLANNED, BakeStatus.IN_PROGRESS):
        raise ToolError(f"Bake {bake.id} is {bake.status.value}; there is nothing left to move.")
    moved = followalong.replan(ctx.session, bake, now=ctx.now)
    return {
        "moved": moved,
        "steps": [_step_brief(ctx, one) for one in bake.stage_logs if not one.is_done],
        "bake_state": _bake_brief(ctx, bake),
    }


@tool(
    "add_note",
    "Add a note",
    "Write a note on a jar (as an observation on its timeline, which can also "
    "say the jar is at its peak now) or on a step of a bake (added after "
    "anything already written there). Give jar_id or bake_id, not both. "
    "Marked \"by assistant\".",
    params={
        "text": {"type": "string", "description": "The note.", "maxLength": 2000},
        "jar_id": {"type": "integer", "description": "Note on this jar."},
        "peaked": {
            "type": "boolean",
            "description": "For a jar: it is at its peak right now. The most useful "
            "thing anyone can record about a jar.",
        },
        "bake_id": {"type": "integer", "description": "Note on this bake."},
        "step_id": {
            "type": "integer",
            "description": "Which step of the bake. Default the step it is on.",
        },
    },
    read_only=False,
)
def add_note(ctx: ViewContext, args: dict) -> dict:
    text = _str(args, "text")
    jar_id, bake_id = _int(args, "jar_id"), _int(args, "bake_id")
    if (jar_id is None) == (bake_id is None):
        raise ToolError("Give jar_id or bake_id, one of them.")
    if text is not None and len(text) > 2000:
        raise ToolError("A note is at most 2000 characters.")
    if jar_id is not None:
        peaked = bool(_bool(args, "peaked", False))
        if text is None and not peaked:
            raise ToolError("Give text, or peaked: true.")
        jar = _jar(ctx, jar_id)
        seen = jar_service.log_observation(
            ctx.session, jar, observed_at=ctx.now, notes=text, peaked=peaked, source=ASSISTANT,
        )
        return {
            "noted": True,
            "jar_id": jar.id,
            "observation_id": seen.id,
            "at": _when(ctx, seen.observed_at),
            "peaked": seen.peaked,
        }
    if args.get("peaked") is not None:
        raise ToolError("peaked is for a jar.")
    if text is None:
        raise ToolError("Give the note's text.")
    bake = _bake(ctx, bake_id)
    step_id = _int(args, "step_id")
    log_row = _step(bake, step_id) if step_id is not None else _now_view(ctx, bake).current
    if log_row is None:
        raise ToolError(f"Bake {bake.id} has no step to note against. Give step_id.")
    # Added after what is there, never over it: a step's notes start as what
    # the recipe says the step asks for.
    joined = f"{log_row.notes}\n{text}" if log_row.notes else text
    bake_service.annotate_stage(ctx.session, log_row, joined, source=ASSISTANT)
    return {"noted": True, "bake_id": bake.id, "step": _step_full(ctx, bake, log_row)}


# --- Writing: alerts ----------------------------------------------------------


def _alert_row(ctx: ViewContext, alert_id: int | None) -> Alert:
    alert = ctx.session.get(Alert, alert_id) if alert_id is not None else None
    if alert is None:
        raise ToolError(f"There is no alert {alert_id}. whats_happening lists those showing.")
    return alert


@tool(
    "snooze_alert",
    "Snooze an alert",
    "Hide an alert for a while without saying it was dealt with, as the "
    "banner's Snooze does. It shows again when the time is up.",
    params={
        "alert_id": {"type": "integer", "description": "From whats_happening."},
        "minutes": {
            "type": "integer",
            "description": "How long. At most a day.",
            "minimum": 1,
            "maximum": MAX_SNOOZE_MIN,
        },
    },
    required=("alert_id", "minutes"),
    read_only=False,
    idempotent=True,
)
def snooze_alert(ctx: ViewContext, args: dict) -> dict:
    alert = _alert_row(ctx, _int(args, "alert_id"))
    minutes = _int(args, "minutes")
    if minutes is None or not 1 <= minutes <= MAX_SNOOZE_MIN:
        raise ToolError(f"minutes must be between 1 and {MAX_SNOOZE_MIN}.")
    alert_service.snooze(ctx.session, alert, ctx.now, minutes)
    return {
        "snoozed": True,
        "alert_id": alert.id,
        "what": alert_service.headline(alert, ctx.temp_unit),
        "until": _when(ctx, alert.snoozed_until),
    }


@tool(
    "dismiss_alert",
    "Dismiss an alert",
    "Say an alert has been dealt with, as the banner's Got it does. Feeding "
    "a jar or ticking a step already settles its own alert; this is for the "
    "rest.",
    params={"alert_id": {"type": "integer", "description": "From whats_happening."}},
    required=("alert_id",),
    read_only=False,
    idempotent=True,
)
def dismiss_alert(ctx: ViewContext, args: dict) -> dict:
    alert = _alert_row(ctx, _int(args, "alert_id"))
    alert_service.acknowledge(ctx.session, alert, ctx.now)
    return {
        "dismissed": True,
        "alert_id": alert.id,
        "what": alert_service.headline(alert, ctx.temp_unit),
    }


# "Start here" is the first thing an assistant sees in the list.
_first = REGISTRY.pop("whats_happening")
_rest = dict(REGISTRY)
REGISTRY.clear()
REGISTRY.update({_first.name: _first, **_rest})
del _first, _rest
