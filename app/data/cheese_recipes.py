"""The cheeses the recipe book starts with.

Amounts are the source's own, turned into grams to a litre of milk, and the
words are ours. What a source does not say, and we had to choose, is marked
below as an estimate. Rennet is never an amount here: "one tablet" in a
recipe means whatever kind its writer had, and Scott's may be ten times as
strong, so the planner asks the packet (`services/cheese.tablets`).

They are added once, by key (`services/cheese_recipes.seed`), and never
touched again: what the baker has changed stays changed.

Sources, all read on 2026-12-26:

- E-216: Making Homemade Cheese, New Mexico State University.
- FNH-00063: Making Fresh Mozzarella, University of Alaska Fairbanks.
- IP-33: Making Cottage Cheese at Home, University of Kentucky.
- Larimer: Cheesemaking Demonstration Recipes, Larimer County Extension.
- Kefir: Understanding and Making Kefir, Colorado State University (read for
  `cheese.py`).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.services.measures import LITRES_PER_WORD

GALLON, QUART = LITRES_PER_WORD["gal"], LITRES_PER_WORD["qt"]
E216 = ("New Mexico State University, E-216", "https://pubs.nmsu.edu/_e/E216/")


@dataclass(frozen=True)
class Seed:
    key: str
    name: str
    about: str
    difficulty: int
    source: str
    source_ref: str = ""
    notes: str = ""
    #: Fields of `models/cheese.Figures`.
    made_to: dict = field(default_factory=dict)


SEEDS: tuple[Seed, ...] = (
    Seed(
        "cottage", "Homemade cottage cheese",
        "Milk and kefir, or buttermilk, left on the counter until it sets, then drained in a cloth.",
        1, "Starting figures",
        notes="These are starting amounts, not a family recipe: put your own in with Edit.",
        # A cup of kefir to a gallon; the hours are the planner's own.
        made_to={"culture": "kefir", "culture_per_l": 63.93, "milk": "whole", "litres": GALLON,
                 "temp_c": 22.0, "salt_pct": 1.0},
    ),
    Seed(
        "farmer", "Farmer's cheese with herbs and garlic",
        "The same curd, salted, seasoned and pressed into a wheel you can slice.",
        2, "Starting figures; pressing after New Mexico State University, E-216", E216[1],
        notes="Dried herbs and garlic powder keep better than fresh.",
        made_to={"culture": "kefir", "culture_per_l": 63.93, "milk": "whole", "litres": GALLON,
                 "temp_c": 22.0, "salt_pct": 1.5, "pressed": True, "press_h": 4.0,
                 "flavour": "herbs and garlic"},
    ),
    Seed(
        "creamed", "Creamed small-curd cottage cheese",
        "Small cubes, cooked gently, rinsed cold and stirred through with cream.",
        3, "University of Kentucky, IP-33",
        "https://publications.mgcafe.uky.edu/sites/publications.ca.uky.edu/files/ip33.htm",
        notes="Written for raw skim milk, pasteurized at home. It says skim milk from a store will not do: "
              "with that, expect a softer curd.\n"
              "Cut it into cubes about as wide as a pencil. Too small makes dry cheese.\n"
              "It is cooked when a curd cooled in ice water feels rubbery.",
        # 1 1/2 cups of buttermilk and 1 1/2 of light cream to 2 gallons. The
        # hour is half an hour getting there (an estimate) and half held.
        made_to={"culture": "buttermilk", "culture_per_l": 47.95, "milk": "skim", "litres": 2 * GALLON,
                 "temp_c": 22.0, "set_h": 5.0, "warm_c": 50.0, "warm_min": 60, "drain_h": 0.5,
                 "salt_pct": 1.0, "finish": "cream", "cream_per_l": 47.55, "keeps_days": 5},
    ),
    Seed(
        "queso-blanco", "Queso blanco",
        "Milk curdled hot with vinegar and pressed. It browns in a pan and never melts.",
        1, *E216,
        notes="Mix the vinegar with twice as much water before it goes in.\n"
              "Knead the salt in with your hands before pressing.",
        # Resting, draining and pressing times are estimates.
        made_to={"culture": "none", "culture_per_l": 0.0, "acid": "vinegar", "acid_per_l": 36.56,
                 "milk": "whole", "litres": GALLON, "temp_c": 80.0, "hold_min": 20, "set_h": 1 / 12,
                 "drain_h": 0.25, "salt_per_l": 1.215, "pressed": True, "press_h": 2.0},
    ),
    Seed(
        "ricotta", "Lemon ricotta",
        "A lemon, half a gallon of milk and under an hour. The one to start with.",
        1, "Larimer County Extension",
        "https://larimer.gov/extension/health-and-wellbeing/preservation/cheese",
        notes="Do not let the milk boil.\nThe longer it drains, the drier it is.",
        # The juice of one medium lemon, taken as 45 ml.
        made_to={"culture": "none", "culture_per_l": 0.0, "acid": "lemon", "acid_per_l": 24.5,
                 "milk": "whole", "litres": 2 * QUART, "temp_c": 85.0, "set_h": 1 / 3, "drain_h": 1 / 6,
                 "salt_per_l": 0.4, "keeps_days": 3},
    ),
    Seed(
        "queso-fresco", "Queso fresco",
        "Buttermilk, vinegar and rennet: fresh, salty and made to crumble.",
        2, *E216,
        notes="Cut the curd into inch cubes and leave them 5 minutes before warming.\n"
              "Warm it without stirring.\nSqueeze the whey out, salt it, wait 5 minutes and squeeze again.",
        made_to={"culture": "buttermilk", "culture_per_l": 511.4, "rennet": True, "acid": "vinegar",
                 "acid_per_l": 18.41, "milk": "whole", "litres": 2 * QUART, "temp_c": 32.2, "set_h": 7 / 12,
                 "warm_c": 46.1, "warm_min": 20, "drain_h": 1 / 6, "salt_per_l": 4.91,
                 "pressed": True, "press_h": 12.0},
    ),
    Seed(
        "neufchatel", "Neufchâtel",
        "Soft and spreadable, the lighter cousin of cream cheese.",
        2, *E216,
        notes="Cut the curd into inch cubes, then stir it slowly and keep it as warm as it set.\n"
              "Add the salt a teaspoon at a time, 5 minutes apart.\nIt freezes well.",
        # Draining for an hour is an estimate.
        made_to={"culture": "buttermilk", "culture_per_l": 31.97, "rennet": True, "milk": "whole",
                 "litres": GALLON, "temp_c": 33.9, "set_h": 0.5, "warm_c": 33.9, "warm_min": 25,
                 "drain_h": 1.0, "salt_per_l": 2.46, "pressed": True, "press_h": 3.0, "keeps_days": 7},
    ),
    Seed(
        "mozzarella", "Quick mozzarella",
        "Rennet tablets and citric acid, then stretched by hand until it shines.",
        3, "University of Alaska Fairbanks, FNH-00063",
        "https://www.uaf.edu/ces/publications/database/food/making-fresh-mozzarella.php",
        notes="Dissolve the citric acid in half a cup of cool water and stir it into the cold milk.\n"
              "Wear gloves for the stretching: the whey is hot.\n"
              "Shape it, then cool it in salted ice water.",
        made_to={"culture": "none", "culture_per_l": 0.0, "rennet": True, "acid": "citric",
                 "acid_per_l": 2.43, "milk": "whole", "litres": GALLON, "add_c": 31.1, "temp_c": 40.6,
                 "set_h": 0.25, "salt_per_l": 0.91, "finish": "stretch", "keeps_days": 7},
    ),
    Seed(
        "kefir", "Milk kefir",
        "Grains and milk in a jar, a day on the counter. It also sets your next cheese.",
        1, "Colorado State University, Understanding and Making Kefir",
        notes="Cover it with a cloth, never a tight lid.",
        made_to={"kind": "kefir", "culture": "grains", "culture_per_l": 60.0, "milk": "whole",
                 "litres": QUART, "temp_c": 22.0},
    ),
)
