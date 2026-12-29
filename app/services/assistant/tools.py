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
  anything. A wrong entry can be corrected (the edit_* tools), each
  through the same checks as the page's own form; a recipe edit is a new
  version, never an overwrite.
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
from app.data import cheese as cheese_words
from app.models.alert import Alert
from app.models.bake import Bake, BakeStageLog
from app.models.base import utcnow
from app.models.brew import Brew
from app.models.cheese import Cheese
from app.models.enums import (
    BakeMethod,
    BakeStatus,
    IngredientRole,
    JarOrigin,
    JarState,
    RecipeCategory,
)
from app.models.feeding import SOURCE_ASSISTANT, Feeding
from app.models.jar import Jar
from app.models.recipe import EquipmentProgram, RecipeVersion
from app.routes import forms as f
from app.routes.deps import ViewContext
from app.services import alerts as alert_service
from app.services import bakeplan
from app.services import bakes as bake_service
from app.services import box as box_service
from app.services import cheese as cheese_service
from app.services import derived, followalong, kvas, measures, scaling, settings_store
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
        volume_unit=settings_store.volume_unit(session),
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
        "liquids": measures.VOLUME_LABELS[ctx.volume_unit],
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
        **_sample(ctx, log_row),
    }


def _sample(ctx: ViewContext, log_row: BakeStageLog) -> dict:
    """What the step's sample tube says, where the step waits for one."""
    if not log_row.rise_pct:
        return {}
    from app.services import tubes

    out: dict = {"done_at_sample_rise_pct": log_row.rise_pct}
    sample = tubes.sample_for(ctx.session, log_row)
    if sample is not None:
        rise = tubes.rise_of(ctx.session, sample, log_row.rise_pct, ctx.now)
        out["sample"] = {
            "in_the_box": sample.is_open,
            "risen_pct": rise.now_pct,
            "highest_pct": rise.high_pct,
            "read_at": _when(ctx, rise.last_at),
            "reached_at": _when(ctx, rise.ready_at),
        }
    return out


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
    "the kvas brews, cheeses and kefirs and how they are doing, the alerts showing now, and each "
    "jar's state and next feed.",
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
        "brews": [_brew_brief(ctx, brew) for brew in kvas.live_brews(ctx.session)],
        "cheeses": [_cheese_brief(ctx, one) for one in cheese_service.live_cheeses(ctx.session)],
        "alerts": [_alert(ctx, one) for one in alert_service.showing(ctx.session, ctx.now)],
        "jars": [_jar_brief(ctx, card) for card in jar_service.dashboard(ctx.session, ctx.now)],
    }


@tool(
    "get_brew",
    "Read one kvas brew",
    "One brew of kvas in full: what it is made to, how it is doing, every "
    "step with its planned time and what really happened, what was tasted, "
    "felt and measured on the way, and the result.",
    params={"brew_id": {"type": "integer", "description": "From whats_happening."}},
    required=("brew_id",),
)
def get_brew(ctx: ViewContext, args: dict) -> dict:
    brew = kvas.get_brew(ctx.session, _int(args, "brew_id"))
    if brew is None:
        raise ToolError("There is no such brew.")
    dry = kvas.drying_of(brew, now=ctx.now)
    return {
        **_brew_brief(ctx, brew),
        "status": brew.status.value,
        "poured_into_brew_id": brew.joined_id,
        "started_with": brew.culture_label,
        "sourness_wanted": brew.sourness_label,
        "kept_at": _temp(ctx, brew.temp_c),
        "drying": {
            "fresh_bread_g": round(dry.bread_g),
            "about_now_g": round(dry.now_g),
            "crusts_about_g": round(dry.crusts_g),
            "dry_at": _when(ctx, dry.ready_at),
        } if dry else None,
        "ingredients": [
            {
                "name": line.name,
                "note": line.note or None,
                f"g_per_{ctx.volume_unit}": round(line.per_l * measures.litres_in(ctx.volume_unit), 2)
                if line.per_l is not None else None,
                "amount": _weight(ctx, line.grams, line.name, line.role),
            }
            for line in kvas.lines(brew)
        ],
        "steps": _batch_steps(ctx, brew),
        "checks": [
            {
                "at": _when(ctx, one.at),
                "taste": one.taste,
                "bottle_feel": one.feel,
                "bubbles": one.bubbles.value if one.bubbles else None,
                "ph": one.ph,
                "temperature": _temp(ctx, one.temp_c),
                "vessel_weight_g": one.weight_g,
                "mould": one.mould,
            }
            for one in brew.checks
        ],
        "result": {
            "rating": brew.rating, "taste": brew.taste, "fizz": brew.fizz, "next_time": brew.next_time,
        } if brew.rating or brew.taste or brew.fizz or brew.next_time else None,
    }


