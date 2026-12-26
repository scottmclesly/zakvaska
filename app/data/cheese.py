"""Fresh cheese and kefir: the amounts, the hours and the bands, in one place.

This is cheese set by souring alone, with no rennet: milk and kefir (or
buttermilk) left until it sets, then drained. Every figure is a starting
point that can be changed on the planner. Where they come from:

- Buttermilk: 5 % of the milk for a quick set, a third of that overnight, at
  70 to 75 °F; 2 gallons of milk give 2.5 lb of curd; use within 5 to 7 days
  (University of Kentucky IP-33, after Kosikowski).
- Acidity: cut around pH 4.8, set at pH 4.6; 5 to 6 h at 32 °C, 12 to 16 h
  for a long set; salt 1 % of the curd; 14 to 16 % yield for skim cottage
  cheese (University of Guelph, Cheese Making Technology, 8.6).
- Warming the curd of tvorog: about an hour, no hotter than about 48 °C
  (petersfoodadventures.com/fermented-tvorog, which lets a cool room take
  2 to 3 days to set it).
- Draining: about 12 h (natashaskitchen.com, farmer's cheese).
- Pressing: 2 to 4 h under a weight, until smooth; soft cheese keeps 5 to 7
  days in the fridge (New Mexico State University E-216).
- Kefir: 2 tablespoons of grains to 2 cups of milk, 65 to 85 °F, 18 to 24 h,
  done at pH 4.0 to 4.5, keeps 2 weeks chilled (Colorado State University,
  Understanding and Making Kefir).

Estimates, with no solid source: how much kefir to a litre of milk (recipes
run from a spoonful to as much kefir as milk), the hours at other
temperatures, a tablespoon of grains as 15 g, how sour is too sour for a
curd, how long the fridge takes, and how much sooner garlic or herbs turn a
cheese. What a batch looks, tastes and measures like overrules the hours
(`services/cheese.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.data.kvas import StepText

CHEESE, KEFIR = "cheese", "kefir"


@dataclass(frozen=True)
class Culture:
    key: str
    label: str
    #: By the name it has in the cupboard.
    name: str
    #: Grams to a litre of milk, for each thing it can make.
    per_l: dict[str, float]


CULTURES: dict[str, Culture] = {
    "kefir": Culture("kefir", "Kefir", "Kefir", {CHEESE: 100, KEFIR: 50}),
    "buttermilk": Culture("buttermilk", "Buttermilk", "Buttermilk", {CHEESE: 50}),
    "grains": Culture("grains", "Kefir grains", "Kefir grains", {CHEESE: 60, KEFIR: 60}),
}


@dataclass(frozen=True)
class Kind:
    key: str
    label: str
    litres: float
    #: Hours until it is ready at `REF_TEMP_C`.
    hours: float
    #: Sour enough at or under this, and sharp under the other.
    ph_ready: float
    ph_sharp: float


KINDS: dict[str, Kind] = {
    CHEESE: Kind(CHEESE, "Cheese", 4.0, 16.0, 4.6, 4.2),
    KEFIR: Kind(KEFIR, "Kefir", 1.0, 21.0, 4.5, 4.0),
}
REF_TEMP_C = 22.0
#: A curd that is going to be warmed is cut a little sooner: it goes on
#: souring as it warms.
PH_CUT = 4.8

#: How far through the set, as a share of the hours it needs.
READY_FROM, READY_TO, SCALE_TO = 0.85, 1.4, 1.9

WARM_C, WARM_MIN = 48.0, 60
#: This much over what was meant, and the curd goes tough.
TOO_HOT_C = 3.0
DRAIN_H, PRESS_H = 12.0, 4.0
CHILL_MIN = 4 * 60

#: Salt as a share of the drained curd, in percent: left loose, and pressed.
SALT_LOOSE, SALT_PRESSED = 1.0, 1.5
#: More than this and most people taste nothing else.
SALT_LOTS, SALT_MOST = 2.5, 6.0

#: Kilograms in a litre of milk, and near enough of whey.
MILK_KG_L = 1.03
#: What skim cottage cheese yields, in percent of the milk.
YIELD_USUAL = (14, 16)

#: Days it keeps in the fridge.
KEEPS_DAYS = {CHEESE: 6, KEFIR: 14}
KEEPS_FLAVOURED = 4


STEPS: dict[str, StepText] = {
    "cheese_mix": StepText("Mix in the culture", "Bring the milk to the temperature it will stand at, then stir it in gently.", "bowl"),
    "cheese_set": StepText("Set", "Covered, and not moved.", "hourglass"),
    "cheese_warm": StepText("Warm the curd", "Cut it, then warm it slowly, hardly stirring.", "thermo"),
    "cheese_ladle": StepText("Ladle into the cloth", "Save the whey.", "spoon"),
    "cheese_drain": StepText("Drain", "Hung over a bowl.", "drop"),
    "cheese_salt": StepText("Salt and flavour", "Weigh the curd first: the salt follows it.", "scale"),
    "cheese_press": StepText("Press", "In the fridge. Lightly at first, then heavier.", "machine"),
    "cheese_chill": StepText("Chill", "", "thermo"),
    "kefir_mix": StepText("Mix in the culture", "", "bowl"),
    "kefir_ferment": StepText("Ferment", "Covered with a cloth, out of the sun.", "bubbles"),
    "kefir_strain": StepText("Strain and bottle", "Lift the grains out for the next one.", "bottle"),
    "kefir_chill": StepText("Chill", "", "thermo"),
}

#: What it looks like, and what each says of it. In the order they happen.
LOOKS: dict[str, dict[str, str]] = {
    CHEESE: {"liquid": "Still liquid", "clean": "Clean break, clear whey", "split": "Breaking up in the whey"},
    KEFIR: {"liquid": "Still thin", "clean": "Thick", "split": "Curds and whey"},
}
TASTES = {"mild": "Still milky", "balanced": "Pleasantly sour", "sour": "Sharp"}
