"""Supplies: what is in the cupboard, how fast it goes, and when to buy more.

A supply is an `Ingredient` (one row per product). What comes **in** is
written down as stock events: a purchase, a count ("there is this much
left") or a signed adjustment. What goes **out** is never written down a
second time. It is read from what the notebook already holds:

- a feeding's flour. A feed weighed at the station where the flour's tag
  was tapped knows exactly which supply went in (`scale_log`'s components
  carry `ingredient_id`), and all of it is charged there. A typed feed, a
  station feed with no flour tapped, and any feed from before the tap was
  written down are shared among the jar's usual flours that name an
  ingredient (`JarFeedFlour.ingredient_id`), or go whole to
  `Jar.flour_ingredient_id` when the jar has no such rows;
- a feeding's water, to `Feeding.water_ingredient_id`;
- a bake's lines, as matched to supplies when it was created
  (`BakeIngredientUse`).

On hand is the last count (or nothing) plus purchases and adjustments since,
less usage since. **A product is tracked from its first stock event**; what
was used before that is not counted against it, so there is no history to
fill in. Nothing here is stored: `stock_of` works it out each time.

A supply that is low raises one alert (`AlertKind.REORDER`) per low spell,
through `alerts.reconcile`, and the next purchase or count ends the spell.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from app.models.alert import Alert
from app.models.bake import Bake, BakeIngredientUse
from app.models.brew import Brew, BrewIngredientUse
from app.models.cheese import Cheese, CheeseIngredientUse
from app.models.base import utcnow
from app.models.enums import AlertKind, IngredientRole
from app.models.feeding import Feeding
from app.models.ingredient import (
    ADJUST,
    COUNT,
    PRODUCT_NAME_MAX,
    PURCHASE,
    STOCK_KINDS,
    Ingredient,
    IngredientStockEvent,
)
from app.models.jar import Jar
from app.services import ingredients as ingredient_service

if TYPE_CHECKING:
    from app.services.alerts import ReconcileResult

#: The rate of use is read from this many days back...
RATE_DAYS = 14
#: ...unless fewer than this many things were logged in them: then from
#: everything there is.
RATE_MIN_USES = 2

#: What is worth knowing about a product, by role: (key, label, choices).
#: A role not listed has free notes only.
SPEC_FIELDS: dict[str, tuple[tuple[str, str, tuple[str, ...]], ...]] = {
    "flour": (
        ("protein_pct", "Protein %", ()),
        ("ash", "Ash / extraction", ()),
        ("grind", "Grind", ("fine", "medium", "coarse", "meal")),
        ("mill", "Mill / origin", ()),
    ),
    "water": (
        ("source", "Source",
         ("tap", "filtered tap", "bottled spring", "distilled", "RO")),
        ("tds_ppm", "TDS ppm", ()),
        ("ph", "pH", ()),
        ("disinfectant", "Chlorine or chloramine", ("chlorine", "chloramine", "neither")),
        ("hardness", "Hardness", ()),
    ),
}


class SupplyError(ValueError):
    """Not a thing that can be done to a supply, in words worth showing."""


# --- barcodes ---------------------------------------------------------------------


def _check_digit_ok(digits: str) -> bool:
    """The GTIN check: weights 3,1,3,1... from the right, summing to a ten."""
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(reversed(digits)))
    return total % 10 == 0


def normalise_barcode(raw: str | None) -> str | None:
    """A barcode as it is kept: digits only, and one spelling per product.

    A 12-digit UPC-A and its 13-digit EAN (the same number with a 0 in
    front) are one product, kept as the 13. An EAN-8 and a 14-digit case
    code stay as they are. Blank is None; anything that is not a barcode,
    or whose check digit is wrong (one mistyped digit), raises."""
    text = re.sub(r"[\s-]", "", raw or "")
    if not text:
        return None
    if not text.isascii() or not text.isdigit():
        raise SupplyError("A barcode is digits only.")
    if len(text) not in (8, 12, 13, 14):
        raise SupplyError("A barcode has 8, 12, 13 or 14 digits.")
    if not _check_digit_ok(text):
        raise SupplyError("That barcode's check digit is wrong: one digit is off.")
    return "0" + text if len(text) == 12 else text


def with_barcode(session: Session, code: str | None) -> Ingredient | None:
    """The product with this barcode, archived or not. `code` is normalised."""
    if not code:
        return None
    return session.scalars(select(Ingredient).where(Ingredient.barcode == code)).first()


# --- the product's own details ------------------------------------------------------


def clean_specs(role: str, given: dict[str, str | None]) -> str | None:
    """The spec sheet for `role` as JSON: known keys only, blanks dropped."""
    kept = {}
    for key, _label, choices in SPEC_FIELDS.get(role, ()):
        value = " ".join((given.get(key) or "").split())[:80]
        if not value:
            continue
        if choices and value not in choices:
            raise SupplyError(f"{value!r} is not one of: {', '.join(choices)}.")
        kept[key] = value
    return json.dumps(kept, separators=(",", ":")) if kept else None


def _opt_text(value: str | None, limit: int) -> str | None:
    cleaned = " ".join((value or "").split())
    if len(cleaned) > limit:
        raise SupplyError(f"{cleaned[:24]!r}... is longer than {limit} characters.")
    return cleaned or None


def update_details(
    session: Session,
    ingredient: Ingredient,
    *,
    product_name: str | None = None,
    brand: str | None = None,
    barcode: str | None = None,
    package_g: float | None = None,
    notes: str | None = None,
    tag_label: str | None = None,
    specs: dict[str, str | None] | None = None,
    reorder_days: int | None = None,
    reorder_min_g: float | None = None,
) -> Ingredient:
    """Write the product's details. Everything given replaces what was there,
    so a blank clears it. None of this is on the scale's screen, so the
    scale's menu is not sent again."""
    code = normalise_barcode(barcode)
    clash = with_barcode(session, code)
    if clash is not None and clash is not ingredient:
        raise SupplyError(f"That barcode is already {clash.title}'s.")
    for label, grams in (("A package", package_g), ("The reorder weight", reorder_min_g)):
        if grams is not None and not 0 < grams <= 1_000_000:
            raise SupplyError(f"{label} weighs more than nothing and under a tonne.")
    days = 7 if reorder_days is None else reorder_days
    if not 0 <= days <= 365:
        raise SupplyError("Days of warning is between 0 and 365.")
    ingredient.product_name = _opt_text(product_name, PRODUCT_NAME_MAX)
    ingredient.brand = _opt_text(brand, 80)
    ingredient.barcode = code
    ingredient.package_g = package_g
    ingredient.notes = (notes or "").strip() or None
    ingredient.tag_label = _opt_text(tag_label, 24)
    ingredient.reorder_days = days
    ingredient.reorder_min_g = reorder_min_g
    if specs is not None:
        ingredient.specs = clean_specs(ingredient.role, specs)
    session.flush()
    return ingredient