def _brew_brief(ctx: ViewContext, brew: Brew) -> dict:
    state = kvas.state_of(ctx.session, brew, now=ctx.now)
    view = followalong.now_view(brew, now=ctx.now)
    return {
        "brew_id": brew.id,
        "made_from": brew.style_label,
        "volume": measures.volume_text(brew.volume_l, ctx.volume_unit),
        "state": state.label,
        "advice": state.todo or None,
        "on_now": view.running.name if view.running else None,
        "ready_at": _when(ctx, state.ready_at),
        "next": view.next_up.name if view.next_up and brew.joined is None else None,
        "alcohol_percent_estimate": round(state.sugar.abv, 1) if state.sugar else None,
    }


def _batch_steps(ctx: ViewContext, batch) -> list[dict]:
    return [
        {
            "name": step.name,
            "planned_start": _when(ctx, step.planned_start),
            "planned_minutes": step.planned_min,
            "started": _when(ctx, step.actual_start),
            "finished": _when(ctx, step.actual_end),
            "notes": step.notes,
        }
        for step in batch.stage_logs
    ]


@tool(
    "get_cheese",
    "Read one cheese or kefir",
    "One batch of fresh cheese or kefir in full: the milk and what sets it, how it "
    "is doing, every step with its planned time and what really happened, "
    "what was seen, tasted and measured, the drained curd, its yield and the "
    "salt for it, how long it keeps, and the result.",
    params={"cheese_id": {"type": "integer", "description": "From whats_happening."}},
    required=("cheese_id",),
)
def get_cheese(ctx: ViewContext, args: dict) -> dict:
    cheese = cheese_service.get_cheese(ctx.session, _int(args, "cheese_id"))
    if cheese is None:
        raise ToolError("There is no such cheese.")
    made = cheese_service.yield_of(cheese)
    return {
        **_cheese_brief(ctx, cheese),
        "status": cheese.status.value,
        "coagulant": cheese.coagulant_label,
        "recipe": f"{cheese.recipe_version.recipe.name}, {cheese.recipe_version.label}" if cheese.recipe_version else None,
        "kept_at": _temp(ctx, cheese.temp_c),
        "curd_warmed_to": _temp(ctx, cheese.warm_c),
        "cooled_in_whey_minutes": cheese.cool_min,
        "pressed": cheese.pressed,
        "herbs_and_garlic": cheese.flavour,
        "ingredients": [
            {
                "name": line.name,
                "note": line.note or None,
                "amount": measures.volume_text(line.litres, ctx.volume_unit) if line.litres
                else line.count or (
                    _weight(ctx, line.grams, line.name, line.role) if line.grams else "once the curd is weighed"
                ),
            }
            for line in cheese_service.lines(cheese)
        ],
        "drained_curd_g": round(made.curd_g) if made else None,
        "yield_percent_of_milk": round(made.percent, 1) if made else None,
        "whey": measures.volume_text(cheese.whey_l, ctx.volume_unit) or None,
        "keeps_until": _when(ctx, cheese_service.keeps_until(cheese)),
        "steps": _batch_steps(ctx, cheese),
        "checks": [
            {
                "at": _when(ctx, one.at),
                "look": cheese_service.looks(cheese)[one.look] if one.look else None,
                "taste": cheese_words.TASTES[one.taste] if one.taste else None,
                "ph": one.ph,
                "temperature": _temp(ctx, one.temp_c),
                "spoiled": one.spoiled,
            }
            for one in cheese.checks
        ],
        "result": {
            "rating": cheese.rating, "taste": cheese.taste, "texture": cheese.texture,
            "next_time": cheese.next_time,
        } if cheese.rating or cheese.taste or cheese.texture or cheese.next_time else None,
    }


