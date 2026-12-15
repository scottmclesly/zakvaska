"""Bake next day: a final proof turned into an overnight retard in the fridge.

Shaping at eleven at night and baking at eleven at night are two different
evenings. The shaped loaf can go into the fridge instead, covered, and be
baked in the morning: the cold slows the proof to a crawl and the long, cool
ferment makes it sourer. This is the one button that does that to a bake
already under way.

Three things to hold to:

* **It is offered only while it is still a choice**: while the shaping is
  going (or just done) and in the first half hour of a final proof on the
  counter. Later than that the loaf is proofing at room temperature and
  the fridge would only stall it half-risen. A recipe with no final proof
  has nothing to retard.
* **The proof becomes the retard; nothing is added.** The step keeps its
  place, its times and what really happened, and changes what it is: cold,
  passive (no alert of its own), and holding its end at the chosen hour
  (`BakeStageLog.hold_until`), which re-planning keeps. What it was is kept
  on it as JSON (`retarded_from`), which is what "Back to tonight" puts
  back.
* **The window warns, it never refuses.** The baker may know their fridge
  better than any rule; the page says what an hour outside it will do.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo

from sqlalchemy.orm import Session

from app.models.bake import Bake, BakeStageLog
from app.services import followalong, hints, settings_store

#: What the step is called and keyed as once it is in the fridge.
RETARD_KEY = "retard"
RETARD_NAME = "Cold retard (fridge)"
#: A home fridge, about 38 °F.
FRIDGE_C = 3.3

#: What the prompt opens on: a night in the fridge.
DEFAULT_H = 12
#: How far into a final proof on the counter the fridge is still a choice.
EARLY_PROOF_MIN = 30
#: Past this is a typing slip, not a plan.
LONGEST_H = 72

#: Recommended hours in the fridge, by the kind of dough (`hints.dough_of`).
#: Rye is shorter and more cautious: it has no gluten to hold a long proof,
#: and its acid keeps working in the cold.
WINDOWS: dict[str, tuple[int, int]] = {"wheat": (12, 24), "rye": (8, 16)}


def _places(log: BakeStageLog) -> tuple[str, ...]:
    return hints.places_for(log.step_key, log.name)


def proof_of(bake: Bake) -> BakeStageLog | None:
    """The bake's final proof, if it has one that has not been retarded."""
    return next(
        (log for log in bake.stage_logs if "final_rise" in _places(log)), None
    )


def retarded(bake: Bake) -> BakeStageLog | None:
    """The retard this button made, while it can still be taken back."""
    return next(
        (
            log
            for log in bake.stage_logs
            if log.retarded_from is not None and not log.is_done
        ),
        None,
    )


def dough_window(bake: Bake) -> tuple[str, tuple[int, int]]:
    dough = "rye" if hints.dough_of(bake.version) == "rye" else "wheat"
    return dough, WINDOWS[dough]


@dataclass(frozen=True)
class Offer:
    """"Bake next day" can be pressed: which step it changes, and from when
    the dough would be in the fridge."""

    proof: BakeStageLog
    #: When the dough goes in: now, or when the shaping still going ends.
    fridge_from: datetime
    dough: str
    window: tuple[int, int]

    @property
    def default_bake_at(self) -> datetime:
        return _whole_minute(self.fridge_from + timedelta(hours=DEFAULT_H))


def offer(bake: Bake, *, now: datetime) -> Offer | None:
    """Whether the button belongs on the page right now. Writes nothing."""
    if bake.archived or bake.status.is_finished:
        return None
    if not followalong.has_plan(bake) or retarded(bake) is not None:
        return None
    proof = proof_of(bake)
    if proof is None or proof.is_done:
        return None
    logs = list(bake.stage_logs)
    index = logs.index(proof)
    before = logs[index - 1] if index > 0 else None

    if proof.is_running:
        # On the counter already: only while it has barely begun.
        if now - proof.actual_start > timedelta(minutes=EARLY_PROOF_MIN):
            return None
        fridge_from = now
    elif before is None:
        return None
    elif before.is_done:
        fridge_from = now
    elif before.is_running and {"shape", "preshape"} & set(_places(before)):
        ends = before.actual_start + timedelta(minutes=before.planned_min or 0)
        fridge_from = max(now, ends)
    else:
        return None

    dough, window = dough_window(bake)
    # On the minute, as the box the hour is typed into is: twelve hours
    # from 23:04:40 reads as 12 h 0 min, not 11 h 59 min.
    return Offer(
        proof=proof, fridge_from=_whole_minute(fridge_from),
        dough=dough, window=window,
    )


# --- How long, and whether that is wise ---------------------------------


def duration_label(minutes: float) -> str:
    """"12 h 0 min": the fridge time, read off as the prompt changes."""
    whole = max(0, round(minutes))
    return f"{whole // 60} h {whole % 60} min"


@dataclass(frozen=True)
class Verdict:
    minutes: float
    window: tuple[int, int]
    dough: str
    #: Why this hour cannot be saved at all; None when it can.
    error: str | None = None
    #: What an hour outside the window will do; None inside it.
    warning: str | None = None

    @property
    def label(self) -> str:
        return duration_label(self.minutes)


