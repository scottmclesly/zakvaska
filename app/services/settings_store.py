"""User settings, stored one row per key."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.enums import BakeMethod
from app.models.setting import (
    DEFAULT_SETTINGS,
    FEEDS_PER_DAY_CHOICES,
    FOLD_EVERY_CHOICES,
    FOLD_SETS_CHOICES,
    LID_OFF_CHOICES,
    SAMPLE_BULK_CHOICES,
    SAMPLE_LEVAIN_CHOICES,
    PREHEAT_OVEN_CHOICES,
    PREHEAT_POT_CHOICES,
    RIBBON_SPAN_CHOICES,
    Setting,
)


def get_setting(session: Session, key: str) -> str | None:
    row = session.get(Setting, key)
    if row is not None:
        return row.value
    return DEFAULT_SETTINGS.get(key)


def set_setting(session: Session, key: str, value: str) -> None:
    row = session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value
    session.flush()


def all_settings(session: Session) -> dict[str, str]:
    stored = {s.key: s.value for s in session.scalars(select(Setting))}
    return {**DEFAULT_SETTINGS, **stored}


def temp_unit(session: Session) -> str:
    return (get_setting(session, "temp_unit") or "F").upper()


def weight_unit(session: Session) -> str:
    """How to show a weight: grams, US cups or US ounces and pounds."""
    from app.services.measures import METRIC, UNIT_CYCLE

    stored = get_setting(session, "weight_unit") or METRIC
    return stored if stored in UNIT_CYCLE else METRIC


def volume_unit(session: Session) -> str:
    """How to show a volume of milk or kvas: litres or US gallons. Until it
    is picked it goes with the temperature: a °F kitchen buys gallons."""
    from app.services.measures import GALLON, LITRE, VOLUME_CYCLE

    stored = get_setting(session, "volume_unit")
    if stored in VOLUME_CYCLE:
        return stored
    return GALLON if temp_unit(session) == "F" else LITRE


# --- Timing settings ----------------------------------------------------
#
# Each one reads back as the type it means, falling back to the default when
# the stored value is missing or has been hand-edited into nonsense. A bad
# row in here must not take a page down.


def _int_setting(session: Session, key: str, choices: tuple[int, ...]) -> int:
    default = int(DEFAULT_SETTINGS[key])
    try:
        value = int(get_setting(session, key) or default)
    except (TypeError, ValueError):
        return default
    return value if value in choices else default


def feeds_per_day(session: Session) -> int:
    """How many feeds a day an active jar gets by default."""
    return _int_setting(session, "feeds_per_day", FEEDS_PER_DAY_CHOICES)


def ribbon_span_h(session: Session) -> int:
    """How many hours of timeline the ribbon shows at once."""
    return _int_setting(session, "ribbon_span_h", RIBBON_SPAN_CHOICES)


def default_ferment_temp_c(session: Session) -> float:
    """What to assume a jar is sitting at when the feeding did not say."""
    default = float(DEFAULT_SETTINGS["default_ferment_temp_c"])
    try:
        return float(get_setting(session, "default_ferment_temp_c") or default)
    except (TypeError, ValueError):
        return default


def preheat_pot_min(session: Session) -> int:
    """How long a cast-iron pot gets in the oven before the loaf goes in."""
    return _int_setting(session, "preheat_pot_min", PREHEAT_POT_CHOICES)


def preheat_oven_min(session: Session) -> int:
    """The same heads-up for a bake with no pot to bring up to temperature."""
    return _int_setting(session, "preheat_oven_min", PREHEAT_OVEN_CHOICES)


def fold_sets(session: Session) -> int:
    """How many sets of stretch-and-folds to remind about. 0 is none."""
    return _int_setting(session, "fold_sets", FOLD_SETS_CHOICES)


def fold_every_min(session: Session) -> int:
    """Minutes from one set of folds to the next."""
    return _int_setting(session, "fold_every_min", FOLD_EVERY_CHOICES)


def lid_stays_on_min(session: Session) -> int:
    """The setting itself: minutes the lid stays on a pot. 0 is no reminder."""
    return _int_setting(session, "lid_off_after_min", LID_OFF_CHOICES)


def sample_bulk_pct(session: Session) -> int:
    """How far a sample rises for a bulk ferment to be done. 0 is not watched."""
    return _int_setting(session, "sample_bulk_pct", SAMPLE_BULK_CHOICES)


def sample_levain_pct(session: Session) -> int:
    """The same for a levain's rise."""
    return _int_setting(session, "sample_levain_pct", SAMPLE_LEVAIN_CHOICES)


def lid_off_after_min(session: Session, method: BakeMethod) -> int | None:
    """The same for one bake. None where there is no lid to lift."""
    if method is not BakeMethod.DUTCH_OVEN:
        return None
    return lid_stays_on_min(session) or None


def preheat_lead_min(session: Session, method: BakeMethod) -> int | None:
    """How long before the bake step the oven wants turning on.

    None for the bread maker, which heats itself as part of its own program:
    there is nothing to be reminded of, and an alert that says to preheat
    something would be wrong rather than merely unnecessary.
    """
    if method is BakeMethod.DUTCH_OVEN:
        return preheat_pot_min(session)
    if method is BakeMethod.OVEN:
        return preheat_oven_min(session)
    return None


def jar_feeds_per_day(session: Session, jar) -> int:
    """This jar's rhythm: its own if it has one, otherwise the app's."""
    own = getattr(jar, "feeds_per_day", None)
    if own and own > 0:
        return int(own)
    return feeds_per_day(session)
