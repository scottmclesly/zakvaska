"""Ingredients: the list, their tags, and keeping the scale's menu in step.

The scale has a food menu of its own, stepped through with its arrow keys
and shown by name on its screen. That menu is this list (`Ingredient`, in
`position` order). Two commands reach the scale, both through the counter
node, which will pass on these two and nothing else:

- `0x4440` replaces the menu, ten foods a page. Sent whenever the list
  changes, the next time the scale is awake to hear it.
- `0x4444` sets the food the scale shows as being weighed: the feeding
  station sends it when an ingredient's tag is tapped.

Both carry eleven nutrition figures per 100 g. By default they are sent as
zeros: on the scale they are a table of calories and fat beside a jar of
starter, which is noise. `SEND_FIGURES_KEY` turns the real ones on.

The byte layouts are in docs/cosori-protocol.md, "Display commands".
"""

from __future__ import annotations

import hashlib
import threading

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ingredient import FIGURES, NAME_MAX, Ingredient
from app.services import scale_live, settings_store

CMD_SET_ALL_FOODS = 0x4440
CMD_SET_FOOD = 0x4444
FOODS_PER_PAGE = 10
#: What the scale's menu holds.
MAX_ON_SCALE = 50

#: Setting: "1" sends each ingredient's real figures; anything else, zeros.
SEND_FIGURES_KEY = "scale_food_figures"
#: Setting: a digest of the menu as last sent, so it is sent once per change.
SYNCED_KEY = "scale_foods_synced"

ROLES = ("flour", "water", "levain", "salt", "sweetener", "fat", "other")


class IngredientError(ValueError):
    """Not a thing that can be done to the list."""


# --- the list ----------------------------------------------------------------


def all_ingredients(session: Session, *, include_archived: bool = False) -> list[Ingredient]:
    query = select(Ingredient).order_by(Ingredient.position, Ingredient.id)
    if not include_archived:
        query = query.where(Ingredient.archived.is_(False))
    return list(session.scalars(query))


def get(session: Session, ingredient_id: int | None) -> Ingredient | None:
    return session.get(Ingredient, ingredient_id) if ingredient_id is not None else None


def by_name(session: Session, name: str | None) -> Ingredient | None:
    """The ingredient called `name`, whatever its capitals. Archived ones too:
    a flour that is out of the cupboard is still what the bag says."""
    wanted = (name or "").strip().lower()
    if not wanted:
        return None
    for ingredient in all_ingredients(session, include_archived=True):
        if ingredient.name.lower() == wanted:
            return ingredient
    return None


def with_tag(session: Session, uid: str) -> Ingredient | None:
    return session.scalars(
        select(Ingredient).where(Ingredient.nfc_uid == uid, Ingredient.archived.is_(False))
    ).first()


def water(session: Session) -> Ingredient | None:
    """What goes in at the water step: the first ingredient that is water."""
    return next((i for i in all_ingredients(session) if i.role == "water"), None)


def _clean_name(session: Session, name: str | None, *, but_not: Ingredient | None = None) -> str:
    cleaned = " ".join((name or "").split())
    if not cleaned:
        raise IngredientError("An ingredient needs a name.")
    if len(cleaned) > NAME_MAX:
        raise IngredientError(f"The scale shows {NAME_MAX} characters: {cleaned!r} is too long.")
    clash = by_name(session, cleaned)
    if clash is not None and clash is not but_not:
        raise IngredientError(f"There is already an ingredient called {clash.name}.")
    return cleaned


def create(session: Session, *, name: str | None, role: str = "other") -> Ingredient:
    ingredient = Ingredient(
        name=_clean_name(session, name),
        role=role if role in ROLES else "other",
        position=max((i.position for i in all_ingredients(session, include_archived=True)), default=0) + 1,
    )
    session.add(ingredient)
    session.flush()
    mark_changed()
    return ingredient


