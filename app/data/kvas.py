"""Kvas: the ratios, the hours and the bands, all in one place.

Every figure here is a starting point the baker can change on the planner,
and each brew keeps the ones it was made with. Where they come from:

- Rye malt: https://lifehacker.ru/recipe/kvas-iz-soloda/ (per 3 litres: 3
  spoons of malt, 100 g sugar, 3 g dry yeast; steep 2 h, 12 h in the warm,
  raisins in the bottle, 2 days in the fridge). A spoon of malt is taken as
  10 g.
- Crusts: Scott's own summary, 144 g of dried crusts to a litre, steeped
  overnight.
- pH: a naturally fermented bread kvass was measured falling from 4.08 to
  3.77 as it worked (AGRIS 64738d2a68b4c299a3f875d2).

- Drying: croutons take 4 to 6 h at 155 °F
  (https://www.foodpreserving.org/2014/10/dehydrator-recipe-croutons.html),
  taken as 5 h; how much a warmer dryer gains, and a rye loaf being 45 %
  water, are estimates. Dry is 6 %, as crispbread is (5 to 7 %). A weight
  taken on the way corrects all of it for the bread in hand.

The fermenting hours and the taste bands are estimates; what a brew tastes
like overrules them (`services/kvas.py`).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Style:
    key: str
    label: str
    #: What gives it its colour, by the name it has in the cupboard.
    grist: str
    #: Grams of it to a litre of kvas.
    grist_g: float
    #: Grams of water a gram of it keeps when strained. An estimate.
    holds: float
    sugar_g: float
    steep_min: int


STYLES: dict[str, Style] = {
    "crusts": Style("crusts", "Rye bread crusts", "Dried rye crusts", 144, 1.5, 50, 10 * 60),
    "malt": Style("malt", "Red rye malt", "Red rye malt", 10, 1.0, 35, 2 * 60),
}


@dataclass(frozen=True)
class Culture:
    key: str
    label: str
    name: str
    #: Grams to a litre.
    per_l: float
    #: How much longer than dry yeast it takes.
    slower: float


CULTURES: dict[str, Culture] = {
    "yeast": Culture("yeast", "Dry yeast", "Dry yeast", 1, 1.0),
    "starter": Culture("starter", "Rye starter", "Rye starter", 35, 1.5),
}

#: How sour it is let go: hours at `REF_TEMP_C` with dry yeast.
SOURNESS: dict[str, tuple[str, float]] = {
    "mild": ("Mild", 12.0),
    "medium": ("Medium", 18.0),
    "sour": ("Sour", 30.0),
}
REF_TEMP_C = 20.0
#: Hours at `REF_TEMP_C` for closed bottles to firm up, with dry yeast.
FIZZ_H = 6.0
CHILL_MIN = 24 * 60
#: About six raisins to a litre.
RAISINS_G = 3.0

#: How far through the ferment, as a share of the hours it needs.
READY_FROM, READY_TO, SCALE_TO = 0.85, 1.35, 1.8

#: Above this it is not sour enough to keep; below the other it is sharp.
PH_KEEPS, PH_READY, PH_SHARP = 4.6, 4.1, 3.4

#: Grams of sugar gone for each gram of gas that has left the vessel
#: (180 g of glucose gives 88 g of carbon dioxide).
SUGAR_PER_GAS = 180 / 88
#: Grams of alcohol from a gram of sugar, and what a millilitre weighs.
ALCOHOL_PER_SUGAR, ALCOHOL_G_ML = 0.511, 0.789

#: Days a chilled bottle stays at its best. An estimate.
KEEPS_DAYS = 5


#: Water in fresh rye bread and in a dried crust, as a share of the weight.
WET, DRY = 0.45, 0.06
#: Grams of crusts from a gram of fresh bread.
DRY_YIELD = (1 - WET) / (1 - DRY)
#: Water left to a gram of dry bread that no more drying takes out.
DRY_FLOOR = 0.04
#: `DRY_REF_H` hours at `DRY_REF_C` dries it; ten degrees more is `DRY_Q10`
#: times as fast.
DRY_REF_C, DRY_REF_H, DRY_Q10 = 68.3, 5.0, 1.4
#: 175 °F, as Scott dries his.
DRY_AT_C = (175 - 32) / 1.8


@dataclass(frozen=True)
class StepText:
    name: str
    notes: str
    icon: str


STEPS: dict[str, StepText] = {
    "kvas_dry": StepText("Dry the bread", "Finger-thick pieces in one layer, until one snaps.", "thermo"),
    "kvas_toast": StepText("Toast the crusts", "Dark brown, not black: burnt crusts make it bitter.", "flame"),
    "kvas_pour": StepText("Pour on boiling water", "Water just off the boil. Cover it.", "drop"),
    "kvas_steep": StepText("Steep", "", "hourglass"),
    "kvas_strain": StepText("Strain and start it", "Strain, sweeten, and stir in the culture once it is lukewarm.", "bowl"),
    "kvas_ferment": StepText("Ferment", "Covered with a cloth, not sealed.", "bubbles"),
    "kvas_bottle": StepText("Bottle with raisins", "Plastic bottles, a hand's width left empty, caps tight.", "bottle"),
    "kvas_fizz": StepText("Firm up in the warm", "Until a bottle is hard to squeeze.", "rise"),
    "kvas_chill": StepText("Chill in the fridge", "", "thermo"),
}

TASTES = {"sweet": "Still sweet", "balanced": "Balanced", "sour": "Sour"}
#: Offered where the taste is written in words.
TASTED = ("good", "bready", "malty", "sweet", "sour", "sharp", "yeasty", "burnt", "thin")
FIZZED = ("flat", "gentle", "lively", "gushed")
FEELS = {"soft": "Soft", "firm": "Firm", "hard": "Hard"}