# --- stock coming in ----------------------------------------------------------------


def log_event(
    session: Session,
    ingredient: Ingredient,
    kind: str,
    *,
    grams: float | None = None,
    packages: float | None = None,
    price: float | None = None,
    store: str | None = None,
    best_by: date | None = None,
    at: datetime | None = None,
    note: str | None = None,
    now: datetime | None = None,
) -> IngredientStockEvent:
    """Write one stock event down. A purchase given as packages alone weighs
    packages x `package_g`. A purchase or a count ends a low spell."""
    now = now or utcnow()
    if kind not in STOCK_KINDS:
        raise SupplyError(f"Not a kind of stock event: {kind}")
    if packages is not None and not 0 < packages <= 1000:
        raise SupplyError("How many packages is more than none and at most 1000.")
    if grams is None and kind == PURCHASE and packages is not None:
        if ingredient.package_g is None:
            raise SupplyError(
                f"How much is in one package of {ingredient.title}? Say the weight bought."
            )
        grams = packages * ingredient.package_g
    if grams is None:
        raise SupplyError("How much? A weight is needed.")
    if kind == ADJUST:
        if grams == 0 or abs(grams) > 1_000_000:
            raise SupplyError("A correction is some weight, plus or minus.")
    elif not 0 <= grams <= 1_000_000 or (kind == PURCHASE and grams == 0):
        raise SupplyError("That weight is not one a cupboard holds.")
    if price is not None and not 0 <= price <= 100_000:
        raise SupplyError("That is not a price.")
    event = IngredientStockEvent(
        ingredient_id=ingredient.id, kind=kind, grams=float(grams), packages=packages,
        price=price, store=_opt_text(store, 80), best_by=best_by,
        at=min(at or now, now), note=(note or "").strip() or None,
        # Said outright, not left to the default: a low spell is measured
        # from here on the same clock the alerts are made on.
        created_at=now,
    )
    session.add(event)
    session.flush()
    if kind in (PURCHASE, COUNT):
        _acknowledge(session, ingredient.id, now)
    return event


