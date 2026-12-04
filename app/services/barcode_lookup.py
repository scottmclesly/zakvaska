"""Looking a barcode up: what a product is called and what is in the bag.

The third thing the server ever calls out for, after the phone push and
the heater plug, and like them the baker's to switch off (`LOOKUP_KEY`,
on by default: scanning an unknown barcode is the press that asks). It is
asked only for a barcode the notebook has never seen, and only until a
product is saved with it: the answer goes on the product as `lookup_json`
and that barcode is never looked up again.

Two free services, in this order:

- **Open Food Facts** (`world.openfoodfacts.org`, data under the ODbL):
  name, brand, package weight and nutrition per 100 g.
- **UPCitemdb**'s trial endpoint: name and brand, no key, about a hundred
  requests a day from one address. A 429 from it is simply "nothing found".

Nothing here writes to the notebook. A lookup fills in a form that the
baker reads and saves, or does not. Plain `urllib` with a short timeout;
every failure is "nothing found", because a cupboard must work offline.
`http_get` is the one function that touches the network, and the one a
test replaces: nothing in the suite may reach either service.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import urllib.error
import urllib.request
from collections import OrderedDict
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app import __version__
from app.models.ingredient import FIGURES, NAME_MAX
from app.services import settings_store, tls

log = logging.getLogger("zakvaska.lookup")

#: Setting: "0" keeps every lookup at home. Anything else, they are made.
LOOKUP_KEY = "barcode_lookup"
TIMEOUT_S = 4
#: Where this project lives, said in the User-Agent so a service that
#: minds can find who is asking.
PROJECT_URL = "https://hackaday.io/project/207460-zakvaska-a-lab-notebook-for-sourdough-starters"

OFF, UPCITEMDB = "Open Food Facts", "UPCitemdb"
OFF_URL = "https://world.openfoodfacts.org/api/v2/product/{code}.json"
UPCITEMDB_URL = "https://api.upcitemdb.com/prod/trial/lookup?upc={code}"
OFF_CREDIT = "Data from Open Food Facts (openfoodfacts.org), under the Open Database License."

#: An answer is this big at most; more is not a product record.
MAX_BYTES = 2_000_000


def user_agent() -> str:
    return f"Zakvaska/{__version__}" + (f" (+{PROJECT_URL})" if PROJECT_URL else "")


def enabled(session: Session) -> bool:
    return settings_store.get_setting(session, LOOKUP_KEY) != "0"


@dataclass(frozen=True)
class Found:
    """What a service said about a barcode, as the review form wants it."""

    source: str
    raw: str                      # the answer exactly as it came
    product_name: str | None = None
    brand: str | None = None
    package_g: float | None = None
    figures: dict[str, float] = field(default_factory=dict)

    @property
    def credit(self) -> str | None:
        return OFF_CREDIT if self.source == OFF else None

    @property
    def scale_name(self) -> str:
        """A first go at the 20 characters the scale shows."""
        return " ".join((self.product_name or "").split())[:NAME_MAX].strip()


def http_get(url: str, headers: dict[str, str], timeout: float) -> tuple[int, bytes]:
    """The one function that touches the network. Tests replace it.
    Returns the status and the body; raises OSError when there is no answer."""
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(  # noqa: S310
            request, timeout=timeout, context=tls.context()
        ) as response:
            return response.status, response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def _ask(url: str) -> dict | None:
    """The JSON at `url`, or None for anything else at all."""
    try:
        status, body = http_get(
            url, {"User-Agent": user_agent(), "Accept": "application/json"}, TIMEOUT_S
        )
    except (OSError, ValueError) as exc:
        log.info("barcode lookup got no answer: %s", type(exc).__name__)
        return None
    if status != 200 or len(body) > MAX_BYTES:
        return None  # 404 is "never heard of it"; 429 is "not today"
    try:
        read = json.loads(body)
    except ValueError:
        return None
    return read if isinstance(read, dict) else None


# --- reading the answers ----------------------------------------------------------

_UNIT_G = {"g": 1.0, "kg": 1000.0, "mg": 0.001, "oz": 28.3495, "lb": 453.592, "lbs": 453.592,
           "ml": 1.0, "cl": 10.0, "l": 1000.0, "fl oz": 29.5735}
_QUANTITY = re.compile(r"(\d+(?:[.,]\d+)?)\s*(fl\.? ?oz|kg|mg|g|lbs?|oz|ml|cl|l)\b", re.I)


def _number(value: object) -> float | None:
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return number if 0 <= number < 1e7 else None


def package_grams(quantity: object, amount: object = None, unit: object = None) -> float | None:
    """The net weight of one package. `amount` and `unit` are the tidy pair
    Open Food Facts sometimes has; `quantity` is the words off the label
    ("5 lb (2.27 kg)"), whose first weight is taken. A litre is a kilogram:
    this is for water and oil in a kitchen, not for chemistry."""
    number, scale = _number(amount), _UNIT_G.get(str(unit or "").strip().lower())
    if number and scale:
        return round(number * scale, 1)
    found = _QUANTITY.search(str(quantity or ""))
    if not found:
        return None
    number = _number(found.group(1))
    scale = _UNIT_G[re.sub(r"\.", "", found.group(2).lower()).replace("floz", "fl oz")]
    return round(number * scale, 1) if number else None


#: Our figure -> Open Food Facts' nutriment, and what to multiply it by:
#: it gives everything in grams per 100 g, and the scale's last three are
#: in milligrams.
_OFF_FIGURES = {
    "calories": ("energy-kcal_100g", 1), "protein": ("proteins_100g", 1),
    "fat": ("fat_100g", 1), "saturated_fat": ("saturated-fat_100g", 1),
    "trans_fat": ("trans-fat_100g", 1), "carbs": ("carbohydrates_100g", 1),
    "fiber": ("fiber_100g", 1), "sugars": ("sugars_100g", 1),
    "cholesterol": ("cholesterol_100g", 1000), "sodium": ("sodium_100g", 1000),
    "iron": ("iron_100g", 1000),
}
assert set(_OFF_FIGURES) == set(FIGURES)


def _text(value: object, limit: int) -> str | None:
    cleaned = " ".join(str(value or "").split())[:limit].strip()
    return cleaned or None


def read_off(answer: dict, raw: str) -> Found | None:
    product = answer.get("product")
    if answer.get("status") != 1 or not isinstance(product, dict):
        return None
    nutriments = product.get("nutriments") if isinstance(product.get("nutriments"), dict) else {}
    figures = {}
    for ours, (theirs, times) in _OFF_FIGURES.items():
        number = _number(nutriments.get(theirs))
        if number is not None:
            figures[ours] = round(number * times, 2)
    return Found(
        source=OFF, raw=raw,
        product_name=_text(product.get("product_name"), 120),
        brand=_text(str(product.get("brands") or "").split(",")[0], 80),
        package_g=package_grams(
            product.get("quantity"), product.get("product_quantity"),
            product.get("product_quantity_unit"),
        ),
        figures=figures,
    )


def read_upcitemdb(answer: dict, raw: str) -> Found | None:
    items = answer.get("items")
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        return None
    item = items[0]
    return Found(
        source=UPCITEMDB, raw=raw,
        product_name=_text(item.get("title"), 120),
        brand=_text(item.get("brand"), 80),
        package_g=package_grams(item.get("size") or item.get("weight")),
    )


# --- asking, once -----------------------------------------------------------------

#: What has been asked since the app started, by barcode: the answer, or
#: None for "nothing". It is what carries an answer from the lookup to the
#: saving of the form, and what stops a second scan asking a second time.
_cache: OrderedDict[str, Found | None] = OrderedDict()
_lock = threading.Lock()
CACHE_MAX = 200


def forget() -> None:
    with _lock:
        _cache.clear()


def remembered(code: str | None) -> Found | None:
    with _lock:
        return _cache.get(code or "")


def lookup(session: Session, code: str) -> Found | None:
    """What the world knows about `code` (normalised), or None. Never raises."""
    if not enabled(session):
        return None
    with _lock:
        if code in _cache:
            return _cache[code]
    found = None
    answer = _ask(OFF_URL.format(code=code))
    if answer is not None:
        found = read_off(answer, json.dumps(answer, separators=(",", ":")))
    if found is None:
        # It knows UPCs as twelve digits; ours are kept as thirteen.
        short = code[1:] if len(code) == 13 and code.startswith("0") else code
        answer = _ask(UPCITEMDB_URL.format(code=short))
        if answer is not None:
            found = read_upcitemdb(answer, json.dumps(answer, separators=(",", ":")))
    with _lock:
        _cache[code] = found
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)
    return found
