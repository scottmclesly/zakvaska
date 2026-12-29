"""What a first loaf teaches, written down where the next one will need it.

Every hint in the app is in this file, and nowhere else. To add one, add a
`Hint` to `HINTS`; to change one, edit its text here. Templates only ask
"what is there to say at this place?" and draw what comes back.

A hint has:

  id         a short, permanent name. Dismissals are remembered by it, so
             rewording a hint keeps it dismissed and renaming it brings it
             back. Never reuse one.
  place      where it shows. One of `PLACES` below.
  text       one or two lines: what to do, and why.
  more       optional. A sentence or two for the "more" expander.
  explainer  optional. The name of a drawing in
             `templates/partials/explainers/`, shown in the same expander.
  methods    optional. The ways of baking it applies to, as
             `BakeMethod` values; empty means all of them.
  doughs     optional. The kinds of dough it applies to, "wheat" or "rye"
             (`services.hints.dough_of`); empty means both. Folding,
             tensioning and the poke test are wheat's; a rye is a paste.

The wheat ones come from Scott's first open-crumb boule (26 Nov 2026, bake 7,
cast-iron pot): each one is something that went wrong, was missed, or had to
be asked.

The rye ones and the bread maker's (added 30 Nov 2026) do not come from a
bake of his yet. The rye ones are ordinary rye practice, written to agree
with the library's own rye recipes and never to overrule a stage's notes:
they give no times or temperatures a recipe gives. The bread maker's are
from the West Bend L5951 manual in docs/reference/. When a real rye loaf or
a real machine loaf teaches something else, that is what belongs here.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Where a hint can show, and what that place is.
#:
#: The step places are matched to a bake's running sheet by the step's key
#: and to a recipe's stages by name: see `services.hints`.
PLACES = {
    "station.mix": "the feeding station, while mixing",
    "station.flour": "the feeding station, at the flour",
    # A jar's own page, and the form for feeding it.
    "jar.young": "On the page of a jar less than three weeks old.",
    "feed": "On the Fed-it form.",
    # Steps of a bake, in the order a loaf goes through them.
    "levain": "Building the levain.",
    "levain_rise": "The levain rising to its peak.",
    # A rye's own stages. Matched by name only; they are never step keys.
    "sponge": "A rye sponge or sour: the preferment a rye is built on.",
    "scald": "The scald (zavarka): flour and malt cooked with boiling water.",
    "scald_sponge": "The scald and the sponge, mixed and fermented together.",
    "final_dough": "Mixing the final dough.",
    "autolyse": "The autolyse.",
    "bulk": "Bulk ferment.",
    "preshape": "Pre-shaping.",
    "shape": "Shaping.",
    "final_rise": "The final proof.",
    "retard": "A shaped loaf in the fridge overnight (Bake next day).",
    "preheat": "Preheating.",
    "load": "Getting the loaf into the pot.",
    "bake": "Baking, lid on.",
    "bake_open": "Baking, lid off.",
    "bake_lower": "The second, lower part of a two-temperature bake.",
    "cool": "Cooling.",
    "rest": "The day or two a rye waits before it is cut.",
    # The bread maker's own steps.
    "machine_load": "Loading the bread maker and choosing its program.",
    "machine_knead": "The bread maker kneading.",
    "machine_program": "The bread maker running its program through.",
    # A brew of kvas.
    "kvas_strain": "Straining the kvas and starting it.",
    "kvas_ferment": "The kvas fermenting.",
    "kvas_bottle": "Bottling the kvas.",
    # A batch of cheese or kefir.
    "cheese_mix": "Mixing the culture into the milk.",
    "cheese_set": "The milk setting into curd.",
    "cheese_drain": "The curd draining.",
    "cheese_salt": "Salting and flavouring the curd.",
    "cheese_press": "The cheese in its press.",
    "cheese_chill": "Cheese or kefir in the fridge.",
    # A bake's page, at a step that waits for a sample tube.
    "sample": "On a bake's page, when a step wants a sample tube filled.",
    # Settings → AI assistant.
    "assistant": "The page for connecting an AI assistant.",
}

POT = ("dutch_oven",)
BY_HAND = ("dutch_oven", "oven")
MACHINE = ("bread_maker",)
WHEAT = ("wheat",)
RYE = ("rye",)


@dataclass(frozen=True)
class Hint:
    id: str
    place: str
    text: str
    more: str = ""
    explainer: str = ""
    methods: tuple[str, ...] = ()
    doughs: tuple[str, ...] = ()


HINTS: tuple[Hint, ...] = (
    # --- Jars and feeding ------------------------------------------------
    Hint(
        id="station-scrape-walls",
        place="station.mix",
        text=(
            "Scrape the walls clean while you stir. A clean jar shows how "
            "far the starter has risen."
        ),
    ),
    Hint(
        id="station-sift-flour",
        place="station.flour",
        text="Sift it in a little at a time: no dry lumps to chase later.",
    ),
    Hint(
        id="starter-quiet-days",
        place="jar.young",
        text=(
            "A new white-flour starter often rises hard on day two or "
            "three, then goes quiet for days. That is normal: keep feeding."
        ),
        more=(
            "The early rise is bacteria, not yeast. The yeast takes over "
            "once the jar turns sour enough, usually within two weeks. "
            "Bleached flour is poor for starting a culture; keep it for "
            "doughs."
        ),
    ),
    Hint(
        id="feed-temperature-times-the-peak",
        place="feed",
        text=(
            "Where the jar sits sets when it peaks. The counter at 73°F "
            "peaks hours later than the proofing box at 80°F."
        ),
        more=(
            "So choose the spot by when you want it ready: counter "
            "overnight to peak when you wake, the box to have it by "
            "afternoon."
        ),
    ),
    # --- Levain ------------------------------------------------------------
    Hint(
        id="levain-rye-jar-wheat-loaf",
        place="levain",
        text=(
            "A rye jar can raise a wheat loaf. Build the levain on bread "
            "flour from a small spoon of starter, so the rye is negligible "
            "and the gluten stays strong."
        ),
        doughs=WHEAT,
    ),
    Hint(
        id="levain-pick-the-temperature",
        place="levain",
        text=(
            "Pick the levain's spot to time its peak: the counter at 73°F "
            "overnight peaks when you wake; the proofing box at 80°F peaks "
            "hours earlier."
        ),
    ),
    Hint(
        id="levain-ready",
        place="levain_rise",
        text=(
            "Ready means doubled, domed, bubbly and smelling yeasty. Not "
            "doubled yet? Wait. A weak levain makes a weak loaf."
        ),
        more=(
            "A rubber band at the level you started from makes doubling "
            "easy to see. A dome that has started to sink has just passed "
            "its peak and is still usable."
        ),
        explainer="levain_ready",
    ),
    # --- Rye: the sponge ----------------------------------------------------
    Hint(
        id="rye-sponge-flour-the-top",
        place="sponge",
        text=(
            "Dust the top with rye flour when you mix it. The cracks that "
            "open in the flour show the rise at a glance."
        ),
        doughs=RYE,
    ),
    Hint(
        id="rye-sponge-ready",
        place="sponge",
        text=(
            "Ready is risen, the top cracked or full of broken bubbles, "
            "and sharply sour. A top just starting to fall back is at its "
            "peak, not ruined."
        ),
        more=(
            "Flat and sweet-smelling means it has not started; give it "
            "longer somewhere warmer. Rye sours faster than a wheat levain "
            "once it gets going."
        ),
        doughs=RYE,
    ),
    # --- Rye: the scald -----------------------------------------------------
    Hint(
        id="scald-boiling-water",
        place="scald",
        text=(
            "The water has to be boiling when it hits the flour and malt. "
            "Stir to a thick porridge with no dry pockets, then cover it "
            "tight so it does not skin over."
        ),
        more=(
            "Scalding cooks the starch so the flour's own enzymes can turn "
            "it to sugar. That is where the sweetness and the dark, moist "
            "crumb come from."
        ),
        explainer="scald",
        doughs=RYE,
    ),
    Hint(
        id="scald-what-done-looks-like",
        place="scald",
        text=(
            "A finished scald is darker, looser and smells sweet, like "
            "malt. Still stiff and floury means the water was not hot "
            "enough."
        ),
        doughs=RYE,
    ),
    Hint(
        id="scald-cool-before-the-sponge",
        place="scald_sponge",
        text=(
            "The scald must be no more than warm, under 95°F, before the "
            "sponge goes in. A hot scald kills the culture you spent the "
            "night growing."
        ),
        doughs=RYE,
    ),
    # --- Rye: the final dough -----------------------------------------------
    Hint(
        id="rye-dough-is-a-paste",
        place="final_dough",
        text=(
            "Rye dough is a sticky paste and stays one. Mixing is for "
            "evenness, not gluten: it never turns smooth and stretchy, so "
            "do not wait for it to."
        ),
        more=(
            "Adding flour until it stops sticking makes a brick. The "
            "recipe's water is right even when it looks wrong."
        ),
        doughs=RYE,
    ),
    Hint(
        id="rye-wet-hands",
        place="final_dough",
        text=(
            "Wet hands and a wet scraper for everything from here on. "
            "Water makes rye let go; flour only makes a dry skin."
        ),
        more="Keep a bowl of water by the dough and dip often.",
        doughs=RYE,
    ),
    # --- Autolyse ----------------------------------------------------------
    Hint(
        id="autolyse-what-it-is",
        place="autolyse",
        text=(
            "Autolyse: mix only the flour and the water, then rest. No "
            "levain and no salt yet."
        ),
        more=(
            "The rest lets the flour take up the water and start forming "
            "gluten on its own, so the dough needs less working later."
        ),
    ),
    # --- Bulk ferment ------------------------------------------------------
    Hint(
        id="bulk-is-not-hands-off",
        place="bulk",
        text=(
            "Bulk is not hands-off. It starts with stretch-and-folds, "
            "usually four sets 30 minutes apart, and then you leave it."
        ),
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="bulk-in-a-bowl",
        place="bulk",
        text=(
            "Bulk happens in a bowl or tub. The floured basket is for "
            "after shaping."
        ),
        more=(
            "Keep it in the same container for the whole of bulk. Moving "
            "it pushes out the gas you are waiting for."
        ),
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="bulk-one-set",
        place="bulk",
        text=(
            "One set is four folds: grab an edge, stretch it up, fold it "
            "over, quarter turn, four times. Fold in the bowl, not out on "
            "the table."
        ),
        more=(
            "It is not a session of working the dough. Over-handling "
            "pushes out the gas that becomes the holes."
        ),
        explainer="fold_set",
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="bulk-wet-hands",
        place="bulk",
        text=(
            "Wet hands for folding, and no flour on the mat. Flour is for "
            "shaping; here it stays raw inside the dough and dries it."
        ),
        more="A little water caught in a fold is fine. It gets absorbed.",
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="bulk-done",
        place="bulk",
        text=(
            "Done is up 50 to 75%, domed, bubbles on the sides, and it "
            "jiggles. Not doubled: doubled is over-proofed."
        ),
        more=(
            "Use a straight-sided container with a tape mark at the "
            "starting level, so the rise can be read off the side."
        ),
        explainer="bulk_done",
        doughs=WHEAT,
    ),
    Hint(
        id="bulk-dough-not-clock",
        place="bulk",
        text=(
            "Go by the dough, not the clock. Warm dough finishes early; "
            "the planned time is only a guess."
        ),
    ),
    Hint(
        id="rye-bulk-no-folds",
        place="bulk",
        text=(
            "No folds for rye: there is no gluten to build. Smooth the top "
            "with a wet hand, cover it, and leave it alone."
        ),
        doughs=RYE,
    ),
    Hint(
        id="rye-bulk-done",
        place="bulk",
        text=(
            "Done when it has visibly swelled and the smoothed top has "
            "begun to crack. Rye moves fast, so look early."
        ),
        doughs=RYE,
    ),
    # --- Pre-shape ---------------------------------------------------------
    Hint(
        id="preshape-bare-mat",
        place="preshape",
        text=(
            "Bare mat, because the dough needs grip. Scraper, loose "
            "round, then rest 20 minutes uncovered."
        ),
        more=(
            "A slumped, sticky blob at the end of the rest is normal. A "
            "stone counter is fine: the room is warm and the mat "
            "insulates."
        ),
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="preshape-clean-hands",
        place="preshape",
        text=(
            "Dough stuck to your hands: rub with dry flour, then cool "
            "water. Hot water makes it gluier."
        ),
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    # --- Shape -------------------------------------------------------------
    Hint(
        id="shape-flour-the-top",
        place="shape",
        text=(
            "Flour the top of the dough and your hands, not the mat. Move "
            "the dough with the scraper, not your fingers."
        ),
        more="Be quick and firm. Hesitant poking is what makes it sticky.",
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="shape-one-method",
        place="shape",
        text=(
            "Use one shaping method and stop when the top is taut or "
            "starts to tear. Shaping it twice does not make it better."
        ),
        explainer="shaping",
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="shape-seam-up",
        place="shape",
        text="Into the banneton seam side up.",
        more=(
            "The seam becomes the bottom of the loaf when the basket is "
            "turned over, and the smooth side takes the score."
        ),
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="rye-shape-wet",
        place="shape",
        text=(
            "Shape with wet hands: press it together and smooth it over. "
            "Do not stretch it tight; rye has no skin to tension and it "
            "just tears."
        ),
        doughs=RYE,
    ),
    # --- Final proof, in the banneton --------------------------------------
    Hint(
        id="banneton-flour-the-inside",
        place="final_rise",
        text=(
            "The elastic cloth is a liner inside or a cover on top; both "
            "are fine. What matters is that the inside of the basket is "
            "floured."
        ),
        more="Rice flour releases best. Otherwise rub in plenty of flour.",
        explainer="banneton",
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="proof-on-the-counter",
        place="final_rise",
        text=(
            "Proof on the counter, not in the proofing box: slower, and "
            "easier to time against the preheat."
        ),
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="proof-poke-test",
        place="final_rise",
        text=(
            "Poke test: a floured fingertip half an inch in. Springs back "
            "slowly leaving a slight dent means ready."
        ),
        more=(
            "Springs right back: wait. Does not spring back at all: bake "
            "now."
        ),
        explainer="poke_test",
        doughs=WHEAT,
    ),
    Hint(
        id="proof-ready-early",
        place="final_rise",
        text=(
            "Ready before the pot is? Put the covered basket in the "
            "fridge. That holds it, and cold dough scores more cleanly."
        ),
        methods=BY_HAND,
        doughs=WHEAT,
    ),
    Hint(
        id="rye-pan-smooth-top",
        place="final_rise",
        text=(
            "Into the greased pan with wet hands: press it into the "
            "corners and smooth the top with a wet palm. A smooth top is "
            "what lets you read the proof."
        ),
        doughs=RYE,
    ),
    Hint(
        id="rye-proof-cracks",
        place="final_rise",
        text=(
            "Ready when small cracks or pinholes open in the smoothed top "
            "and it has clearly risen, well short of doubled. The poke "
            "test does not work on rye."
        ),
        more=(
            "Err early. Over-proofed rye has nothing to hold it up and "
            "sinks in the oven."
        ),
        explainer="rye_proof",
        doughs=RYE,
    ),
    # --- Preheat -----------------------------------------------------------
    Hint(
        id="preheat-heavy-pot",
        place="preheat",
        text=(
            "A heavy pot needs 45 to 60 minutes. The oven saying it is "
            "hot does not mean the iron is."
        ),
        more=(
            "The 10 qt fryer needed about 60. To check: an infrared "
            "thermometer on the inside bottom reads 450°F or more, or "
            "flicked water drops skitter and vanish in a second or two."
        ),
        methods=POT,
    ),
    Hint(
        id="preheat-lid-knob",
        place="preheat",
        text=(
            "Check the lid knob is metal. Wrap or remove a plastic or "
            "phenolic one before it goes in at this heat."
        ),
        methods=POT,
    ),
    # --- Loading -----------------------------------------------------------
    Hint(
        id="load-sling-and-score",
        place="load",
        text=(
            "Turn the basket over onto a parchment sling, seam down, and "
            "score straight away: one confident slash a quarter inch "
            "deep, blade at a shallow angle."
        ),
        more=(
            "One pass, no sawing. The sling goes on now, at bake time, "
            "not in the basket during the proof."
        ),
        explainer="loading",
        methods=POT,
        doughs=WHEAT,
    ),
    Hint(
        id="load-into-the-pot",
        place="load",
        text=(
            "Mitts on both hands. Pot onto the stovetop, lid upside down "
            "on a burner, lower the loaf in by the sling, lid on."
        ),
        methods=POT,
    ),
    Hint(
        id="rye-no-score",
        place="load",
        text=(
            "No slashing on rye. Brush the top with water just before it "
            "goes in; for Borodinsky, press crushed coriander onto the wet "
            "top now."
        ),
        doughs=RYE,
    ),
    # --- Bake --------------------------------------------------------------
    Hint(
        id="bake-lid-timing",
        place="bake",
        text=(
            "Lid on for 20 minutes at 475°F, then lid off at 450°F for 20 "
            "to 25 more."
        ),
        more=(
            "Lifting the lid lets out a puff of steam. Tilt it away from "
            "your face."
        ),
        methods=POT,
        doughs=WHEAT,
    ),
    Hint(
        id="bake-pale-is-right",
        place="bake_open",
        text=(
            "A pale crust when the lid comes off is correct. The colour "
            "comes next, so bake it darker than you think: pale crusts "
            "taste flat."
        ),
        explainer="lid_on_off",
        methods=POT,
        doughs=WHEAT,
    ),
    Hint(
        id="bake-probe",
        place="bake_open",
        text=(
            "Probe from the side into the very centre: 208 to 210°F. "
            "Confirm with a second thermometer."
        ),
        doughs=WHEAT,
    ),
    Hint(
        id="rye-hot-then-lower",
        place="bake",
        text=(
            "Rye starts hot and finishes lower. Turn the oven down when "
            "the recipe says, even though the loaf looks nowhere near done."
        ),
        doughs=RYE,
    ),
    Hint(
        id="rye-wait-a-day",
        place="bake_open",
        text=(
            "Plan on not cutting it today. Rye's crumb is still setting "
            "for a day after the bake and cuts gummy until then."
        ),
        doughs=RYE,
    ),
    Hint(
        id="rye-probe",
        place="bake_lower",
        text=(
            "Go by the thermometer in the centre, to the temperature the "
            "recipe gives. On a loaf this dark the colour tells you "
            "nothing."
        ),
        doughs=RYE,
    ),
    Hint(
        id="rye-glaze",
        place="bake_lower",
        text=(
            "For a shine, brush the top with water or a thin starch glaze "
            "the moment it comes out."
        ),
        doughs=RYE,
    ),
    # --- Cool --------------------------------------------------------------
    Hint(
        id="retard-cover-it",
        place="retard",
        text=(
            "Cover it well: a shower cap, a bag, or the basket in a bag. "
            "Fridge air dries a skin on bare dough within hours."
        ),
    ),
    Hint(
        id="retard-straight-to-oven",
        place="retard",
        text=(
            "Bake it straight from the fridge, no warming up: cold dough "
            "holds its shape and scores cleanly."
        ),
        doughs=WHEAT,
    ),
    Hint(
        id="rye-retard-finish-on-counter",
        place="retard",
        text=(
            "Look at the top when it comes out. No cracks or pinholes yet? "
            "Let it finish on the counter while the oven heats."
        ),
        doughs=RYE,
    ),
    Hint(
        id="cool-an-hour",
        place="cool",
        text=(
            "Cool at least an hour before cutting, or the inside goes "
            "gummy. It is still cooking in there."
        ),
    ),
    Hint(
        id="machine-shake-it-out",
        place="cool",
        text=(
            "Turn the pan over and shake the loaf out. If a knead blade "
            "came out in it, let it cool and pull it with the hook before "
            "slicing."
        ),
        methods=MACHINE,
    ),
    Hint(
        id="rye-rest-wrapped",
        place="rest",
        text=(
            "Wrap it in a towel or paper, not plastic, and leave it on "
            "the counter. The crumb sets and the flavour deepens over the "
            "day."
        ),
        doughs=RYE,
    ),
    # --- The bread maker ---------------------------------------------------
    Hint(
        id="machine-blades-seated",
        place="machine_load",
        text=(
            "Push both knead blades right down on their shafts before "
            "anything goes in. Seated means the top of the shaft is flush "
            "with the blade."
        ),
        methods=MACHINE,
    ),
    Hint(
        id="machine-liquids-first",
        place="machine_load",
        text=(
            "Liquids in first, then the flour, salt in one corner, yeast "
            "last on top. A levain goes in with the liquids."
        ),
        more=(
            "Water at 80 to 90°F. With a delayed start, the salt in its "
            "corner is what keeps it off the yeast until the knead."
        ),
        methods=MACHINE,
    ),
    Hint(
        id="machine-rye-one-rise",
        place="machine_load",
        text=(
            "A mostly-rye dough wants one rise, not three. On Custom "
            "(11), KNEAD2 at 0 and RISE2 at 1 minute put the stir-down "
            "right after the knead and leave RISE3 as the one rise."
        ),
        more=(
            "Basic kneads twice and stirs the dough down between rises, "
            "which knocks out gas a rye cannot make again."
        ),
        methods=MACHINE,
        doughs=RYE,
    ),
    Hint(
        id="machine-check-the-dough",
        place="machine_knead",
        text=(
            "Look in after three or four minutes of kneading. Right is "
            "one smooth ball, slightly sticky, with the bottom of the pan "
            "nearly clean."
        ),
        more=(
            "Batter clinging to the sides: flour, a tablespoon at a time. "
            "Dry and the machine labouring: water, a teaspoon at a time. "
            "Let each one mix in, and only while it is kneading."
        ),
        explainer="machine_dough",
        methods=MACHINE,
        doughs=WHEAT,
    ),
    Hint(
        id="machine-rye-is-a-paste",
        place="machine_knead",
        text=(
            "Rye will not gather into a ball; it smears round as a paste. "
            "Help it with a wet spatula so no dry flour is left in the "
            "corners."
        ),
        methods=MACHINE,
        doughs=RYE,
    ),
    Hint(
        id="machine-lid-shut",
        place="machine_program",
        text=(
            "Once the kneading is over, keep the lid shut. The heat an "
            "open lid lets out costs the loaf its height."
        ),
        more=(
            "Ten beeps during the second knead are the call for seeds, "
            "nuts or fruit, and the one time to open it."
        ),
        methods=MACHINE,
    ),
    Hint(
        id="machine-pull-the-blades",
        place="machine_program",
        text=(
            "For a loaf with no holes in the bottom: after the stir-down, "
            "lift the dough with wet hands, pull the blades out, and drop "
            "it back."
        ),
        more=(
            "The equipment page lists when the stir-down comes for each "
            "program and loaf size."
        ),
        methods=MACHINE,
    ),
    Hint(
        id="machine-out-at-the-beep",
        place="machine_program",
        text=(
            "Take the pan out when it beeps. Left in, it is kept warm for "
            "an hour and the crust steams soft."
        ),
        methods=MACHINE,
    ),
    # --- Kvas -----------------------------------------------------------
    Hint(
        id="kvas-lukewarm",
        place="kvas_strain",
        text="Lukewarm means under 35 °C (95 °F). Hotter than that kills the yeast.",
    ),
    Hint(
        id="kvas-same-vessel",
        place="kvas_ferment",
        text=(
            "Weigh the whole vessel when it starts and again later: the grams "
            "it loses are gas, and each one is about two grams of sugar eaten."
        ),
    ),
    Hint(
        id="kvas-plastic",
        place="kvas_bottle",
        text=(
            "Plastic, not glass: a bottle that has gone hard is telling you to "
            "chill it, and glass gives no warning before it bursts."
        ),
    ),
    # --- Cheese ---------------------------------------------------------
    Hint(
        id="cheese-milk",
        place="cheese_mix",
        text="Pasteurized milk, not ultra-pasteurized: that one sets poorly or not at all.",
    ),
    Hint(
        id="cheese-clean-break",
        place="cheese_set",
        text=(
            "Slide a knife in and lift. A clean split that fills with clear, "
            "yellowish whey is ready; milky whey wants longer."
        ),
        # Not milk curdled hot with an acid: it never sets to be cut.
        methods=("sour", "rennet"),
    ),
    Hint(
        id="cheese-tare",
        place="cheese_drain",
        text="Weigh the bowl and cloth empty first, so the curd can be weighed without them.",
    ),
    Hint(
        id="cheese-salt-half",
        place="cheese_salt",
        text=(
            "Crumble the curd, work in half the salt, taste, then add the rest. "
            "It tastes saltier once it has been pressed."
        ),
    ),
    Hint(
        id="cheese-press-cold",
        place="cheese_press",
        text="Press it in the fridge, never overnight on the counter.",
    ),
    Hint(
        id="cheese-throw-out",
        place="cheese_chill",
        text=(
            "Throw it out for mould, pink or yellow patches, slime, or a smell "
            "of yeast or ammonia. Garlic and herbs make it keep less long."
        ),
    ),
    # --- A sample tube ------------------------------------------------
    Hint(
        id="sample-no-air",
        place="sample",
        text=(
            "Press the dough down into the tube so no air is trapped under "
            "it, and level its top with the band's upper edge."
        ),
        more=(
            "A pocket of air reads as dough that has already risen. A wet "
            "finger or the back of a spoon handle packs it flat."
        ),
    ),
    Hint(
        id="sample-same-warmth",
        place="sample",
        text=(
            "The tube speaks for the dough only while both are as warm as "
            "each other: keep the dough in the box too, or the tube beside it."
        ),
    ),
    # --- Settings → AI assistant --------------------------------------
    Hint(
        id="assistant-marks",
        place="assistant",
        text=(
            "Whatever an assistant writes is marked \"by assistant\" on the "
            "timeline and the bake sheet, so its entries never pass for yours."
        ),
        more=(
            "It can log a feeding, start and finish steps, add notes and put "
            "right an entry you tell it is wrong (a correction says \"edited by "
            "assistant\"). It cannot delete or archive anything: that stays on "
            "these pages."
        ),
    ),
    Hint(
        id="assistant-new-chat",
        place="assistant",
        text=(
            "Once it is connected, start a new chat: one that was already "
            "open does not see Zakvaska's tools."
        ),
    ),
)
