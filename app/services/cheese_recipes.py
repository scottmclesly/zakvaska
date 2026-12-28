"""The cheeses of the recipe book: the shelf, a recipe's versions, and what
to try differently next time.

A version is only figures (`models/cheese.Figures`), the same ones a batch
has and the planner fills in, so its method is worked out from them
(`services/cheese.specs`) and never written twice. Editing makes a new
version, as a bread's does, and a batch points at the one it was made from.
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session, selectinload

from app.data import cheese as words
from app.data.cheese_recipes import SEEDS
from app.db import get_sessionmaker
from app.models.cheese import Cheese, CheeseRecipe, CheeseRecipeVersion, Figures
from app.models.enums import BakeStatus, PhotoOwner
from app.models.photo import Photo
from app.services import cheese as cheese_service
from app.services import photos as photo_service
from app.services.cheese import Mix

#: The figures a version holds.
FIGURES = tuple(
    name for name in inspect(CheeseRecipeVersion).column_attrs.keys() if hasattr(Figures, name)
)


def seed(session: Session) -> int:
    """Add the cheeses this notebook has never had. One that is there, in
    any state, is left exactly as it is."""
    known = set(session.scalars(select(CheeseRecipe.key).where(CheeseRecipe.key.is_not(None))))
    fresh = [one for one in SEEDS if one.key not in known]
    for one in fresh:
        recipe = CheeseRecipe(
            key=one.key, name=one.name, about=one.about, difficulty=one.difficulty,
            source=one.source, source_ref=one.source_ref or None,
        )
        recipe.versions.append(CheeseRecipeVersion(
            version=1, notes=one.notes or None, **figures_of(Mix(**one.made_to))
        ))
        session.add(recipe)
    session.flush()
    return len(fresh)


def stock() -> None:
    """`seed`, in a session of its own, as the app starts."""
    with get_sessionmaker()() as session:
        if seed(session):
            session.commit()


def figures_of(made_to) -> dict:
    return {name: getattr(made_to, name) for name in FIGURES}


def mix_of(version: CheeseRecipeVersion) -> Mix:
    return Mix(**figures_of(version))


def get_recipe(session: Session, recipe_id: int) -> CheeseRecipe | None:
    return session.get(CheeseRecipe, recipe_id)


def get_version(session: Session, version_id: int) -> CheeseRecipeVersion | None:
    return session.get(CheeseRecipeVersion, version_id)


def list_recipes(session: Session, *, archived: bool = False) -> list[CheeseRecipe]:
    return list(session.scalars(
        select(CheeseRecipe).where(CheeseRecipe.archived.is_(archived))
        .options(selectinload(CheeseRecipe.versions)).order_by(CheeseRecipe.id)
    ))


def save(
    session: Session, recipe: CheeseRecipe | None, mix: Mix, *,
    name: str, about: str | None, difficulty: int, source: str | None, notes: str | None,
) -> CheeseRecipe:
    """A new cheese, or an edit of one: changed figures or notes are a new
    version, a new name is not."""
    if not name:
        raise ValueError("A recipe needs a name.")
    if recipe is None:
        recipe = CheeseRecipe(name=name)
        session.add(recipe)
    if (source or None) != recipe.source:
        recipe.source, recipe.source_ref = source, None
    recipe.name, recipe.about, recipe.difficulty = name, about, min(max(difficulty, 1), 3)
    was = recipe.versions[-1] if recipe.versions else None
    if was is None or figures_of(was) != figures_of(mix) or (was.notes or None) != notes:
        recipe.versions.append(CheeseRecipeVersion(
            version=was.version + 1 if was else 1, notes=notes, **figures_of(mix)
        ))
    session.flush()
    return recipe


# --- The shelf ----------------------------------------------------------------


@dataclass(frozen=True)
class CheeseCard:
    recipe: CheeseRecipe
    latest: CheeseRecipeVersion
    hands_on_min: int
    total_min: int
    #: Batches begun from any version of it.
    made: int
    best_rating: int | None
    #: The photograph of its best batch.
    cover: Photo | None


def batches_of(session: Session, recipe: CheeseRecipe) -> list[Cheese]:
    """Batches made from it, newest first."""
    return list(session.scalars(
        select(Cheese).where(
            Cheese.archived.is_(False), Cheese.recipe_version_id.in_([one.id for one in recipe.versions])
        ).order_by(Cheese.id.desc())
    ))


def cards(session: Session, recipes: list[CheeseRecipe]) -> list[CheeseCard]:
    recipe_of = {one.id: recipe.id for recipe in recipes for one in recipe.versions}
    batches: dict[int, list[Cheese]] = {}
    for batch in cheese_service.list_cheeses(session):
        if batch.recipe_version_id in recipe_of and batch.started_at is not None:
            batches.setdefault(recipe_of[batch.recipe_version_id], []).append(batch)
    shots = photo_service.photos_by_owner(
        session, PhotoOwner.CHEESE, [batch.id for mine in batches.values() for batch in mine]
    )
    made = []
    for recipe in recipes:
        mine = sorted(batches.get(recipe.id, []), key=lambda one: (one.rating or 0, one.id), reverse=True)
        steps = cheese_service.specs(mix_of(recipe.latest))
        made.append(CheeseCard(
            recipe=recipe, latest=recipe.latest,
            hands_on_min=sum(one.duration_min for one in steps if one.hands_on),
            total_min=sum(one.duration_min for one in steps),
            made=len(mine), best_rating=mine[0].rating if mine else None,
            cover=next((shots[one.id][0] for one in mine if shots.get(one.id)), None),
        ))
    return made


# --- Changing one thing -------------------------------------------------------


@dataclass(frozen=True)
class Idea:
    """The same again with one thing changed: a link to the planner."""

    label: str
    icon: str
    url: str


def ideas(batch: Cheese, *, temp_unit: str) -> list[Idea]:
    """What is worth changing about this batch, one thing at a time."""
    def idea(label: str, icon: str, **changed) -> Idea:
        return Idea(label, icon, f"/cheese/new?{urlencode({'again': batch.id, **changed})}")

    found = []
    other = {"kefir": "buttermilk", "buttermilk": "kefir", "lemon": "vinegar", "vinegar": "lemon"}.get(batch.coagulant)
    if other in cheese_service.coagulants_for(batch.kind):
        found.append(idea(f"With {words.COAGULANTS[other].label.lower()}", "milk", coagulant=other))
    if batch.method == words.SOUR:
        degrees = 5 if temp_unit == "F" else 3
        at = batch.temp_c * 9 / 5 + 32 if temp_unit == "F" else batch.temp_c
        found.append(idea(f"{degrees}° warmer", "thermo", temp=round(at) + degrees))
    if batch.kind == words.CHEESE:
        if batch.finish != "stretch":
            drained = cheese_service.drain_h(batch) * 1.5
            found.append(idea("Drained longer", "cloth", drain_h=f"{round(drained * 60)} min"))
        if batch.salt_per_l is None:
            found.append(idea("A little saltier", "scale", salt_pct=min(batch.salt_pct + 0.5, words.SALT_MOST)))
    return found


@dataclass(frozen=True)
class Row:
    """One figure of two batches beside each other."""

    label: str
    #: How it is shown: "temp", "hours", "volume", "weight", "ratio" or "".
    unit: str
    first: object
    second: object

    @property
    def differs(self) -> bool:
        if isinstance(self.first, float) and isinstance(self.second, float):
            return abs(self.first - self.second) > 0.01
        return self.first != self.second


def compare(first: Cheese, second: Cheese) -> tuple[list[Row], list[Row]]:
    """What the two were made to, and how they came out. A row that neither
    has anything in is left out."""
    def rows(*asked) -> list[Row]:
        made = [Row(label, unit, read(first), read(second)) for label, unit, read in asked]
        return [one for one in made if one.first not in (None, "") or one.second not in (None, "")]

    def took(batch: Cheese) -> float | None:
        step = next((one for one in batch.stage_logs if one.step_key in cheese_service.SETTING), None)
        return step.actual_min / 60 if step is not None and step.is_done else None

    def made(batch: Cheese):
        found = cheese_service.yield_of(batch)
        return f"{found.percent:.1f}%" if found else None

    return rows(
        ("Milk", "", lambda one: one.milk and one.milk_label),
        ("Amount", "volume", lambda one: one.litres),
        ("Coagulant", "", lambda one: one.coagulant_label),
        ("Culture to the milk", "ratio", lambda one: one.culture_per_l or None),
        ("Acid to the milk", "ratio", lambda one: one.acid_per_l),
        ("Kept at", "temp", lambda one: one.temp_c),
        ("Planned to set for", "hours", lambda one: cheese_service.set_h(one)),
        ("Curd warmed to", "temp", lambda one: one.warm_c),
        ("Cooled in the whey for", "hours", lambda one: one.cool_min / 60 if one.cool_min else None),
        ("Drained for", "hours", lambda one: cheese_service.drain_h(one) if one.kind == words.CHEESE else None),
        ("Pressed for", "hours", lambda one: (one.press_h or words.PRESS_H) if one.pressed else None),
        ("Salt", "", lambda one: f"{one.salt_pct:g}% of the curd" if one.salt_pct else None),
        ("Salt to the milk", "ratio", lambda one: one.salt_per_l),
        ("Herbs, garlic", "", lambda one: one.flavour),
    ), rows(
        ("Set in", "hours", took),
        ("Curd", "weight", lambda one: one.curd_g),
        ("Yield", "", made),
        ("Rating", "", lambda one: f"{one.rating} of 5" if one.rating else None),
        ("Taste", "", lambda one: one.taste),
        ("Texture", "", lambda one: one.texture),
        ("Next time", "", lambda one: one.next_time),
    )


def beside(session: Session, batch: Cheese) -> Cheese | None:
    """The batch it is worth holding this one against: the one it was made
    again from, else the last one of the same recipe before it."""
    if batch.from_id and (earlier := session.get(Cheese, batch.from_id)):
        return earlier
    if batch.recipe_version is None:
        return None
    return next((one for one in batches_of(session, batch.recipe_version.recipe) if one.id < batch.id), None)


def finished(batches: list[Cheese]) -> list[Cheese]:
    return [one for one in batches if one.status is BakeStatus.DONE]
