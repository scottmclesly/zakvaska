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

#: Said first when a jar's tag, with the jar on the scale, started its feed:
#: which way it is being fed, and what on the scale made it so.
OPENING: dict[str, str] = {
    "same": "{jar}, with {have} of starter in it. Feeding it in this jar.",
    "clean": "{jar} is empty. Feeding into it as a clean jar.",
    "swap": "A clean jar, {have}. Feeding {jar} into it.",
}

#: Asked when a jar's tag started its feed with starter in the jar: fed
#: where it is, or into a clean jar? Nothing moves until it is answered.
ASK_NAME = "This jar or a clean one?"
#: Answered on the scale, hands full: an empty jar put on in its place is a
#: clean jar; the scale pressed twice is this jar. The buttons still work.
ASK = (
    "{jar} has {have} of starter in it. Put an empty jar on the scale for a clean jar,"
    " or press the scale twice to feed in this jar."
)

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
    "clear_it": "Something is still on it. If it is the jar, press the scale twice.",
    "wrong": "That is {got}. {jar} takes {want}.",
    "wrong_jar": "Wrong jar. That is {got}. This feed is for {jar}.",
    "unverified": "Not every ingredient was checked by its tag.",
    "heavy_jar": "{jar} weighs about {usual} empty. Is this one empty? Press the scale twice if it is.",
    "too_light": "That is lighter than {jar} weighs empty. Is it the right jar?",
    "settling": "Hold still a moment…",
    "short": "Under by {by}. Scrape some back off the spatula, or carry on with what is there.",
    "over": "Over by {by}.",
    "far_over": "Over by {by}. If that is a hand on the scale, take it off. If it went in, press the scale twice to carry on.",
    "swap": "Take {jar} off the scale, then put the clean, empty jar on.",
    "on": "On target.",
    "lifted": "Jar lifted. Put it back to carry on.",
    "ask_off": "Now put the empty jar on the scale. Or put {jar} back.",
    "ask_unknown": "That does not weigh like an empty jar. If it is one, press the scale twice.",
    "offer": "The water went over. Scale the flour to keep the ratio?",
    "wide_flour": "flour {n} of {of}",
}

ACTIONS: dict[str, str] = {
    "accept": "Carry on with {have}",
    "accept_jar": "It is empty: {have}",
    "accept_over": "Carry on with {have}",
    "redo_starter": "Back to the starter",
    "way_same": "Feed in {jar}",
    "way_clean": "Into a clean jar",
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
    "accept": "Or press the scale twice to carry on with this amount.",
    "way_same": "Hands full? Press the scale twice for this jar, or swap in an empty one.",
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

# --- seen from across the counter ----------------------------------------------

#: Over the "up next" card, above the ingredient's name.
UP_NEXT = "Up next"
#: On the card of a step that weighs nothing: what it is, not an amount.
DONE_WORDS: dict[str, str] = {
    "on": "On target",
    "over": "Over by {by}",
    "under": "Under by {by}",
}
#: How much is still to go in, under the gauge, large.
TO_GO = "+{left} to go"
#: The amount on a discard's card: what is kept, not what goes.
KEEP = "keep {keep}"

#: The colour each kind of ingredient is painted at the station when its
#: Supplies entry names none of its own. Told apart at a glance from across
#: a kitchen: no two neighbours on the colour wheel, and none of them the
#: green of "on target" or the red of "over". `station.kind_of` says which
#: kind an ingredient is.
COLOURS: dict[str, str] = {
    "water": "#2f7fc1",       # blue
    "wheat": "#e0a91f",       # bread and white flours: wheat gold
    "wholewheat": "#a8652a",  # whole wheat, spelt, bran: a darker gold-brown
    "rye": "#4f2f18",         # rye: the colour of a Borodinsky crust
    "starter": "#8a4f8c",     # the jar's own starter: plum
    "salt": "#6f7f8e",        # slate
    "sweetener": "#c2577a",   # malt, honey, molasses: raspberry
    "fat": "#c7b02e",
    "other": "#6f6457",
    "plain": "#3b332c",       # a step with no ingredient: clear, jar on, mix
}

#: Units as a voice says them ("50 g" is said "50 grams").
SAY_UNITS: dict[str, tuple[str, str]] = {
    "g": ("gram", "grams"),
    "kg": ("kilogram", "kilograms"),
    "oz": ("ounce", "ounces"),
    "lb": ("pound", "pounds"),
}


#: What is said when a jar is known (its tag read, or its weight) and its
#: feed has not started: docs/feed-flow.md, table C. Never silence.
WAITING: dict[str, str] = {
    "put_on": "{jar}: put it on the scale.",
    "steady": "{jar}: waiting for the scale to settle.",
    "asleep": "{jar}'s tag is read. Press the scale's button to wake it.",
    "zero": "{jar}'s tag is read, but the scale reads zero. If the jar is on it, the scale was "
            "switched on under it: lift the jar off and put it back.",
    "too_light": "That is lighter than {jar}'s jar weighs empty. Is it the right jar?",
    "no_empty": "{jar} has never been weighed empty, so its tag cannot start a feed. Pick it below.",
    "not_fed": "{jar} is not a jar that is being fed.",
    "no_tag": "No tag was read for what is on the scale. Pick the jar.",
    "reader_down": "The tag reader is not answering, so no tag will read. Pick the jar by hand. "
                   "To bring the reader back, unplug the counter node for five seconds and plug it back in.",
}

#: Why a tag could not be given, said on the page the button was on
#: (`?tag=<key>`). No tag request ends in silence or a bare error page.
TAG_ERRORS: dict[str, str] = {
    "none": "No tag was on the reader when the button was pressed, so nothing changed. "
            "Hold the tag flat against the reader until this page says it is there, then press again.",
    "down": "The tag reader is not answering, so no tag can be given and nothing changed. "
            "Unplug the counter node for five seconds, plug it back in, and try again.",
    "taken": "That tag has been given to something else since it was taken off this jar, so it was "
             "not put back. Hold the tag to the reader and give it from there.",
    "gone": "There is no removed tag to put back for this jar.",
}