def update(
    session: Session,
    ingredient: Ingredient,
    *,
    name: str | None = None,
    role: str | None = None,
    figures: dict[str, float] | None = None,
) -> Ingredient:
    if name is not None:
        ingredient.name = _clean_name(session, name, but_not=ingredient)
    if role is not None:
        ingredient.role = role if role in ROLES else "other"
    for key, value in (figures or {}).items():
        if key not in FIGURES:
            raise IngredientError(f"Not a figure the scale takes: {key}")
        if value < 0 or value > 1_000_000:
            raise IngredientError(f"{key} must be between 0 and a million.")
        setattr(ingredient, key, float(value))
    session.flush()
    mark_changed()
    return ingredient


def set_archived(session: Session, ingredient: Ingredient, archived: bool) -> None:
    """Out of the list and off the scale, or back. Never deleted: a feeding
    in the notebook may name it. Its tag is freed for another container."""
    ingredient.archived = archived
    if archived:
        ingredient.nfc_uid = None
    session.flush()
    mark_changed()


def move(session: Session, ingredient: Ingredient, up: bool) -> None:
    """One place earlier or later in the list, and so on the scale."""
    order = all_ingredients(session)
    at = order.index(ingredient)
    other = at - 1 if up else at + 1
    if not 0 <= other < len(order):
        return
    order[at], order[other] = order[other], order[at]
    for place, each in enumerate(order, start=1):
        each.position = place
    session.flush()
    mark_changed()


def move_in_role(session: Session, ingredient: Ingredient, up: bool) -> None:
    """Past the nearest ingredient of the same role, in that direction. The
    supplies page lists by role, so that is the one it is seen to pass; on
    the scale it moves past everything in between as well."""
    order = all_ingredients(session)
    at = order.index(ingredient)
    span = range(at - 1, -1, -1) if up else range(at + 1, len(order))
    other = next((i for i in span if order[i].role == ingredient.role), None)
    if other is None:
        return
    order.insert(other, order.pop(at))
    for place, each in enumerate(order, start=1):
        each.position = place
    session.flush()
    mark_changed()


# --- what goes to the scale -----------------------------------------------------


def send_figures(session: Session) -> bool:
    return settings_store.get_setting(session, SEND_FIGURES_KEY) == "1"


def _figure_bytes(figures: dict[str, float] | None) -> bytes:
    out = bytearray()
    for key in FIGURES:
        tenths = max(0, round(float((figures or {}).get(key, 0.0)) * 10))
        out += min(tenths, 0xFFFFFF).to_bytes(3, "little")
    return bytes(out)


def food_payload(name: str, figures: dict[str, float] | None = None) -> bytes:
    """`0x4444`: one length byte, the name in UTF-8, the eleven figures."""
    text = name[:NAME_MAX].encode("utf-8")
    return bytes([len(text)]) + text + _figure_bytes(figures)


def menu_pages(foods: list[tuple[str, dict[str, float] | None]]) -> list[bytes]:
    """`0x4440`: the pages that replace the scale's menu with `foods`."""
    foods = foods[:MAX_ON_SCALE]
    pages = [foods[i:i + FOODS_PER_PAGE] for i in range(0, len(foods), FOODS_PER_PAGE)] or [[]]
    out = []
    for p, page in enumerate(pages):
        body = bytearray([p + 1, len(pages), len(page)])
        for i, (name, figures) in enumerate(page):
            text = name[:NAME_MAX].encode("utf-8")
            body += bytes([p * FOODS_PER_PAGE + i + 1, len(text)]) + text
            body += (1000).to_bytes(3, "little")  # the figures are per 100.0 g
            body += _figure_bytes(figures)
        out.append(bytes(body))
    return out