def events(session: Session, ingredient_id: int) -> list[IngredientStockEvent]:
    """A product's stock events, oldest first."""
    return list(session.scalars(
        select(IngredientStockEvent)
        .where(IngredientStockEvent.ingredient_id == ingredient_id)
        .order_by(IngredientStockEvent.at, IngredientStockEvent.id)
    ))


# --- stock going out: read, not written -----------------------------------------------

#: One use of a product: when, how many grams, and what used it.
Use = tuple[datetime, float, str]


def usage(session: Session) -> dict[int, list[Use]]:
    """Every use of every product the notebook knows of, oldest first."""
    out: dict[int, list[Use]] = defaultdict(list)
    jars = {jar.id: jar for jar in session.scalars(select(Jar))}
    shares: dict[int, list[tuple[int, float]]] = {}
    for jar in jars.values():
        rows = list(jar.feed_flours)
        whole = sum(row.grams for row in rows)
        if whole > 0 and any(row.ingredient_id for row in rows):
            shares[jar.id] = [
                (row.ingredient_id, row.grams / whole) for row in rows if row.ingredient_id
            ]
        elif jar.flour_ingredient_id:
            shares[jar.id] = [(jar.flour_ingredient_id, 1.0)]
    for fed in session.scalars(select(Feeding).order_by(Feeding.fed_at, Feeding.id)):
        what = f"feeding {jars[fed.jar_id].name}" if fed.jar_id in jars else "a feeding"
        for ingredient_id, grams in _flour_of(fed, shares.get(fed.jar_id, [])):
            out[ingredient_id].append((fed.fed_at, grams, what))
        if fed.water_ingredient_id and fed.water_g:
            out[fed.water_ingredient_id].append((fed.fed_at, fed.water_g, what))
    baked = session.execute(
        select(BakeIngredientUse, Bake)
        .join(Bake, Bake.id == BakeIngredientUse.bake_id)
        .where(Bake.archived.is_(False))
    )
    for use, bake in baked:
        out[use.ingredient_id].append((bake.at, use.grams, f"bake {bake.id}"))
    brewed = session.execute(
        select(BrewIngredientUse, Brew)
        .join(Brew, Brew.id == BrewIngredientUse.brew_id)
        .where(Brew.archived.is_(False))
    )
    for use, brew in brewed:
        out[use.ingredient_id].append((brew.at, use.grams, f"kvas {brew.id}"))
    curdled = session.execute(
        select(CheeseIngredientUse, Cheese)
        .join(Cheese, Cheese.id == CheeseIngredientUse.cheese_id)
        .where(Cheese.archived.is_(False))
    )
    for use, cheese in curdled:
        out[use.ingredient_id].append((cheese.at, use.grams, cheese.label.lower()))
    for uses in out.values():
        uses.sort(key=lambda use: use[0])
    return out


def _tapped_flours(fed: Feeding) -> tuple[dict[int, float], bool]:
    """What a station feed's flour taps say: grams by supply, and whether
    every flour that went in was tapped. Nothing, for a feed that was typed
    or that predates the tap being written down."""
    if not fed.scale_log:
        return {}, False
    try:
        parts = json.loads(fed.scale_log).get("components") or []
    except (ValueError, AttributeError):
        return {}, False
    flours = [p for p in parts if isinstance(p, dict) and p.get("role") == "flour"]
    tapped: dict[int, float] = defaultdict(float)
    for part in flours:
        which, grams = part.get("ingredient_id"), part.get("g")
        if isinstance(which, int) and isinstance(grams, int | float) and grams > 0:
            tapped[which] += float(grams)
    return dict(tapped), bool(flours) and len(tapped) > 0 and all(
        isinstance(p.get("ingredient_id"), int) for p in flours
    )