def _cheese_brief(ctx: ViewContext, cheese: Cheese) -> dict:
    state = cheese_service.state_of(ctx.session, cheese, now=ctx.now)
    view = followalong.now_view(cheese, now=ctx.now)
    return {
        "cheese_id": cheese.id,
        "making": cheese.kind,
        "name": cheese.label,
        "milk": f"{measures.volume_text(cheese.litres, ctx.volume_unit)} of {cheese.milk_label.lower()}",
        "state": state.label,
        "advice": state.todo or None,
        "on_now": view.running.name if view.running else None,
        "ready_at": _when(ctx, state.ready_at),
        "next": view.next_up.name if view.next_up else None,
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
        "brew_id": alert.brew_step.brew_id if alert.brew_step else None,
        "cheese_id": alert.cheese_step.cheese_id if alert.cheese_step else None,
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


# --- Writing: corrections ------------------------------------------------------
#
# Each edit tool changes what one of the notebook's own edit forms changes,
# through the same services and the same checks, or (for a feed or a jar
# note, which have no form) what the tool that wrote it could have written.
# Only the fields given change. Nothing is deleted; a recipe edit is a new
# version, as the recipe form makes. Each answers what changed, from and to.


def _has(args: dict, key: str) -> bool:
    return key in args and args[key] is not None


def _change(changed: dict, label: str, before: Any, after: Any) -> None:
    if before != after:
        changed[label] = {"from": before, "to": after}


def _clock_of(ctx: ViewContext, moment: datetime | None) -> str | None:
    return None if moment is None else f"{moment.astimezone(ctx.tz):%a %d %b %H:%M}"


def _clearable_moment(ctx: ViewContext, args: dict, key: str) -> tuple[bool, datetime | None]:
    """(given, value) for a time that may be set or, with "none", cleared."""
    if not _has(args, key):
        return False, None
    raw = _str(args, key)
    if raw is None or raw.lower() == "none":
        return True, None
    return True, _not_future(ctx, _moment(ctx, args, key), key)


@tool(
    "edit_feeding",
    "Correct a feeding",
    "Put right a feed that was written down wrong: its time, amounts, flour, "
    "temperatures or notes. Only the fields given change; give flour_type or "
    "notes as \"\" to clear them. The feed keeps how it was first written "
    "(weighed, typed, by assistant) and is marked \"edited by assistant\". "
    "feeding_id is in get_jar's timeline.",
    params={
        "feeding_id": {"type": "integer", "description": "From get_jar's timeline."},
        "fed_at": {"type": "string", "description": "When, kitchen time YYYY-MM-DDTHH:MM."},
        "starter": {"type": "string", "description": "Starter kept, e.g. \"20 g\"."},
        "flour": {"type": "string", "description": "Flour added, e.g. \"40 g\"."},
        "water": {"type": "string", "description": "Water added, e.g. \"40 g\"."},
        "flour_type": {"type": "string", "description": "Which flour, e.g. \"whole rye\"."},
        "water_temp": {"type": "number", "description": "Water temperature, display unit."},
        "room_temp": {"type": "number", "description": "Room temperature, display unit."},
        "notes": {"type": "string", "description": "Replaces the feed's notes."},
    },
    required=("feeding_id",),
    read_only=False,
    idempotent=True,
)
def edit_feeding(ctx: ViewContext, args: dict) -> dict:
    feeding = ctx.session.get(Feeding, _int(args, "feeding_id"))
    if feeding is None:
        raise ToolError(f"There is no feeding {args.get('feeding_id')}. get_jar lists a jar's feeds.")
    jar = feeding.jar
    if not any(_has(args, key) for key in args if key != "feeding_id"):
        raise ToolError("Say what to change: fed_at, starter, flour, water, flour_type, temperatures or notes.")
    before = _feeding(ctx, feeding, jar)
    changes: dict[str, Any] = {}
    flour_type = (_str(args, "flour_type") if _has(args, "flour_type") else feeding.flour_type)
    flour_name = flour_type or jar.flour_type or "flour"
    weights = {
        "starter": ("starter_g", "starter", IngredientRole.LEVAIN),
        "flour": ("flour_g", flour_name, IngredientRole.FLOUR),
        "water": ("water_g", "water", IngredientRole.WATER),
    }
    for key, (column, name, role) in weights.items():
        if not _has(args, key):
            continue
        try:
            grams = f.req_weight(_str(args, key), ctx.weight_unit, field=key, name=name, role=role)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        if grams < 0:
            raise ToolError(f"{key} cannot be negative.")
        changes[column] = grams
    if _has(args, "flour_type"):
        changes["flour_type"] = flour_type
    if _has(args, "notes"):
        changes["notes"] = _str(args, "notes")
    if _has(args, "water_temp"):
        changes["water_temp_c"] = temp_to_celsius(_num(args, "water_temp"), ctx.temp_unit)
    if _has(args, "room_temp"):
        changes["ambient_temp_c"] = temp_to_celsius(_num(args, "room_temp"), ctx.temp_unit)
    if _has(args, "fed_at"):
        changes["fed_at"] = _not_future(ctx, _moment(ctx, args, "fed_at"), "fed_at")
    jar_service.update_feeding(ctx.session, feeding, edited_by=ASSISTANT, now=ctx.now, **changes)
    alert_service.reconcile(ctx.session, ctx.now)
    after = _feeding(ctx, feeding, jar)
    changed: dict[str, Any] = {}
    for key in ("fed", "starter", "flour", "water", "flour_type", "water_temp", "room_temp", "notes"):
        _change(changed, key, before[key], after[key])
    return {"edited": True, "jar_id": jar.id, "jar": jar.name, "changed": changed, **after}


@tool(
    "edit_note",
    "Correct a note on a jar",
    "Change a note (observation) on a jar's timeline: its text, or whether it "
    "said the jar was at its peak. Only the fields given change. Marked "
    "\"edited by assistant\". observation_id is in get_jar's timeline.",
    params={
        "observation_id": {"type": "integer", "description": "From get_jar's timeline."},
        "text": {"type": "string", "description": "The note's new text.", "maxLength": 2000},
        "peaked": {"type": "boolean", "description": "Whether the jar was at its peak then."},
    },
    required=("observation_id",),
    read_only=False,
    idempotent=True,
)
def edit_note(ctx: ViewContext, args: dict) -> dict:
    from app.models.observation import Observation

    seen = ctx.session.get(Observation, _int(args, "observation_id"))
    if seen is None:
        raise ToolError(f"There is no note {args.get('observation_id')}. get_jar lists a jar's notes.")
    if not (_has(args, "text") or _has(args, "peaked")):
        raise ToolError("Give text or peaked.")
    text = _str(args, "text") if _has(args, "text") else seen.notes
    if text is not None and len(text) > 2000:
        raise ToolError("A note is at most 2000 characters.")
    peaked = bool(_bool(args, "peaked")) if _has(args, "peaked") else seen.peaked
    changed: dict[str, Any] = {}
    _change(changed, "text", seen.notes, text)
    _change(changed, "peaked", seen.peaked, peaked)
    jar_service.update_observation(
        ctx.session, seen, edited_by=ASSISTANT, now=ctx.now, notes=text, peaked=peaked,
    )
    return {
        "edited": True,
        "jar_id": seen.jar_id,
        "jar": seen.jar.name,
        "observation_id": seen.id,
        "changed": changed,
    }


@tool(
    "edit_step",
    "Correct a bake step",
    "Put right when a step of a bake started or finished (a tap made late, "
    "or on the wrong step), or replace its notes. Give started_at or "
    "finished_at as \"none\" to clear it. Only the fields given change. "
    "Marked \"by assistant\" on the bake page.",
    params={
        "bake_id": {"type": "integer"},
        "step_id": {"type": "integer", "description": "From get_bake."},
        "started_at": {"type": "string", "description": "Kitchen time, or \"none\"."},
        "finished_at": {"type": "string", "description": "Kitchen time, or \"none\"."},
        "notes": {"type": "string", "description": "Replaces the step's notes.", "maxLength": 2000},
    },
    required=("bake_id", "step_id"),
    read_only=False,
    idempotent=True,
)
def edit_step(ctx: ViewContext, args: dict) -> dict:
    bake = _bake(ctx, _int(args, "bake_id"))
    log_row = _step(bake, _int(args, "step_id"))
    given_start, start = _clearable_moment(ctx, args, "started_at")
    given_end, end = _clearable_moment(ctx, args, "finished_at")
    if not (given_start or given_end or _has(args, "notes")):
        raise ToolError("Give started_at, finished_at or notes.")
    changed: dict[str, Any] = {}
    if given_start or given_end:
        start = start if given_start else log_row.actual_start
        end = end if given_end else log_row.actual_end
        _change(changed, "started", _clock_of(ctx, log_row.actual_start), _clock_of(ctx, start))
        _change(changed, "finished", _clock_of(ctx, log_row.actual_end), _clock_of(ctx, end))
        try:
            bake_service.correct_stage_times(ctx.session, log_row, start=start, end=end, source=ASSISTANT)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        if start is not None and bake.started_at is None:
            bake_service.update_bake(ctx.session, bake, started_at=start)
        if start is not None and bake.status is BakeStatus.PLANNED:
            bake_service.update_bake(ctx.session, bake, status=BakeStatus.IN_PROGRESS)
    if _has(args, "notes"):
        notes = _str(args, "notes")
        _change(changed, "notes", log_row.notes, notes)
        bake_service.annotate_stage(ctx.session, log_row, notes, source=ASSISTANT)
    alert_service.reconcile(ctx.session, ctx.now)
    return {"edited": True, "bake_id": bake.id, "changed": changed, "step": _step_full(ctx, bake, log_row)}


_RESULT_FIELDS = ("rating", "crust", "crumb", "taste", "rise", "next_time")


@tool(
    "edit_bake_result",
    "Write or correct how a bake turned out",
    "Record or change a bake's result, as its \"How was it?\" form does: a "
    "rating from 1 to 5, crust, crumb, taste, rise and what to change next "
    "time. Only the fields given change (\"\" clears one). Writing a result "
    "marks the bake finished, as the form does.",
    params={
        "bake_id": {"type": "integer"},
        "rating": {"type": "integer", "minimum": 1, "maximum": 5},
        "crust": {"type": "string"},
        "crumb": {"type": "string"},
        "taste": {"type": "string"},
        "rise": {"type": "string"},
        "next_time": {"type": "string", "description": "What to change next time."},
    },
    required=("bake_id",),
    read_only=False,
    idempotent=True,
)
def edit_bake_result(ctx: ViewContext, args: dict) -> dict:
    bake = _bake(ctx, _int(args, "bake_id"))
    if not any(_has(args, key) for key in _RESULT_FIELDS):
        raise ToolError("Give a rating, crust, crumb, taste, rise or next_time.")
    old = bake.result
    values = {key: getattr(old, key) if old is not None else None for key in _RESULT_FIELDS}
    merged = dict(values)
    if _has(args, "rating"):
        stars = _int(args, "rating")
        if not 1 <= stars <= 5:
            raise ToolError("Rating goes from 1 to 5.")
        merged["rating"] = stars
    for key in _RESULT_FIELDS[1:]:
        if _has(args, key):
            merged[key] = _str(args, key)
    changed: dict[str, Any] = {}
    for key in _RESULT_FIELDS:
        _change(changed, key, values[key], merged[key])
    bake_service.save_result(ctx.session, bake, now=ctx.now, **merged)
    alert_service.acknowledge_for_bake(ctx.session, bake, ctx.now)
    return {"edited": True, "bake_id": bake.id, "bake": bake.label, "changed": changed, "result": merged}


@tool(
    "edit_jar",
    "Change a jar's details",
    "Change what a jar's Edit page changes: its name, culture, usual flour, "
    "state (active, fridge, dormant, dried), feeds a day (1 or 2, or 0 to "
    "follow the app setting), feed intervals in hours, whether it is the "
    "control, lid colour (#rrggbb) and notes. Only the fields given change. "
    "Archiving a jar stays on its page.",
    params={
        "jar_id": {"type": "integer"},
        "name": {"type": "string", "maxLength": 120},
        "origin": {"type": "string", "enum": [o.value for o in JarOrigin]},
        "culture_name": {"type": "string"},
        "flour_type": {"type": "string", "description": "The jar's usual flour."},
        "state": {"type": "string", "enum": [s.value for s in JarState]},
        "feeds_per_day": {"type": "integer", "enum": [0, 1, 2], "description": "0 follows the app setting."},
        "room_interval_h": {"type": "integer", "description": "Hours between feeds on the counter."},
        "fridge_interval_h": {"type": "integer", "description": "Hours between feeds in the fridge."},
        "is_control": {"type": "boolean"},
        "cap_color": {"type": "string", "description": "Lid colour, #rrggbb, or \"\" for none."},
        "notes": {"type": "string"},
    },
    required=("jar_id",),
    read_only=False,
    idempotent=True,
)
def edit_jar(ctx: ViewContext, args: dict) -> dict:
    from app.routes.jars import _cap_color, _feeds_per_day

    jar = _jar(ctx, _int(args, "jar_id"))
    keys = [key for key in args if key != "jar_id" and _has(args, key)]
    if not keys:
        raise ToolError("Say what to change.")
    current = {
        "name": jar.name, "origin": jar.origin.value, "culture_name": jar.culture_name,
        "flour_type": jar.flour_type, "state": jar.state.value,
        "feeds_per_day": jar.feeds_per_day, "room_interval_h": jar.feed_interval_room_h,
        "fridge_interval_h": jar.feed_interval_fridge_h, "is_control": jar.is_control,
        "cap_color": jar.cap_color, "notes": jar.notes,
    }
    wanted = dict(current)
    for key in ("name", "culture_name", "flour_type", "notes", "origin", "state", "cap_color"):
        if _has(args, key):
            wanted[key] = _str(args, key)
    for key in ("feeds_per_day", "room_interval_h", "fridge_interval_h"):
        if _has(args, key):
            wanted[key] = _int(args, key)
    if _has(args, "is_control"):
        wanted["is_control"] = bool(_bool(args, "is_control"))
    # The form's own checks, in its words.
    if not wanted["name"]:
        raise ToolError("A jar needs a name.")
    try:
        origin = JarOrigin(wanted["origin"])
        state = JarState(wanted["state"])
    except ValueError:
        raise ToolError("origin or state is not one the jar page offers.") from None
    try:
        cap = _cap_color(wanted["cap_color"] or "", "")
        per_day = _feeds_per_day("" if not wanted["feeds_per_day"] else str(wanted["feeds_per_day"]))
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    for key in ("room_interval_h", "fridge_interval_h"):
        if wanted[key] is not None and wanted[key] < 1:
            raise ToolError(f"{key} must be at least 1 hour.")
    changed: dict[str, Any] = {}
    for key in keys:
        _change(changed, key, current[key], wanted[key] if key != "feeds_per_day" else per_day)
    jar_service.update_jar(
        ctx.session, jar,
        name=wanted["name"], origin=origin, culture_name=wanted["culture_name"],
        flour_type=wanted["flour_type"], state=state, feeds_per_day=per_day,
        feed_interval_room_h=wanted["room_interval_h"] or 12,
        feed_interval_fridge_h=wanted["fridge_interval_h"] or 168,
        is_control=wanted["is_control"], cap_color=cap, notes=wanted["notes"],
        state_note="Changed by assistant",
    )
    alert_service.reconcile(ctx.session, ctx.now)
    return {"edited": True, "jar_id": jar.id, "jar": jar.name, "changed": changed}


@tool(
    "edit_recipe",
    "Edit a recipe (a new version)",
    "Change a recipe as its Edit page does: the change becomes a new version "
    "and every earlier version stays as it was, with its bakes. Give only what "
    "changes. ingredients and stages each replace the whole list when given, "
    "so send every row, read from get_recipe; leave a list out to keep it. An "
    "ingredient has a name, a role (flour, water, levain, salt, other...) and "
    "either pct (baker's percentage) or amount (\"500 g\", \"2 cups\"). A stage "
    "has a name and may have duration_min, temp (display unit) and notes.",
    params={
        "recipe_id": {"type": "integer", "description": "From list_recipes."},
        "name": {"type": "string", "maxLength": 200},
        "category": {"type": "string", "enum": [c.value for c in RecipeCategory]},
        "notes": {"type": "string", "description": "Notes on this version."},
        "ingredients": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "role": {"type": "string", "enum": [r.value for r in IngredientRole]},
                    "pct": {"type": "number"},
                    "amount": {"type": "string"},
                    "notes": {"type": "string"},
                },
                "required": ["name"],
            },
        },
        "stages": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "duration_min": {"type": "integer"},
                    "temp": {"type": "number"},
                    "notes": {"type": "string"},
                },
                "required": ["name"],
            },
        },
    },
    required=("recipe_id",),
    read_only=False,
)
def edit_recipe(ctx: ViewContext, args: dict) -> dict:
    from app.routes.recipes import _parse_rows

    recipe = recipe_service.get_recipe(ctx.session, _int(args, "recipe_id")) if _int(args, "recipe_id") else None
    if recipe is None:
        raise ToolError(f"There is no recipe {args.get('recipe_id')}. list_recipes says which there are.")
    latest = recipe.latest_version
    keys = [key for key in ("name", "category", "notes", "ingredients", "stages") if _has(args, key)]
    if not keys:
        raise ToolError("Say what to change.")
    old_ingredients, old_stages = recipe_service.specs_from_version(latest) if latest else ([], [])
    batch = latest.batch_flour_g if latest else None

    def rows(key: str) -> list[dict]:
        value = args.get(key)
        if not isinstance(value, list) or not all(isinstance(one, dict) for one in value):
            raise ToolError(f"{key} must be a list of objects.")
        return value

    def text(value: Any) -> str:
        if value is None:
            return ""
        return f"{value:g}" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)

    ing_rows = rows("ingredients") if _has(args, "ingredients") else []
    stage_rows = rows("stages") if _has(args, "stages") else []
    for one in ing_rows:
        role = one.get("role") or IngredientRole.OTHER.value
        if role not in {r.value for r in IngredientRole}:
            raise ToolError(f"{one.get('name')}: role {role!r} is not one the recipe page offers.")
    ingredients, stages, parsed_batch, errors = _parse_rows(
        ctx,
        [text(one.get("name")) for one in ing_rows],
        [one.get("role") or IngredientRole.OTHER.value for one in ing_rows],
        [text(one.get("pct")) for one in ing_rows],
        [text(one.get("amount")) for one in ing_rows],
        [text(one.get("notes")) for one in ing_rows],
        [text(one.get("name")) for one in stage_rows],
        [text(one.get("duration_min")) for one in stage_rows],
        [text(one.get("temp")) for one in stage_rows],
        [text(one.get("notes")) for one in stage_rows],
    )
    name = _str(args, "name") if _has(args, "name") else recipe.name
    if not name:
        errors.append("A recipe needs a name.")
    if errors:
        raise ToolError(" ".join(errors))
    if _has(args, "ingredients"):
        if not ingredients:
            raise ToolError("A recipe needs at least one ingredient.")
        batch = parsed_batch
    else:
        ingredients = old_ingredients
    if not _has(args, "stages"):
        stages = old_stages
    category = RecipeCategory(_str(args, "category")) if _has(args, "category") else recipe.category
    notes = _str(args, "notes") if _has(args, "notes") else (latest.notes if latest else None)
    recipe_service.update_recipe_meta(ctx.session, recipe, name=name, category=category)
    version = recipe_service.add_version(
        ctx.session, recipe, ingredients=ingredients, stages=stages, notes=notes, batch_flour_g=batch,
    )
    return {
        "edited": True,
        "recipe_id": recipe.id,
        "recipe": recipe.name,
        "new_version": version.version,
        "version_id": version.id,
        "previous_version": latest.version if latest else None,
        "changed": keys,
    }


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