def judge(found: Offer, bake_at: datetime) -> Verdict:
    """What the chosen hour means: how long in the fridge, and any warning."""
    minutes = (bake_at - found.fridge_from).total_seconds() / 60
    low, high = found.window
    made = dict(minutes=minutes, window=found.window, dough=found.dough)
    if minutes <= 0:
        return Verdict(
            **made,
            error="That is before the dough would go in the fridge.",
        )
    if minutes > LONGEST_H * 60:
        return Verdict(
            **made,
            error=(
                f"That is {duration_label(minutes)} away. No dough keeps "
                f"that long; pick a time within {LONGEST_H} h."
            ),
        )
    label = duration_label(minutes)
    if minutes > high * 60:
        what = (
            "expect a slack, very sour loaf: rye has no gluten to hold a "
            "long proof"
            if found.dough == "rye"
            else "expect an overproofed, very sour loaf"
        )
        return Verdict(
            **made,
            warning=(
                f"That's {label} in the fridge, past the recommended "
                f"{high} h: {what}."
            ),
        )
    if minutes < low * 60:
        return Verdict(
            **made,
            warning=(
                f"That's {label} in the fridge, under the recommended "
                f"{low} h: it may not be cold through or ready, so let it "
                "finish on the counter while the oven heats."
            ),
        )
    return Verdict(**made)


# --- Doing it, and taking it back ---------------------------------------


class NotNow(ValueError):
    """The bake is past the point where the fridge is a choice."""


def _whole_minute(moment: datetime) -> datetime:
    return moment.replace(second=0, microsecond=0)


def _first_bake(bake: Bake, after: BakeStageLog) -> BakeStageLog | None:
    """The step after the proof that the oven has to be hot for."""
    logs = list(bake.stage_logs)
    for log in logs[logs.index(after) + 1:]:
        places = _places(log)
        if log.step_key in followalong.BAKE_STEPS or "bake" in places or "load" in places:
            return log
    return None


def bake_next_day(
    session: Session,
    bake: Bake,
    *,
    bake_at: datetime,
    now: datetime,
    tz: tzinfo,
) -> BakeStageLog:
    """Turn the final proof into a cold retard that ends at `bake_at`.

    The dough goes in now if the shaping is done, so the retard is started
    now; with the shaping still going it starts when the baker says so.
    Every step after it is chained from the chosen hour, and the oven gets
    its preheat heads-up before it.
    """
    found = offer(bake, now=now)
    if found is None:
        raise NotNow(
            "It is too late in this bake to move it to tomorrow: the final "
            "proof is already well under way."
        )
    verdict = judge(found, bake_at)
    if verdict.error:
        raise ValueError(verdict.error)

    log = found.proof
    bake_at = _whole_minute(bake_at)
    before = {
        "name": log.name,
        "step_key": log.step_key,
        "planned_min": log.planned_min,
        "planned_temp_c": log.planned_temp_c,
        "notes": log.notes,
        "hands_on": log.hands_on,
        "must_be_home": log.must_be_home,
        "preheat_set_on": None,
    }

    counter_min = None
    if log.is_running:
        counter_min = round((now - log.actual_start).total_seconds() / 60)
    else:
        logs = list(bake.stage_logs)
        previous = logs[logs.index(log) - 1]
        if previous.is_done:
            # Shaped: into the fridge it goes, now.
            log.actual_start = _whole_minute(now)
            log.actual_end = None
            log.source = None

    oven = _first_bake(bake, log)
    if (
        oven is not None
        and oven.preheat_lead_min is None
        and not any(one.step_key == followalong.PREHEAT_STEP for one in bake.stage_logs)
    ):
        lead = settings_store.preheat_lead_min(session, bake.method)
        if lead:
            oven.preheat_lead_min = lead
            before["preheat_set_on"] = oven.id

    chosen = now.astimezone(tz)
    when = bake_at.astimezone(tz)
    note = (
        f"Retarded overnight, chosen at {chosen:%H:%M}: in the fridge until "
        f"{when:%a %H:%M}."
    )
    if counter_min:
        note += f" It had {counter_min} min on the counter first."
    if verdict.warning:
        note += f" {verdict.warning}"

    log.retarded_from = json.dumps(before)
    log.name = RETARD_NAME
    log.step_key = RETARD_KEY
    log.planned_temp_c = FRIDGE_C
    # Nothing to do and nothing to be home for until the oven: the preheat
    # and the bake are the night's only alerts.
    log.hands_on = False
    log.must_be_home = False
    log.hold_until = bake_at
    log.notes = f"{log.notes}\n{note}" if log.notes else note

    followalong.replan(session, bake, now=now)
    session.flush()
    return log


def back_to_tonight(
    session: Session, bake: Bake, *, now: datetime
) -> BakeStageLog:
    """Put the proof back as it was, and re-plan the evening from now."""
    log = retarded(bake)
    if log is None:
        raise NotNow("This bake has no overnight retard to take back.")
    before = json.loads(log.retarded_from)

    log.name = before["name"]
    log.step_key = before["step_key"]
    log.planned_min = before["planned_min"]
    log.planned_temp_c = before["planned_temp_c"]
    log.notes = before["notes"]
    log.hands_on = before["hands_on"]
    log.must_be_home = before["must_be_home"]
    log.hold_until = None
    log.retarded_from = None
    oven_id = before.get("preheat_set_on")
    if oven_id is not None:
        oven = next((one for one in bake.stage_logs if one.id == oven_id), None)
        if oven is not None and not oven.is_done:
            oven.preheat_lead_min = None

    followalong.replan(session, bake, now=now)
    session.flush()
    return log
