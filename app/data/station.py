"""The words on the feeding station's cards.

One step at a time, read from a metre or two away with wet hands, so each
card is a name, one instruction, and at most a line of help. Kept here, away
from the templates and the script, so the wording can be read and changed in
one place. `{}` fields are filled by `app/services/station.py`.

The two tips (scraping the walls, sifting) are hints like any other and live
in `app/data/hints.py`, placed at `station.mix` and `station.flour`.
"""

from __future__ import annotations

#: step -> (name, instruction). The instruction may use: jar, keep, target,
#: flour, n, of.
STEPS: dict[str, tuple[str, str]] = {
    "clear": ("Clear the scale", "Take everything off. It zeroes itself."),
    "jar_on": ("Jar on", "Put {jar} on the scale, base on, cover off."),
    "jar_on_clean": ("Clean jar on", "Put the clean, empty jar on the scale, base on."),
    "discard": ("Discard", "Take starter out until {keep} is left."),
    "starter": ("Starter", "Spoon in {keep} of starter from the old jar."),
    "water": ("Water", "Pour in {target} of water."),
    "mix": ("Mix", "Dissolve the starter into the water."),
    "flour": ("Flour", "Sift in {target} of {flour}."),
    "stir": ("Stir", "Mix the flour in until none of it is dry."),
    "summary": ("Fed", "Here is what went in."),
    "saved": ("Saved", "{jar} is fed. The clock has started again."),
}

#: What the big number is, under it.
BIG_LABELS: dict[str, str] = {
    "clear": "on the scale",
    "jar_on": "on the scale",
    "discard": "to take out",
    "discard_on": "starter left",
    "discard_short": "starter left",
    "fill": "of {target}",
}

NOTES: dict[str, str] = {
    "zeroing": "Zeroing the scale…",
    "clear_it": "Something is still on it.",
    "wrong": "That is {got}. {jar} takes {want}.",
    "wrong_jar": "Wrong jar. That is {got}. This feed is for {jar}.",
    "unverified": "Not every ingredient was checked by its tag.",
    "heavy_jar": "{jar} weighs about {usual} empty. Is this one empty?",
    "too_light": "That is lighter than {jar} weighs empty. Is it the right jar?",
    "settling": "Hold still a moment…",
    "short": "Under by {by}. Carry on with what is there?",
    "over": "Over by {by}.",
    "on": "On target.",
    "lifted": "Jar lifted. Put it back to carry on.",
    "offer": "The water went over. Scale the flour to keep the ratio?",
    "wide_flour": "flour {n} of {of}",
}

ACTIONS: dict[str, str] = {
    "accept": "Carry on with {have}",
    "accept_jar": "It is empty: {have}",
    "skip_clear": "The scale was at zero: carry on",
    "this_jar": "It is {jar}: carry on",
    "use_anyway": "Use {got} anyway",
    "done": "Done",
    "scale_flour": "Scale flour to {target}",
    "keep_flour": "Keep {target}",
    "save": "Save this feed",
}

#: Under a button the scale can stand in for, by its action.
KNOCK: dict[str, str] = {
    "done": "Hands full? Press the scale twice.",
    "save": "Or press the scale twice.",
}

#: What the page says when the scale is not sending anything.
LINK: dict[str, tuple[str, str]] = {
    "asleep": ("Scale asleep", "Tap it to wake it."),
    "connecting": ("Connecting", "The scale is waking up…"),
    "offline": ("No counter node", "Nothing is reporting from the scale. Is the bridge running?"),
}

#: Under the instruction at the water and flour steps: has the ingredient
#: been checked? `want` is what the jar takes, `got` what was tapped.
CHECKS: dict[str, str] = {
    "waiting": "Tap the {want} tag.",
    "waiting_any": "Tap the ingredient's tag.",
    "ok": "{got}: checked.",
    "override": "{got}: used anyway.",
    "wrong": "Tap the {want} tag instead.",
    "refused": "(The scale did not show it.)",
}

#: Beside each row of the summary.
VERIFIED: dict[str, str] = {
    "tag": "{name}, by tag",
    "scale": "{name}, chosen on the scale",
    "override": "{name}, used anyway",
    "none": "not checked",
}