def _flour_of(fed: Feeding, usual: list[tuple[int, float]]) -> list[tuple[int, float]]:
    """Which supplies a feeding's flour came out of, as (ingredient, grams).

    Tapped flour is charged to the supply that was tapped: all of
    `flour_g` when every flour was (shared by what each weighed, for a
    blend). What was not tapped is shared among the jar's `usual` flours,
    leaving out any that a tap has already accounted for."""
    if not fed.flour_g:
        return []
    tapped, complete = _tapped_flours(fed)
    weighed = sum(tapped.values())
    if complete and weighed > 0:
        return [(which, fed.flour_g * grams / weighed) for which, grams in tapped.items()]
    out = list(tapped.items())
    rest = fed.flour_g - weighed
    if rest > 0:
        others = [(which, share) for which, share in usual if which not in tapped] or usual
        whole = sum(share for _, share in others)
        out += [(which, rest * share / whole) for which, share in others] if whole > 0 else []
    return out


# --- what is on hand ---------------------------------------------------------------------


@dataclass(frozen=True)
class Stock:
    """One product's cupboard, worked out now."""

    tracked: bool                 # it has a stock event; else nothing below means much
    on_hand_g: float = 0.0
    daily_g: float | None = None  # how fast it goes, or None when nothing says
    days_left: float | None = None
    low: bool = False
    since: datetime | None = None  # when the sum last started: the last count
    last_in: datetime | None = None  # the last purchase or count: where a low spell ends
    best_by: date | None = None

    @property
    def fill(self) -> float:
        """How full the bar is drawn, 0..1: against a month's use, or against
        nothing at all when the rate is unknown."""
        if not self.tracked or self.on_hand_g <= 0:
            return 0.0
        if self.days_left is None:
            return 1.0
        return max(0.04, min(1.0, self.days_left / 30.0))


def _rate(uses: list[Use], now: datetime) -> float | None:
    """Grams a day: over the last `RATE_DAYS`, else over everything logged."""
    past = [use for use in uses if use[0] <= now]
    if not past:
        return None
    window = now - timedelta(days=RATE_DAYS)
    recent = [use for use in past if use[0] >= window]
    if len(recent) >= RATE_MIN_USES:
        return sum(use[1] for use in recent) / RATE_DAYS
    days = max(1.0, (now - past[0][0]).total_seconds() / 86400)
    return sum(use[1] for use in past) / days


def stock_from(
    ingredient: Ingredient,
    happened: list[IngredientStockEvent],
    uses: list[Use],
    now: datetime,
) -> Stock:
    if not happened:
        return Stock(tracked=False)
    counts = [e for e in happened if e.kind == COUNT]
    base = counts[-1] if counts else None
    since = base.at if base is not None else happened[0].at
    on_hand = base.grams if base is not None else 0.0
    for event in happened:
        if event.kind == COUNT or (base is not None and (event.at, event.id) <= (base.at, base.id)):
            continue
        on_hand += event.grams
    # A count is "what was left then": only what was used after it comes
    # off. With no count, everything from the first purchase on does.
    on_hand -= sum(
        grams for at, grams, _ in uses
        if (at > since if base is not None else at >= since) and at <= now
    )
    on_hand = max(0.0, on_hand)
    daily = _rate(uses, now)
    days_left = on_hand / daily if daily else None
    low = (days_left is not None and days_left <= ingredient.reorder_days) or (
        ingredient.reorder_min_g is not None and on_hand <= ingredient.reorder_min_g
    )
    came_in = [e for e in happened if e.kind in (PURCHASE, COUNT)]
    dated = [e.best_by for e in happened if e.kind == PURCHASE and e.best_by]
    return Stock(
        tracked=True, on_hand_g=on_hand, daily_g=daily, days_left=days_left, low=low,
        since=since,
        last_in=max((e.created_at for e in came_in), default=None),
        best_by=dated[-1] if dated else None,
    )


