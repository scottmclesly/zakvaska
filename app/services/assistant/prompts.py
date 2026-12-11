"""The assistant's one prompt: coach the bake under way, a step at a time.

A prompt is a message the baker picks from the assistant's menu ("bake
coach") rather than types. It carries the bake as the notebook has it at
that moment, read through the same `get_bake` tool the assistant would
call, and tells the assistant how to coach: one step, then when to come
back, and a rye handled as a rye.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.models.base import utcnow
from app.services import followalong
from app.services.assistant import tools


@dataclass(frozen=True)
class PromptArg:
    name: str
    description: str
    required: bool = False


@dataclass(frozen=True)
class Prompt:
    name: str
    title: str
    description: str
    arguments: tuple[PromptArg, ...] = ()


BAKE_COACH = Prompt(
    name="bake_coach",
    title="Bake coach",
    description=(
        "Coach the bake under way one step at a time: what to do now, and "
        "when to come back for the next."
    ),
    arguments=(
        PromptArg(
            "bake_id",
            "Which bake. Default the one under way, or the next one planned.",
        ),
    ),
)

PROMPTS: dict[str, Prompt] = {BAKE_COACH.name: BAKE_COACH}

_HOW = """\
You are coaching a bake in Zakvaska, the baker's own lab notebook, through \
its tools. Work one step at a time:

1. Say what to do now, for the one step in hand: the amounts in the units \
the notebook shows, the temperature, and what "done" looks and feels like. \
Call hints_for_step for the notebook's own tips and use them.
2. When the baker says a step has begun or ended, tick it with start_step or \
finish_step. Never tick a step the baker has not done.
3. Then say plainly when to come back, as a clock time in the kitchen, and \
what will be next. Do not walk through later steps until they come up.
4. When a levain rise ends, ask whether it was at its peak and record the \
answer with answer_peak. If the bake has drifted, offer replan_bake.
5. Anything worth remembering goes in with add_note. Nothing is ever \
deleted; a mistake is put right by the baker on the bake page.

{dough}
Keep each answer short enough to read with flour on your hands."""

_RYE = """\
This is a rye dough (half its flour or more is rye). Handle it as rye: it is \
a sticky paste, not a dough to knead, fold, stretch, pre-shape or tension. \
Mix it until even, smooth and shape it with a wet hand or spatula, judge the \
proof by cracks opening on the surface and by volume, never by a poke test, \
and let the baked loaf rest before cutting it, as long as the recipe says (a rye usually wants a day). Never suggest folds or a \
windowpane test for it."""

_WHEAT = """\
This is a wheat dough: folds, shaping tension and the poke test apply."""


def bake_coach(session: Session, arguments: dict[str, str] | None) -> tuple[str, str]:
    """The prompt's description and its one message, for this bake."""
    raw = (arguments or {}).get("bake_id")
    if raw not in (None, ""):
        try:
            bake_id = int(raw)
        except (TypeError, ValueError):
            raise tools.ToolError("bake_id must be a whole number.") from None
    else:
        live = followalong.live_bakes(session)
        # Under way first, then the planned one starting soonest.
        live.sort(
            key=lambda one: (
                one.started_at is None,
                min(
                    (log.planned_start for log in one.stage_logs if log.planned_start),
                    default=one.created_at,
                ),
            )
        )
        bake_id = live[0].id if live else None
    if bake_id is None:
        state = tools.call("whats_happening", {}, session=session, now=utcnow())
        return (
            "No bake is under way.",
            "There is no bake under way or planned in Zakvaska right now. Here is "
            "what the notebook shows; help the baker decide what to bake and "
            "when, using list_recipes and plan_timing, and only write a plan "
            "down with plan_bake once they agree to its times.\n\n"
            + json.dumps(state, ensure_ascii=False, indent=1),
        )
    bake = tools.call("get_bake", {"bake_id": bake_id}, session=session, now=utcnow())
    dough = _RYE if bake.get("dough") == "rye" else _WHEAT
    text = (
        _HOW.format(dough=dough)
        + "\n\nThe bake as the notebook has it now:\n"
        + json.dumps(bake, ensure_ascii=False, indent=1)
        + "\n\nStart with the step it is on."
    )
    return f"Coaching {bake['bake']} (bake {bake['bake_id']})", text