def command(opcode: int, payload: bytes) -> str:
    """The line the bridge passes to the counter node, which passes it on.

    It ends with the sum of the payload's bytes. A page of the menu is a
    thousand characters over USB serial, and a line that arrives damaged
    must be refused by the node, not sent to the scale as half a menu."""
    return f"send {opcode:04x} {payload.hex()} {sum(payload) & 0xFF:02x}"


def show_command(session: Session, ingredient: Ingredient | None) -> str:
    """Put `ingredient` on the scale's screen, or with None, take it off."""
    if ingredient is None:
        return command(CMD_SET_FOOD, food_payload(""))
    figures = ingredient.figures() if send_figures(session) else None
    return command(CMD_SET_FOOD, food_payload(ingredient.name, figures))


def menu_commands(session: Session) -> list[str]:
    real = send_figures(session)
    foods = [(i.name, i.figures() if real else None) for i in all_ingredients(session)]
    return [command(CMD_SET_ALL_FOODS, page) for page in menu_pages(foods)]


# --- keeping the scale's menu in step ---------------------------------------------

_lock = threading.Lock()
#: True: look at the list again the next time the scale is listening. It
#: starts true so a restart checks once, which costs one read of a setting.
_check = True
#: After the scale refuses the menu, it is not offered it again before this
#: (on the hub's clock): readings arrive five a second, and so would retries.
_not_before = float("-inf")
RETRY_S = 60.0
#: A menu sent and not yet answered: [pages still to be acknowledged, the
#: hub time by which they must be]. Unanswered, it is sent again later.
_awaiting: list[float] | None = None
ANSWER_S = 15.0


def mark_changed() -> None:
    """The list, or how it is sent, has changed."""
    global _check, _not_before, _awaiting
    with _lock:
        _check = True
        _awaiting = None
        _not_before = float("-inf")  # a change made by hand is worth trying at once


def sync_if_needed(session: Session, hub: scale_live.Hub | None = None) -> bool:
    """Send the menu to the scale if it differs from what was last sent.

    Called when a live reading arrives, which is when the scale can hear.
    Cheap when there is nothing to do. Returns True if it queued the menu.
    """
    global _check, _awaiting
    hub = hub or scale_live.hub
    with _lock:
        overdue = _awaiting is not None and hub.now() > _awaiting[1]
    if overdue:
        # Sent, and the scale never said it had it: a line lost on the way.
        menu_refused(session, hub)
        return False
    with _lock:
        if not _check or _awaiting is not None or hub.now() < _not_before:
            return False
        _check = False
    if not all_ingredients(session):
        # A notebook with no ingredients has nothing to say about the scale's
        # menu, and must not empty it.
        return False
    commands = menu_commands(session)
    digest = hashlib.sha256("\n".join(commands).encode()).hexdigest()[:32]
    if settings_store.get_setting(session, SYNCED_KEY) == digest:
        return False
    for line in commands:
        hub.send(line)
    # Not written down as sent until the scale has answered every page
    # (`menu_ack`): the digest waits here with the count.
    with _lock:
        _awaiting = [len(commands), hub.now() + ANSWER_S, digest]
    return True


def menu_ack(session: Session, ok: bool, hub: scale_live.Hub | None = None) -> None:
    """The scale answered one page of the menu, or the node could not pass it."""
    global _awaiting
    if not ok:
        return menu_refused(session, hub)
    with _lock:
        if _awaiting is None:
            return
        _awaiting[0] -= 1
        done = _awaiting[0] <= 0
        digest = _awaiting[2]
        if done:
            _awaiting = None
    if done:
        settings_store.set_setting(session, SYNCED_KEY, digest)
        session.commit()


def menu_refused(session: Session, hub: scale_live.Hub | None = None) -> None:
    """The scale, or the node, did not take a page: send it all again later."""
    global _check, _not_before, _awaiting
    settings_store.set_setting(session, SYNCED_KEY, "")
    session.commit()
    with _lock:
        _check = True
        _awaiting = None
        _not_before = (hub or scale_live.hub).now() + RETRY_S
