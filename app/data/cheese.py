"""Fresh cheese and kefir: the amounts, the hours and the bands, in one place.

Milk is set in one of three ways (`Coagulant.method`): soured slowly by a
culture, set in minutes by rennet, or curdled hot with an acid. Every figure
is a starting point that can be changed on the planner, and the cheeses
themselves are in `cheese_recipes.py`. Where the figures come from:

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
- Rennet: about half an hour to a clean break at 90 to 94 °F, dissolved in
  cool water first (New Mexico State University E-216). How much is the
  packet's to say: Marschall microbial tablets, 2250 IMCU, one to 13 US
  gallons (50 L), a quarter for anything under 4 gallons (thecheesemaker.com).
  A recipe's "one tablet" means a weaker kind, so it is never repeated here.
- Milk for rennet is pasteurized, not ultra-pasteurized (University of Alaska
  Fairbanks FNH-00063).
- Curdling hot: 176 °F with vinegar (E-216), 185 °F with lemon and 20 minutes'
  rest (Larimer County Extension, Cheesemaking Demonstration Recipes).

Estimates, with no solid source: a curd set by rennet draining for two hours,
one set by acid for a quarter of an hour, a warmed curd cooling in its whey
for three, a lemon as 45 ml of juice; how much kefir to a litre of milk (recipes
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

#: How milk is set.
SOUR, RENNET, ACID = "sour", "rennet", "acid"
NONE = "none"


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
class Acid:
    key: str
    label: str
    name: str
    #: Grams to a litre of milk: on its own, and helping rennet along.
    alone: float
    with_rennet: float


ACIDS: dict[str, Acid] = {
    "lemon": Acid("lemon", "Lemon juice", "Lemon juice", 24, 12),
    "vinegar": Acid("vinegar", "Vinegar", "White vinegar, 5%", 36, 18),
    # Strong and dry: only ever with rennet, for a curd that stretches.
    "citric": Acid("citric", "Citric acid", "Citric acid", 2.43, 2.43),
}


@dataclass(frozen=True)
class Coagulant:
    """What sets the milk, as the planner asks it."""

    key: str
    label: str
    method: str


COAGULANTS: dict[str, Coagulant] = {
    **{key: Coagulant(key, one.label, SOUR) for key, one in CULTURES.items()},
    "rennet": Coagulant("rennet", "Rennet tablets", RENNET),
    **{key: Coagulant(key, ACIDS[key].label, ACID) for key in ("lemon", "vinegar")},
}
#: Buttermilk beside rennet is there for the taste (E-216, Neufchatel).
CULTURE_WITH_RENNET = 32


@dataclass(frozen=True)
class Method:
    """What a method usually asks for, where a recipe does not say."""

    temp_c: float
    #: None: worked out from the temperature.
    set_h: float | None
    drain_h: float
    warm_c: float
    warm_min: int


METHODS: dict[str, Method] = {
    SOUR: Method(22.0, None, 12.0, 48.0, 60),
    RENNET: Method(33.0, 0.5, 2.0, 41.0, 20),
    ACID: Method(85.0, 1 / 3, 0.25, 48.0, 60),
}

MILKS = {"whole": "Whole milk", "two": "2% milk", "one": "1% milk", "skim": "Skim milk"}
MILK_FOR_RENNET = "Not ultra-pasteurized: rennet will not set it."

#: Litres one tablet sets, and where that is from. The packet in hand wins:
#: it is asked once and kept (`rennet_tablet_l`).
TABLET_L = 50.0
TABLET_FROM = "Marschall, 2250 IMCU"

#: What is done to the curd at the end.
FINISHES = {"cream": "Rinsed and creamed", "stretch": "Stretched"}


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

#: This much over what was meant, and the curd goes tough.
TOO_HOT_C = 3.0
#: A warmed curd left in its whey until it is no warmer than the room: how
#: long a covered gallon takes (an estimate), and what counts as cool.
COOL_MIN = 3 * 60
COOL_TO_C = 26.0
PRESS_H = 4.0
CHILL_MIN = 4 * 60

#: Salt as a share of the drained curd, in percent: left loose, and pressed.
SALT_LOOSE, SALT_PRESSED = 1.0, 1.5
#: Salt and cream to a litre of milk, where a recipe has none of its own.
SALT_PER_L, CREAM_PER_L = 0.91, 47.55
#: More than this and most people taste nothing else.
SALT_LOTS, SALT_MOST = 2.5, 6.0

#: What the whey is heated to for stretching (FNH-00063: 170 to 175 °F).
STRETCH_C = 78.0

#: Kilograms in a litre of milk, and near enough of whey.
MILK_KG_L = 1.03
#: What skim cottage cheese yields, in percent of the milk.
YIELD_USUAL = (14, 16)

#: Days it keeps in the fridge.
KEEPS_DAYS = {CHEESE: 6, KEFIR: 14}
KEEPS_FLAVOURED = 4


STEPS: dict[str, StepText] = {
    "cheese_mix": StepText("Mix in the culture", "Bring the milk to the temperature it will stand at, then stir it in gently.", "milk"),
    "cheese_set": StepText("Set", "Covered, and not moved.", "hourglass"),
    "cheese_warm": StepText("Warm the curd", "Cut it, then warm it slowly, hardly stirring.", "curd"),
    "cheese_cool": StepText("Cool in the whey", "Off the heat and left alone, until it is no warmer than the room.", "thermo"),
    "cheese_heat": StepText("Heat the milk", "Slowly, stirring, so that it does not catch.", "flame"),
    "cheese_rennet": StepText("Stir in the rennet", "Dissolve it first in cool water without chlorine. Half a minute of slow stirring, then leave it be.", "tablet"),
    "cheese_acid": StepText("Stir in the acid", "A little at a time, until the whey runs clear. You may not need it all.", "drop"),
    "cheese_rinse": StepText("Drain and rinse", "Pour off the whey, then rinse the curds in ice water until they are cold.", "drop"),
    "cheese_stretch": StepText("Salt and stretch", "Cut the curd and rest it 5 minutes. Then dip it in the hot whey and fold it over itself until it shines.", "fold"),
    "cheese_ladle": StepText("Ladle into the cloth", "Save the whey.", "cloth"),
    "cheese_drain": StepText("Drain", "Hung over a bowl.", "cloth"),
    "cheese_salt": StepText("Salt and flavour", "Weigh the curd first: the salt follows it.", "scale"),
    "cheese_press": StepText("Press", "In the fridge. Lightly at first, then heavier.", "press"),
    "cheese_chill": StepText("Chill", "", "thermo"),
    "kefir_mix": StepText("Mix in the culture", "", "milk"),
    "kefir_ferment": StepText("Ferment", "Covered with a cloth, out of the sun.", "bubbles"),
    "kefir_strain": StepText("Strain and bottle", "Lift the grains out for the next one.", "bottle"),
    "kefir_chill": StepText("Chill", "", "thermo"),
}

#: What it looks like, and what each says of it. In the order they happen.
LOOKS: dict[str, dict[str, str]] = {
    CHEESE: {"liquid": "Still liquid", "clean": "Clean break, clear whey", "split": "Breaking up in the whey"},
    RENNET: {"liquid": "Still liquid", "clean": "Clean break", "split": "Shrinking in the whey"},
    ACID: {"liquid": "Whey still milky", "clean": "Curds in clear whey"},
    KEFIR: {"liquid": "Still thin", "clean": "Thick", "split": "Curds and whey"},
}
TASTES = {"mild": "Still milky", "balanced": "Pleasantly sour", "sour": "Sharp"}
