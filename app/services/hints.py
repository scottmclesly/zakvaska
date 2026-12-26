"""Which hints to show where, and which ones have been put away.

The hints themselves are data (`app.data.hints`). This decides where each
belongs — a bake's step by its key, a recipe's stage by its name — and
remembers the ones dismissed with "Got it".

Dismissals are one row in the settings table: the ids, comma-separated,
under `hints_dismissed`. A hint is dismissed everywhere at once, because it
is the same lesson wherever it is printed; and it is a setting rather than a
table of its own because that is all it is — a list of things not to say
again — and it needs no migration.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.data import cheese as cheese_words
from app.data import kvas as kvas_words
from app.data.hints import HINTS, Hint
from app.services import settings_store

DISMISSED_KEY = "hints_dismissed"

#: How long a jar counts as new enough for the hint about its first weeks.
YOUNG_JAR = timedelta(days=21)

BY_ID: dict[str, Hint] = {hint.id: hint for hint in HINTS}
assert len(BY_ID) == len(HINTS), "two hints share an id"


# --- Which places a step belongs to -------------------------------------

#: A planned bake's steps carry a key (`services.bakeplan`). One key may
#: cover more than one place: the bake step is loading, lid on and lid off.
STEP_PLACES: dict[str, tuple[str, ...]] = {
    "levain": ("levain",),
    "levain_rise": ("levain_rise",),
    "autolyse": ("autolyse",),
    "bulk": ("bulk",),
    "preshape": ("preshape",),
    "shape": ("shape",),
    "final_rise": ("final_rise",),
    # An overnight retard made by "Bake next day" (`services.retard`). By
    # key only: a recipe's own "retard" stage may be a cold bulk (brioche)
    # that is shaped afterwards, and "bake it straight from the fridge" is
    # wrong for that.
    "retard": ("retard",),
    "preheat": ("preheat",),
    "bake": ("load", "bake", "bake_open"),
    # A recipe that splits its bake: lid on, then lid off, a stage each.
    "bake_covered": ("load", "bake"),
    "bake_open": ("bake_open",),
    "cool": ("cool",),
    # The bread maker's own steps (the generic chain in `services.bakeplan`).
    # When the program runs right through, its one step is the knead too.
    "load": ("machine_load",),
    "knead": ("machine_knead",),
    "program": ("machine_knead", "machine_program"),
    # A kvas brew's (`app/data/kvas.py`).
    "kvas_strain": ("kvas_strain",),
    "kvas_ferment": ("kvas_ferment",),
    "kvas_bottle": ("kvas_bottle",),
    # A cheese's and a kefir's (`app/data/cheese.py`).
    "cheese_mix": ("cheese_mix",),
    "cheese_set": ("cheese_set",),
    "cheese_drain": ("cheese_drain",),
    "cheese_salt": ("cheese_salt",),
    "cheese_press": ("cheese_press",),
    "cheese_chill": ("cheese_chill",),
    "kefir_mix": ("cheese_mix",),
    "kefir_chill": ("cheese_chill",),
}

#: Places only a name can lead to: a rye's sponge, its scald, its paste of a
#: final dough. `bakeplan.stage_key` gives no key for them, so writing a hint
#: for a stage never changes how that stage is planned; the step keeps no
#: key and is read by its name, here, like any other stage of the baker's.
NAME_ONLY_PLACES = frozenset(
    {"sponge", "scald", "scald_sponge", "final_dough", "bake_lower", "rest"}
)

#: A recipe's stages, and the steps of a bake started without a plan, have
#: only a name. First match wins, so the particular come before the general:
#: "bake (uncovered)" has to be seen before "bake".
NAME_PLACES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = tuple(
    (re.compile(pattern, re.I), places)
    for pattern, places in (
        # Mixing the levain in is not building it.
        (r"^mix\b", ()),
        (r"levain.*(rise|peak)", ("levain_rise",)),
        (r"levain", ("levain",)),
        # The scald stirred into the sponge is neither of the two.
        (r"scald.*sponge", ("scald_sponge",)),
        (r"scald|zavarka", ("scald",)),
        (r"sponge|\bsour\b|^starter$", ("sponge",)),
        (r"final dough", ("final_dough",)),
        (r"autolyse", ("autolyse",)),
        (r"bulk", ("bulk",)),
        (r"pre-?\s?shape|bench rest", ("preshape",)),
        (r"shape", ("shape",)),
        (r"final (proof|rise)|^proof$", ("final_rise",)),
        (r"preheat", ("preheat",)),
        (r"bake.*(uncovered|lid off)", ("bake_open",)),
        (r"bake.*(covered|lid on|in the pot)", ("load", "bake")),
        (r"bake.*\((lower|dry)", ("bake_lower",)),
        (r"^rest$", ("rest",)),
        (r"^bake$", ("load", "bake", "bake_open")),
        (r"^cool\b", ("cool",)),
    )
)


def places_for(step_key: str | None, name: str | None) -> tuple[str, ...]:
    """The places a step or stage stands for; none if it is not one we know."""
    # A step with a key is whatever its key says, and nothing else: "Mix in
    # levain, salt and water" has the key `mix`, and must not be taken for
    # the levain build because the word is in its name.
    if step_key:
        return STEP_PLACES.get(step_key, ())
    for pattern, places in NAME_PLACES:
        if name and pattern.search(name.strip()):
            return places
    return ()


#: The glyph for each place, so a step can be told by its shape on the
#: running sheet, a recipe's stages and the planner alike.
PLACE_ICONS: dict[str, str] = {
    "levain": "bubbles",
    "levain_rise": "rise",
    "autolyse": "drop",
    "bulk": "fold",
    "preshape": "round",
    "shape": "round",
    "final_rise": "basket",
    "retard": "hourglass",
    "preheat": "flame",
    "load": "pot",
    "bake": "pot",
    "bake_open": "pot",
    "cool": "rack",
}

#: Steps that have no hints of their own still have a shape. Keys first,
#: then names; first match wins.
_KEY_ICONS: dict[str, str] = {
    "mix": "bowl", "load": "bowl", "knead": "fold", "program": "machine",
    "wait": "hourglass", "bag": "checklist",
    **{key: said.icon for key, said in (kvas_words.STEPS | cheese_words.STEPS).items()},
}
_NAME_ICONS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, re.I), name)
    for pattern, name in (
        (r"machine|bread maker", "machine"),
        (r"^mix|final dough|sponge|poolish|biga|soaker|tangzhong|scald", "bowl"),
        (r"knead|roll", "fold"),
        (r"sour|starter", "bubbles"),
        (r"rise|proof", "rise"),
        (r"soak", "drop"),
        (r"rest|retard|overnight", "hourglass"),
        (r"dry|bake", "flame"),
        (r"cool", "rack"),
    )
)


def icon_for(step_key: str | None, name: str | None) -> str:
    """The glyph for a step or a stage; "" when it is none we can name."""
    places = places_for(step_key, name)
    if places and places[0] in PLACE_ICONS:
        return PLACE_ICONS[places[0]]
    if step_key and step_key in _KEY_ICONS:
        return _KEY_ICONS[step_key]
    for pattern, found in _NAME_ICONS:
        if name and pattern.search(name.strip()):
            return found
    return ""


# --- What kind of dough it is --------------------------------------------

_RYE_FLOUR = re.compile(r"rye|pumpernickel", re.I)


def dough_of(version) -> str | None:
    """"rye" or "wheat", from a recipe version's flour; None if it has none.

    Rye when half the flour or more is rye. That is the line where the dough
    stops being something you fold, tension and poke and becomes a paste you
    smooth with a wet hand, which is the only difference the hints care
    about. A deli rye at a fifth rye is a wheat dough and is handled as one.
    """
    lines = [
        one
        for one in (getattr(version, "ingredients", None) or ())
        if getattr(one.role, "value", one.role) == "flour"
    ]
    total = sum(one.baker_pct for one in lines)
    if not total:
        return None
    rye = sum(one.baker_pct for one in lines if _RYE_FLOUR.search(one.name))
    return "rye" if rye * 2 >= total else "wheat"


# --- What has been put away ---------------------------------------------


def dismissed(session: Session) -> frozenset[str]:
    raw = settings_store.get_setting(session, DISMISSED_KEY) or ""
    # Ids that no longer exist are dropped on the way in, so a hint removed
    # from the data does not linger in the count on the settings page.
    return frozenset(one for one in raw.split(",") if one in BY_ID)


def _store(session: Session, ids: Iterable[str]) -> None:
    settings_store.set_setting(session, DISMISSED_KEY, ",".join(sorted(ids)))


def dismiss(session: Session, hint_id: str) -> bool:
    """Put one away. False if there is no such hint."""
    if hint_id not in BY_ID:
        return False
    _store(session, dismissed(session) | {hint_id})
    return True


def restore_all(session: Session) -> None:
    _store(session, ())


# --- Asking, from a page ------------------------------------------------


@dataclass
class HintBook:
    """The hints, as one page sees them: with the dismissed ones left out.

    Built once per request and handed to every template, so a page asks
    `hints.step(log, bake)` and gets a list back without a query apiece.
    """

    session: Session
    _dismissed: frozenset[str] | None = field(default=None, repr=False)

    @property
    def put_away(self) -> frozenset[str]:
        if self._dismissed is None:
            self._dismissed = dismissed(self.session)
        return self._dismissed

    def at(
        self,
        places: Iterable[str],
        method: str | None = None,
        dough: str | None = None,
    ) -> list[Hint]:
        """Hints for these places, in the order the data lists them.

        A method or a dough that is not known rules nothing out.
        """
        wanted = tuple(places)
        return [
            hint
            for hint in HINTS
            if hint.place in wanted
            and hint.id not in self.put_away
            and (not hint.methods or method is None or method in hint.methods)
            and (not hint.doughs or dough is None or dough in hint.doughs)
        ]

    def step(self, log, bake=None) -> list[Hint]:
        """For one step on a bake's running sheet."""
        method = getattr(bake, "method", None)
        method = method.value if method is not None else None
        return self.at(
            places_for(getattr(log, "step_key", None), log.name),
            method,
            dough_of(getattr(bake, "version", None)),
        )

    def stage(self, name: str, version=None) -> list[Hint]:
        """For one stage of a recipe, which has no method yet."""
        return self.at(places_for(None, name), dough=dough_of(version))

    def jar(self, jar, now: datetime) -> list[Hint]:
        """For a jar's own page."""
        places = []
        if jar.created_at is not None and now - jar.created_at <= YOUNG_JAR:
            places.append("jar.young")
        return self.at(places)

    @property
    def total(self) -> int:
        return len(HINTS)

    @property
    def put_away_count(self) -> int:
        return len(self.put_away)