def stock_of(session: Session, ingredient: Ingredient, now: datetime | None = None) -> Stock:
    return stock_from(
        ingredient, events(session, ingredient.id),
        usage(session).get(ingredient.id, []), now or utcnow(),
    )


def all_stock(session: Session, now: datetime | None = None) -> dict[int, Stock]:
    """Every live product's stock, in two queries and a pass over the usage."""
    now = now or utcnow()
    by_product: dict[int, list[IngredientStockEvent]] = defaultdict(list)
    for event in session.scalars(
        select(IngredientStockEvent).order_by(IngredientStockEvent.at, IngredientStockEvent.id)
    ):
        by_product[event.ingredient_id].append(event)
    used = usage(session) if by_product else {}
    return {
        ingredient.id: stock_from(
            ingredient, by_product.get(ingredient.id, []), used.get(ingredient.id, []), now
        )
        for ingredient in ingredient_service.all_ingredients(session)
    }


def history(session: Session, ingredient: Ingredient, now: datetime | None = None) -> list[dict]:
    """Stock events and uses together, newest first, for the product's page."""
    now = now or utcnow()
    rows = [
        {"at": e.at, "kind": e.kind, "grams": e.grams, "event": e, "what": None}
        for e in events(session, ingredient.id)
    ]
    rows += [
        {"at": at, "kind": "used", "grams": -grams, "event": None, "what": what}
        for at, grams, what in usage(session).get(ingredient.id, [])
        if at <= now
    ]
    return sorted(rows, key=lambda row: row["at"], reverse=True)


# --- running low -------------------------------------------------------------------------


def _acknowledge(session: Session, ingredient_id: int, now: datetime) -> int:
    done = 0
    for alert in session.scalars(select(Alert).where(
        Alert.ingredient_id == ingredient_id, Alert.acknowledged_at.is_(None)
    )):
        alert.acknowledged_at = now
        done += 1
    session.flush()
    return done


def reconcile_alerts(session: Session, now: datetime, result: ReconcileResult) -> None:
    """One alert for each product that is low, once per low spell.

    A spell begins when the product is first seen low after its last
    purchase or count, and that is the only time an alert is made: one that
    was dismissed is not made again by the next tick. A product that is no
    longer low (or is put away) has its alert taken down."""
    stocks = all_stock(session, now)
    live = {
        alert.ingredient_id: alert
        for alert in session.scalars(select(Alert).where(
            Alert.ingredient_id.is_not(None), Alert.acknowledged_at.is_(None)
        ))
    }
    for ingredient_id, alert in live.items():
        stock = stocks.get(ingredient_id)
        if stock is None or not stock.low:
            alert.acknowledged_at = now
            result.dropped += 1
    for ingredient_id, stock in stocks.items():
        if not stock.low or ingredient_id in live:
            continue
        spell = stock.last_in or stock.since
        already = session.scalars(select(Alert.id).where(
            Alert.ingredient_id == ingredient_id,
            Alert.kind == AlertKind.REORDER,
            Alert.created_at >= spell,
        )).first()
        if already is not None:
            continue
        alert = Alert(
            ingredient_id=ingredient_id, kind=AlertKind.REORDER,
            due_at=now, fired_at=now, created_at=now,
        )
        session.add(alert)
        session.flush()
        result.created.append(alert)
        result.fired.append(alert)


def low_sentence(alert: Alert) -> str | None:
    """How low, in a sentence, for a notification. None when it cannot say."""
    session = object_session(alert)
    if session is None or alert.ingredient is None:
        return None
    stock = stock_of(session, alert.ingredient)
    if not stock.tracked:
        return None
    left = f"{round(stock.on_hand_g)} g left"
    if stock.days_left is None:
        return f"{left}."
    return f"{left}, about {days_words(stock.days_left)}."


def days_words(days: float) -> str:
    if days < 1:
        return "less than a day"
    whole = round(days)
    return "1 day" if whole == 1 else f"{whole} days"


# --- bakes ---------------------------------------------------------------------------------


def _norm(name: str | None) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).split())


@dataclass(frozen=True)
class BakeLine:
    """One line of a bake's scaled recipe, and the supply it came from."""

    line: int
    name: str
    role: str
    grams: float
    ingredient_id: int | None  # the match, or what was chosen; None: left alone


def match(session: Session, name: str) -> Ingredient | None:
    """The supply a recipe line means: the same name, exactly, once case
    and punctuation are put aside. Never a guess."""
    wanted = _norm(name)
    if not wanted:
        return None
    for ingredient in ingredient_service.all_ingredients(session):
        if wanted in (_norm(ingredient.name), _norm(ingredient.product_name)):
            return ingredient
    return None


def bake_lines(session: Session, bake: Bake) -> list[BakeLine]:
    """The bake's scaled lines, each with the supply written down for it,
    or, where nothing is written yet, the one its name matches. Levain is
    not a supply: it is made of flour and water that feedings account for."""
    from app.services import bakes as bake_service

    scaled = bake_service.scaled(bake)
    if scaled is None:
        return []
    saved = {
        use.line: use.ingredient_id
        for use in session.scalars(
            select(BakeIngredientUse).where(BakeIngredientUse.bake_id == bake.id)
        )
    }
    out = []
    for at, each in enumerate(scaled.ingredients):
        if each.role is IngredientRole.LEVAIN or each.grams <= 0:
            continue
        if saved:
            chosen = saved.get(at)
        else:
            found = match(session, each.name)
            chosen = found.id if found is not None else None
        out.append(BakeLine(at, each.name, each.role.value, each.grams, chosen))
    return out


def set_bake_uses(session: Session, bake: Bake, chosen: dict[int, int | None]) -> int:
    """Write down which supply each line came from: `chosen` is line ->
    ingredient id, None for a line left alone. Replaces what was there."""
    for old in session.scalars(
        select(BakeIngredientUse).where(BakeIngredientUse.bake_id == bake.id)
    ):
        session.delete(old)
    session.flush()
    kept = 0
    for line in bake_lines(session, bake):
        ingredient = ingredient_service.get(session, chosen.get(line.line))
        if ingredient is None:
            continue
        session.add(BakeIngredientUse(
            bake_id=bake.id, ingredient_id=ingredient.id, line=line.line,
            name=line.name[:120], grams=line.grams,
        ))
        kept += 1
    session.flush()
    return kept


def match_bake(session: Session, bake: Bake) -> int:
    """At a bake's creation: write down every line whose name matches a
    supply exactly. The rest wait for the baker ("What did you use?")."""
    return set_bake_uses(
        session, bake, {line.line: line.ingredient_id for line in bake_lines(session, bake)}
    )


# --- water for a feeding ---------------------------------------------------------------------


def waters(session: Session) -> list[Ingredient]:
    return [i for i in ingredient_service.all_ingredients(session) if i.role == "water"]


def water_for(session: Session, jar_id: int) -> Ingredient | None:
    """The water this jar's next feed is expected to use: what its last
    feed used, if that is still in the list; else the first water there is."""
    last = session.scalars(
        select(Feeding.water_ingredient_id)
        .where(Feeding.jar_id == jar_id, Feeding.water_ingredient_id.is_not(None))
        .order_by(Feeding.fed_at.desc(), Feeding.id.desc())
        .limit(1)
    ).first()
    found = ingredient_service.get(session, last)
    if found is not None and not found.archived and found.role == "water":
        return found
    return ingredient_service.water(session)


# --- the fob ---------------------------------------------------------------------------------

#: The colours a fob is likely to be called, as the chip is painted.
FOB_COLORS = {
    "red": "#c8372d", "orange": "#e07b24", "yellow": "#e3b91c", "green": "#3f8f4f",
    "blue": "#3b6fb5", "purple": "#7b4fa3", "pink": "#d86a9c", "white": "#f4f1ea",
    "black": "#2a2622", "grey": "#8c8780", "gray": "#8c8780", "brown": "#7a4a22",
}


def fob_color(label: str | None) -> str | None:
    """The colour named in a fob's label ("red fob"), or None: the chip is
    then drawn plain. Only ever one of the values above, never the text."""
    for word in re.findall(r"[a-z]+", (label or "").lower()):
        if word in FOB_COLORS:
            return FOB_COLORS[word]
    return None
