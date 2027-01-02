# Changelog

What changed in each release, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the numbers
follow [Semantic Versioning](https://semver.org/).

The section for a version is also its release notes: the release workflow
copies it onto the GitHub Release.

## [1.47.0] - 2027-01-01

### Added
- **"The day" is drawn for every bake under way**, not only one made
  through "Plan a bake". A bake begun with "Bake this" had its steps and
  no hours, so its page showed no day, no "Right now" panel and no Replan
  button. From its first tapped step it is now laid on the clock: finished
  steps where they really happened, the step in hand from when it really
  began, and the steps to come chained after it. "Bake next day", the home
  page and the kitchen clock follow, as for a planned bake.
- **A bake already under way is laid out too**, within a minute of
  updating. Nothing that was recorded changes: real starts and finishes,
  notes, the sample tube and the supplies stay as they were. The hours
  are counted from now, never from a time gone by, so no alert is sent
  for a step that is already late.

## [1.46.0] - 2027-01-01

### Added
- **A sample tube's level can be dragged, like a jar's.** On The box page
  the line at the top of the dough in a tube is now a handle: drag it to
  where the dough really stands (or use the arrow keys) and press Save.
  The readings round that photograph move by as much, so the rise, the
  card and the alert all follow the corrected level. The line can go
  below the lower band and above the upper one. What the camera read is
  kept as it was; the sample, its name and its alert are untouched.

### Fixed
- **A tube's lines were drawn off its rings.** A tube put back a little
  higher or lower than where its bands were learnt, or one whose box was
  drawn again, was read correctly (the reader finds the upper ring and
  measures from there) but drawn from the old marks, so all three lines
  floated above or below the real rings and dough. Each reading now keeps
  where the two rings stood on its own photograph, and the page draws
  them there. It shows from the first photograph taken after updating.

## [1.45.0] - 2026-12-30

### Changed
- **After a feed the box lines itself up.** Jars go back a little off and
  the tags hang somewhere else, so the view sometimes never matched the
  photograph the jars' boxes were drawn on again: every photograph was
  left out, no jar was read, and the boxes had to be drawn again by hand.
  Now, once three photographs running after a feed show the same view
  (about ten minutes with nothing touched), that view is taken as the
  normal one and the jars and tubes are read from it. Nothing is asked.
  It waits while a feed is under way at the station, and it does not
  apply to a view that moves with no feed, to the light being off, or to
  a photograph you left out yourself.
- The boxes stay where they stood; a jar put back well off its place
  still wants its box drawn again. Finding a moved jar by its outline or
  its coloured band was tried on the last five feeds and was not reliable
  enough to move a box by.

## [1.44.1] - 2026-12-30

### Fixed
- **Drawing a jar's box again reads the tubes too.** After a feed the jars
  stand a little off and the photograph is left out; drawing a jar's box
  on it made it the normal one and read the jars, but not the tubes, so a
  sample missed that photograph. The same when a photograph left out is
  said to be normal.
- **A tube's box stays over its tube when the jars' boxes are redrawn.**
  The jars' boxes moved to the new photograph and the tubes' stayed where
  the camera used to stand.
- A stripe cut off by the top of a tube's box is not taken for a ring, and
  rings that are only a guess are not swapped for stripes seen over dough.

## [1.44.0] - 2026-12-30

### Fixed
- **A tube with dough in it is read even if it was never seen empty.** The
  camera learnt a tube's two rings only from the empty tube, and drawing a
  tube's box again threw them away: a box redrawn over a filled tube left
  it unread until it was emptied, with no line and no card on The box page.
  Now the rings go with the tube when its box is redrawn, and a tube first
  seen with dough in it is read by the upper ring still in sight: the fill
  line is the top of the dough when it stands at the lower ring, or the
  ring spacing of another tube when it has already risen. Rings made out
  that way are a working guess, and the tube's own take their place the
  next time it stands empty.
- **Drawing a tube's box again keeps its sample.** The sample, its name,
  what it has read and its alert all stay.
- **The box page shows the places that hold a tube, and only those.** An
  empty place has no card and no lines. A tube that is there but cannot be
  read has its card, saying "no bands".
- A place with nothing in it reads as "not in its place" before its rings
  are known too, not as "no bands seen yet".

## [1.43.0] - 2026-12-30

### Changed
- **A sample that belongs to no bake is done by what it is called.** One
  with "dough" in its name alerts at the bulk ferment's rise (50% unless
  changed in Settings), one called a levain, starter or sponge at the
  levain's (100%). A sample with no name, or a name that says neither,
  still alerts when it has doubled. The tile on The box page counts toward
  the same figure.

### Fixed
- **A tube emptied and filled again between photographs is new dough.** The
  old sample ended only when the tube was seen empty or gone twice running,
  so a quick refill left last night's levain open under the new dough's
  name, and its fall read as "stopped rising". Dough standing well lower
  than it did, after a photograph that did not show it or a stretch with no
  photograph, now ends the old sample where the gap began and starts a new
  one from there. Dough that falls from one photograph to the next is still
  the same sample.

## [1.42.0] - 2026-12-29

### Added
- **A sample tube alerts by itself.** Dough in a tube that belongs to no
  bake needs nothing set up: when the sample has doubled (two photographs
  running), or has clearly stopped rising short of that, the tube says so in
  the banner and on the phone, once. Taking the sample out ends the alert.
  A sample that a bake's step is waiting for is still that step's.
- **A sample can be named.** "Wheat levain" in Tube 1: the name is on its
  tile and in its alert, and goes when the sample is taken out. Settings,
  Proofing box, under the tubes.

### Fixed
- A tube nudged out of sight for a photograph or two and seen again with its
  dough no lower is the same sample, measured from where it began, and not a
  new one starting from nothing. A tube seen empty in between is a new one.

## [1.41.0] - 2026-12-29

### Added
- **Aim the camera** (Settings, Proofing box). For ten minutes the box
  sends a photograph every few seconds and not every five minutes, so jars
  and tubes can be placed, and the lens turned, while watching what the
  camera sees. The page shows how sharp the picture is beside the best seen
  since Start, what each tube's place shows (empty with both bands seen, a
  sample, not in its place), and the boxes drawn for the jars and tubes.
  These photographs are shown and not kept: no levels are read from them
  and nothing is concluded from a hand in the box. Needs box node firmware
  0.3.4, which is in this release (Settings, Connections, Update).

- **Tubes on The box page.** Each tube whose bands are known is drawn on
  the photograph: its fill line dashed, as a jar's fed line is, the double
  line above it, and the dough's top between them. It has a small tile in
  the row with the jars, in the order they stand: its rise, the rise its
  step is done at and the bake it belongs to, or "empty".

### Fixed
- A tube whose bands are known keeps them: printed graduations or a smear
  that look like a second pair of stripes no longer replace them. Drawing
  the tube's box again is what forgets them.
- Drawing a tube's box again takes back a "sample" the newest photograph
  seemed to show through the old box.

### Changed
- The Jars in view page says at what time its photograph was taken, and
  that the box sends one every five minutes, in place of "moments ago".

## [1.40.1] - 2026-12-29

### Fixed
- **Rings drawn on a sample tube with a marker pen are seen.** They are thin
  and let light through, and the reader was looking for bands as dark as
  dough: both real tubes read "no bands seen yet". A band is now any thin
  dip in the light behind the tube.
- A tube's place a few pixels off still finds the tube. The lit part of a
  tube between two jars is about a dozen pixels wide.
- Dough that has climbed well past the upper band is still read, where
  before so little light was left in the tube's box that nothing was.
- A tube's bands are learnt only while it stands empty, never over dough.

### Changed
- The Jars in view page says when its photograph was taken. The box sends
  one every five minutes, so something just moved is on the next one.

## [1.40.0] - 2026-12-29

### Added
- **Sample tubes in the proofing box.** A pinch of the dough, or of the
  levain, in a tube stood between the jars is read by the box's camera with
  every photograph, and a rise is done when the sample says so and not when
  the clock does.
  - A tube wants **two black bands** right round it: the top edge of the
    lower one is where it is filled to (0%), the bottom edge of the upper one
    is double that (100%). The camera learns both the first time it sees the
    tube standing empty, and reads the dough's top between them.
  - A tube's place is drawn on the photograph like a jar's (Settings,
    Proofing box, Jars in view, "A sample tube"). The page says what the
    camera makes of each: empty, a sample, not in its place, or no bands
    seen yet.
  - **Going in and coming out is seen, not asked.** Dough in a tube that had
    none starts a sample; the tube empty or gone on two photographs running
    ends it. A sample that appears within 45 minutes of the start of a step
    that was waiting for one is that step's. Any other is offered on the
    bake's page ("Tube 1 is this dough") and never guessed.
  - **Which steps wait for a sample.** A recipe's stage can say how far a
    sample rises for it to be done ("Sample rise %" on the recipe form).
    Without a figure of the recipe's, a bulk ferment waits for 50% and a
    levain's rise for 100%, both set under Settings, Reminders, and only
    once a tube has a place. The step in hand then says "Take a sample".
  - **On the bake's page**: a drawn tube filled to where the sample stands,
    with the mark where the step is done, the rise plotted since it went in,
    and when it will get there at its present pace.
  - **An alert from the rise.** The second photograph running at or over the
    step's figure rings "the sample has risen 52%: Shape now", in the banner
    and on the phone. A sample that stops short and turns down says that
    instead. While a sample is being read, the step's clock does not ring at
    its planned end; with no tube, or one not read for 20 minutes, it does.
  - An assistant reads the sample's rise with the step (`get_bake`).
- The jar tracker leaves the tubes' places out of what it matches, so a tube
  going in or out does not make a photograph "busy" or "moved".

No banded tube has been photographed yet: the reader was built against drawn
tubes and against the box's own photographs with bands and dough painted in.
Its thresholds are first settings.

## [1.39.0] - 2026-12-28

### Added
- **A warmed curd can cool in its whey.** A cheese whose curd is warmed can
  now say how long it is then left in the whey, off the heat, before it is
  ladled out: "Then cooled in the whey for" on the planner and on a cheese
  recipe, empty for a curd that is ladled out warm. It is a step of its own,
  "Cool in the whey", between warming and the cloth. Three hours is the
  starting figure for a covered gallon and is an estimate.
  - While it cools the page says so by the clock, and takes a temperature:
    one at or under 26 °C (79 °F) says it is cool enough, whatever the clock
    says.

## [1.38.1] - 2026-12-28

### Changed
- The graph on the Jars page is called **Rise projection**; it was "The next
  while", and it now looks back as well.

## [1.38.0] - 2026-12-28

### Changed
- **The projected rise and the real one are on one graph, in one card.**
  1.37.0 put what the box's camera saw in a card of its own under "The next
  while", where it could not be read against the plan. It is now on "The next
  while" itself, and on the same graph on a jar's own page: a line in the
  jar's colour over that jar's curve, on the curve's own scale (the top of
  the curve is the jar's usual peak), with a dot where the camera saw it
  peak. The difference is in words beside the jar's name, as much as fits.
  - The graph looks back as well as ahead once the box has something to
    show: a day, or to the feed before last when a jar was only just fed, so
    one whole rise is always there to set against its projection. What is
    ahead is as far as it was. With no box, nothing changed.
  - The "Projected and real" card is gone.
  - Still for comparison only: it changes no prediction, plan or alert.

## [1.37.1] - 2026-12-28

### Fixed
- **The words beside a jar on "Projected and real" stay inside the card.** A
  long line ran past its edge; it now says only as much as the row has room
  for, the latest feed first.

## [1.37.0] - 2026-12-28

### Added
- **Projected and real, on one graph**, on the Jars page under "The next
  while". A row a jar over the last 48 hours, on one time axis with the now
  line and a scale in percent. Dashed and neutral is the rise the plan
  projected, with an open circle at its peak; solid in the jar's colour is
  what the box's camera saw, from when the fed jar had settled, with a dot at
  its peak. Beside the name it says the difference: "projected 08:14, peaked
  13:39, 5 h 25 min later", or "still rising, 118% now".
  - The projection is drawn to the jar's usual peak: the middle one of the
    feeds the box has seen peak. Before three of those the height is not
    predicted, the row says so, and it is drawn to 100%.
  - A peak is called only once the level has clearly turned down. A stretch
    with no photos is left as a gap.
  - For comparison only: what the camera saw changes no prediction, plan or
    alert.

## [1.36.0] - 2026-12-28

### Fixed
- **No jar shows a rise it cannot have just after a feed.** Old Rye showed
  213% twenty-one minutes after its feed: it was photographed 37 seconds after
  the feed with the jar still on the scale, the empty place read as a jar a
  tenth full, and that became the level it "rose" from. A level read while the
  jars are in hand no longer counts, whether it reads low or high. The level a
  jar was fed at is taken once three photographs in a row agree on it, or at
  once when you set the line yourself, and a level left behind by a jump in
  the first hour is dropped. Until then the jar says **settling** in place of
  a percentage, on The box page and in the jar's card on the Jars page.

### Added
- **The jars are expected to move after a feed.** While a feed is under way at
  the station, and for half an hour after any jar in the box is fed, a photo
  that does not match the jar boxes is what a feed looks like. It is still
  left out, but nothing is asked: no "The view has moved. Line up the jars",
  and Settings says it is expected. If the view still does not match after
  that, it asks as before.
- `scripts/replay_rises.py` replays every feed in a notebook, read-only, and
  lists any jar that shows a rise it cannot have had in its first hour.

### Changed
- **The lines on the box's photo say what they are.** The dashed line is the
  level the jar was fed at, which is 0%: it now carries the word "fed" and
  reaches past the jar's side, so it shows on every jar, also when the level
  stands on it. The short line at the jar's foot is gone; it read as the 0%.

## [1.35.5] - 2026-12-27

### Added
- **Rating and Fizz beside Taste on a kvas**, under "How is it?", from the end
  of the ferment. They are the result's own fields, so they are already filled
  in when the result is recorded, and the brew stays under way until then.

## [1.35.4] - 2026-12-27

### Fixed
- **The taste of a kvas can be written down after the ferment.** Taste was only
  asked while it fermented, and gone the moment that step was ticked off, just
  when a brew is tasted. "How is it?" now stays on the brew's page until the
  last step is done, with Taste in your own words. It carries into the result
  and does not finish the brew.

## [1.35.3] - 2026-12-27

### Fixed
- **Start works on a freshly opened Cheese or Kvas planner.** The button, and
  the slider beside it, led to an address that does not exist until some field
  had been changed, so a batch could not be started. Broken since 1.33.0.

## [1.35.2] - 2026-12-26

### Changed
- **Right now is on each brew's and each cheese's own page only.** The Kvas and
  Cheese pages are back to the shelf and the planner.

### Fixed
- A brew poured into another no longer lists raisins to weigh out. They go in
  with the brew that is bottled.

## [1.35.1] - 2026-12-26

### Fixed
- **Two jars in the box no longer swap names by themselves.** The box checks
  the coloured band under each jar, and took the dark floor under the middle
  jar for a blue band, so Rye DIY and Wheat DIY changed names without moving.
  It now looks only where the band is, needs the colour to be clearly stronger
  there than under any other jar, and does nothing when it isn't sure.

## [1.35.0] - 2026-12-26

### Added
- **Right now on the Kvas and Cheese pages.** Every batch under way has the
  bakes' own panel under the shelf: the step it is on, what comes next, and the
  buttons, which bring you back to the page you pressed them on.
- **Poured into another brew.** A brew strained into another one's vessel says
  so (Status, or put this brew away). Its page then follows the other brew,
  with that one's step and buttons, and nothing is counted or rung twice.

### Changed
- **A finished kvas or cheese keeps its Right now**: how long it is good for,
  and the one thing left, writing it up or making it again.
- **What to make** shows every cheese at once, over as many rows as it takes.

## [1.34.0] - 2026-12-26

### Added
- **Cheeses in the recipe book.** Nine to begin with, on a shelf of their own
  beside the breads: cottage cheese, farmer's cheese with herbs and garlic,
  queso blanco, lemon ricotta, queso fresco, Neufchâtel, quick mozzarella,
  creamed cottage cheese and milk kefir. Each scales to the milk in hand, keeps
  its versions, and names its source. Write your own beside them.
- **Choose the coagulant**: kefir, buttermilk, kefir grains, rennet tablets,
  lemon juice, vinegar or citric acid. The dose, the warmth and the hours
  follow it. Rennet is counted in the quarters a tablet breaks into, from what
  your own packet says one sets, and its set is followed in minutes.
- **Again, changing one thing.** A finished batch offers the same again with
  another coagulant, warmer, drained longer or saltier, and the two stand side
  by side with what was changed on top.
- **Gallons.** Settings, Units has Liquids: gallons, quarts and cups, or
  litres. Until you choose, it goes with the temperature. Cheese and kvas both
  follow it; what is stored does not change.

### Changed
- **Cheese is milk white**, in the light and in the dark.
- Its icons, figures and forms are the ones the bakes use.

### Fixed
- The "hands on" mark no longer touches the name of its step.
- One cup is "1 cup", never "1 cups".
- A backup from an earlier version can be restored again: once it held an
  ingredient list, it was refused.

## [1.33.0] - 2026-12-26

### Added
- **Cheese and kefir.** A section of their own beside Kvas, in cream. Say how
  much milk ("5 gal" is fine), what it is started with and how warm it stands,
  and the plan is laid on your day, forward from now or back from when you want
  it. Warming the curd, pressing, salt and herbs are there if you choose them.
- **A batch says how it is doing.** The hours and the temperature first, then
  what you see, taste or measure: a look or a pH moves the plan and its alerts.
- **The salt is worked out from the curd.** Weigh what came out of the cloth
  and it says how many grams, with the yield, the whey and how long it keeps.
- Its steps are on the kitchen clock and among the alerts, milk and salt come
  out of your supplies, and the assistant can read a batch.

## [1.32.1] - 2026-12-26

### Fixed
- **The box looks for its air sensor again** (box firmware 0.3.2). The search
  had been left switched off until the sensor was wired to the XIAO, so one
  wired there would never have been read. It is found within a minute of being
  plugged in, with no restart. Update the box from Settings, Connections.

## [1.32.0] - 2026-12-26

### Added
- **Rye malt along with the crusts.** Say how much when you plan a brew of
  kvas, or on a brew under way until it is strained. It is in the weigh-out,
  with the water it holds, comes out of your supplies, and is there when you
  brew it again.

## [1.31.2] - 2026-12-25

### Changed
- **The clock opens the task under way.** Pressing it goes to the bake or brew
  that is due next, and pressing a mark on the dial goes to what that mark is
  about. It offers to set a timer only when nothing is under way.

## [1.31.1] - 2026-12-25

### Fixed
- **"Holds less than it was fed" no longer shows for a jar that was just fed.**
  The box can take its photograph while the jar is still on the counter, and
  the empty place was read as a jar nearly full. Every true level after it then
  looked like starter taken out, and the jar's rise was not shown. A level that
  is gone for good within an hour of the first photograph after a feed is now
  left out.

## [1.31.0] - 2026-12-25

### Added
- **Fresh bread or dried crusts.** The kvas planner asks which you have. For
  fresh bread it says how much to put in to end up with the crusts the brew
  needs, and gives the drying a step of its own, at 175 °F unless you say
  otherwise.
- **Drying and toasting have a progress bar**, and drying counts the grams
  down: bread, what it weighs about now, and the crusts it is heading for.
  Weigh the bread on the way and the rest is worked out from that.
- **The crusts weigh…** Type what you really have before the water goes on,
  and the litres, water, sugar and yeast fit it.
- A brew already started from dried crusts can be told that fresh bread is
  drying for it, and since when.

### Fixed
- On a phone the Ask button no longer covers the Settings tab.

## [1.30.1] - 2026-12-25

### Added
- **Ask on the kvas pages.** The assistant's button is on the kvas shelf, the
  planner and each brew. On a brew it opens a conversation about that brew,
  and the assistant can read all of it: amounts, steps and every check.

### Fixed
- The header's icons are one size, on every page and on the phone's bar. The
  current section's was larger, and the drawings filled their space unevenly.

## [1.30.0] - 2026-12-25

### Added
- **Kvas**, a section of its own beside Jars, Recipes and Bakes, in a darker
  brown. It is laid out as the bakes are, so there is nothing new to learn.
- **Ratios.** Pick rye crusts or red rye malt, yeast or your own rye starter,
  and the litres you want, or type the crusts you have and get the litres.
  Every ratio is grams to a litre and can be changed.
- **The timeline**, from when you start or back from when you want to drink
  it, on the same chart as a bake, checked against your busy hours. The
  ferment follows the temperature and how sour you like it.
- **How the brew is doing.** A bar from too early to too late, moved by the
  temperature and by what you taste, feel or measure: taste, bubbles, pH,
  the squeeze of a bottle, and the vessel's weight, which gives a rough
  figure for the alcohol. The plan and its alerts move with it.
- Brews are on the kitchen clock, in the alerts and on your phone, take
  their ingredients from Supplies, and are in what the assistant can see.

### Changed
- With four sections the header keeps them in one fixed order in the middle.
  The section you are in is still the large one.

## [1.29.0] - 2026-12-25

### Added
- The box's photograph shows where each jar's level is read: a line at the top
  of the starter, a dashed one where the rise is measured from, and the foot
  of the jar. A line that is off can be dragged to the right place and saved.

### Changed
- A level marked by the baker, there or on Mark the rise, now corrects the
  jar's rise: that photograph's, and the ones round it that were read the same
  way. Before, marks were only kept for training.

## [1.28.3] - 2026-12-25

### Changed
- The box's page fits one screen. The jars' cards are on the photograph over
  the jars and the last day's chart is along its foot, with the part where the
  levels are read left clear. On a phone they are cards under it, as before.
- The gauges are slimmer, and light up only the zone the reading is in.

## [1.28.2] - 2026-12-25

### Removed
- The settings button on the box's page. The header has one just above it.

## [1.28.1] - 2026-12-25

### Changed
- On the box's page the photograph is the full width, and the gauges stand on
  it, upright, at its left and right edges: temperature and humidity in green,
  amber and red, with the heater under the temperature.

### Fixed
- A jar's rise is never under zero. It was measured from the first level read
  after a feed, which could be the smear on the glass above the starter. It is
  now measured from the lowest the starter has stood since the feed.
- A jar that holds less than it was fed says so, and shows no rise, instead of
  a large negative one.
- One misread photograph no longer puts a spike in the rise, and a jar fed
  more than two days ago is still measured from its own feed.

## [1.28.0] - 2026-12-25

### Changed
- The box's page is redrawn: the photograph, dials for the air, the humidity
  and the heater, a tile for each jar with its rise and curve, and the last
  24 hours of all of them on one chart. When something is wrong it says so in
  one line, with a button to where it is put right.
- Everything that sets the box up is in Settings, under Proofing box: where
  the jars are in the picture and which photos are left out, the heater, the
  probes, and marking the rise.
- Pressing anywhere on the kitchen clock sets a timer. Its button is gone.

## [1.27.3] - 2026-12-25

### Changed
- The proofing box on the shelf is as tall as it was. Its window is still
  cropped to the jars at the sides, and shows more over and under them.

## [1.27.2] - 2026-12-25

### Fixed
- A jar whose feed is late is marked on the clock at its next planned feed.
  It had no mark at all.

## [1.27.1] - 2026-12-25

### Changed
- The proofing box on the shelf shows its jars and not its walls: the window
  is cropped to the jars' own boxes and five in a hundred round them, follows
  them when the camera moves, and the drawn box takes the window's shape.

## [1.27.0] - 2026-12-25

### Added
- The kitchen clock is always up on the home page, bake or no bake. Its hands
  tell the time, and the next action of everything under way is a mark on the
  dial, where the hour hand will point when it is due: a square is a bake's
  next step, a diamond a timer, a dot a jar's next feed in its cap's colour.
- Timers for anything outside a bake: "Set a timer" on the clock, as many at
  once as you like. One that runs out chimes on an open page and rings
  through the alerts, so the banner, the desktop notification and the phone
  push all have it, when it ends and not at the next minute's look.

### Changed
- The clock's hands used to point at a bake's next step. With several things
  running they show the time instead, and each bake has a line beside it.

## [1.26.3] - 2026-12-25

### Added
- Pointing at a jar on the shelf opens a card with how it is: its rise since
  the feed as a small curve, the rise now, the highest and when, when it was
  last fed and when it is next due. The keyboard opens it too.

### Changed
- The rise is no longer written on the drawn jars. The level in the glass
  and the line left at the peak still show it.

## [1.26.2] - 2026-12-25

### Removed
- The labels under the shelf: each jar's flour, which is on the jar's own
  page, and the age of the box's photograph. With the newest photograph
  left out, pointing at the box says why the jars are not read.

## [1.26.1] - 2026-12-25

### Added
- When the box's newest photograph is left out (something else in the box,
  the view moved), the slip under the box says "jars not read", so a jar
  with no level on the shelf has its reason beside it.

## [1.26.0] - 2026-12-25

The proofing box stands on the shelf, and the jars show their real level.

### Added
- The proofing box is drawn at the end of the jars' shelf, with its newest
  photograph in its window and the air temperature on its panel. Pressing it
  opens The box. With nothing measuring the air the panel shows dashes and
  says there is no temperature reading; with no photograph for twenty
  minutes the window dims and says how old the last one is.
- Each jar the box is reading is filled to its real level, with the rise
  since its feed written on the glass. Once the starter falls back, a line
  stays where it peaked. A reading the camera is not sure of is marked with
  "~" and a dashed edge; one more than half an hour old is not shown, and
  the jar is drawn from its plan as before. A jar's own page shows the same.
- The shelf refreshes itself every half minute, like the rest of the page.

### Changed
- Mark the rise and Calibrate probes are in Settings, under a Proofing box
  tab that is there once a box has reported. The training set (collecting, counts, download, checking the
  photographs again) moved with the marking, off The box. A paired phone has
  the tab beside Supplies and Equipment.

### Removed
- The "Proofing box: quiet" line under the jars.

## [1.25.3] - 2026-12-24

The box follows jars that changed places.

### Changed
- When two photographs in a row show the same jars in each other's places,
  going by their band colours, the boxes go with the jars: each jar's box is
  now where it stands, that photograph becomes the one later photographs are
  matched to, and the readings go on under the right names. Before, every
  photograph after a swap was left out until the boxes were drawn again. A
  swap seen on one photograph alone (a hand in the box) still moves nothing.
  The Box page says when the boxes last went with a swap.

## [1.25.2] - 2026-12-23

A tag reader that stops answering is said everywhere, and no tag button is
left waiting without a reason (counter node firmware 0.6.6).

### Fixed
- "Give this tag to ..." no longer sits greyed under a spinning cursor. The
  button waits for a tag on the reader; with the reader not answering none
  could come, and the busy cursor made it look like the app hanging. A
  button that is waiting now shows a plain not-allowed cursor, the line
  beside it says in red that the reader is not answering and what to do,
  and pressing a tag button with no tag there comes back to the same page
  with the reason, never an error page.
- A tag removed from a jar can be put back without the reader: "Put back
  the tag it had". Removing a tag to give it again while the reader was down
  left no way back.
- The home page and the feeding station say at the top when the counter's
  tag reader is not answering, and a jar on the scale is told that, not "No
  tag was read".
- A tag form that gets no answer in ten seconds gives its buttons back and
  says so; a page that has lost touch with Zakvaska says so and stops
  offering the tag it last saw.
- The log writes an unanswering reader once an hour, not once a minute.

### Changed
- Counter node firmware 0.6.6: each report of a reader that is not
  answering says how the bus stands (whether the reader's address answers,
  and whether the tap tag on the same wires does), so a dead reader and a
  dead cable can be told apart from the log. The node can cut the reader's
  power itself when it is lost, on a board with a switch on the reader's
  supply (the C6: Grove port D8). Without that switch a reader that has
  stopped answering still needs the node unplugged: no software resets it.

## [1.25.1] - 2026-12-23

### Fixed
- "Check the photos again" looks at the jars' colours too, as a new
  photograph does, so photographs taken with jars in each other's places
  before 1.25.0 are found "misplaced" as well.

## [1.25.0] - 2026-12-23

The box knows its jars by their colour, and stops at the gap under a ribbon.

### Added
- Each jar's colour (its silicone band, set on the jar's page) is looked for
  just under its box. When the jars have been put back in each other's
  places, the photograph is left out as "misplaced", so no reading goes to
  the wrong jar, and the Box page says which jar is where. Set on the box's
  photographs from 13 to 23 Dec: none of 236 normal ones flagged, all 151
  with the red and blue jars swapped flagged. A grey band cannot be told
  from the shelf, so a grey jar is checked only by a coloured one in its
  place.

### Changed
- The rise reader ends the column at a clear gap even where the backlight is
  dim: a row counts as starter only if it lets through little more light
  than the jar's floor. On the last good day of photographs Rye DIY read
  full 117 times, at the ribbon above the gap; now none.

## [1.24.0] - 2026-12-21

The box follows its jars, says when it does not look normal, and reads the
starter, not the residue above it.

### Added
- The jar boxes follow the jars. Each photograph is matched to the one the
  boxes were drawn on: a camera nudged on its tape, or a jar put back a
  little off after a feed, moves the boxes with it.
- A photograph where the box does not look normal is left out: the light
  off, a view the boxes no longer match (the camera re-aimed, the jars set
  out differently), or something else in the box (a proofing basket). It
  gets no reading and is not offered on Mark the rise. The Box page says
  why, with "This photo is normal" and "The box is like this now"; the
  baker can leave any photo out too ("Something else is in the box", or N
  on Mark the rise). The export keeps marked ones, with why in `box_state`.
- "Check the photos again" on the training set goes through the kept
  photographs against the boxes as drawn now. A marked photograph keeps the
  box its mark was given in.

### Changed
- The rise reader takes "starter" to be what the jar's floor looks like,
  dark and even, so residue on the glass with light between it is not the
  level, and a wide label sitting on the starter stops it at its lower edge.
  Set on the box's first week against the baker's marks: within a tenth of
  the jar of the marks he placed himself on 72-94% per jar, from 11-68%.

## [1.23.4] - 2026-12-17

The tag reader is left alone while it waits. Counter node firmware 0.6.5.

### Fixed

- **The reader froze within the hour of each power-up.** Since 0.6.4 the
  node set the PN532 up again once a minute while no tag was on it. After
  each power-up it froze 1 hour, 3 minutes and 22 minutes later. Each time
  it held the I2C clock line low, and no restart of the node could clear
  that. 0.6.1, which never did this, went days between freezes. 0.6.5 sets
  the reader up again only when a jar comes to rest on the scale and no tag
  is read, which is when a deaf reader matters.

### Known

- A reader that has frozen this way still needs its power cut: unplug the
  counter node for five seconds. The node restarting itself leaves the
  reader powered, so it cannot help.

## [1.23.3] - 2026-12-16

Marking the rise says what it wants.

### Fixed
- Save on Mark the rise was switched off until the jar picture had been
  clicked, and gave no sign why. It now always presses: with no line yet it
  points at the picture and says to click the top of the starter first.

## [1.23.2] - 2026-12-16

A jar on the scale is always answered. Counter node firmware 0.6.4.

`docs/feed-flow.md` is now the whole flow as one table: every state of the
tag reader, the scale link, the idle app and the feed, every event, the
exact figures, and what the baker sees. The code is written to it and
`tests/test_feed_flow.py` walks its rows.

### Fixed

- **The tag reader was being put to sleep by its own cure.** 0.6.3 powered
  the PN532 down and up every three hours; fourteen minutes after the first
  such refresh the reader stopped answering and stayed that way for 22
  hours. 0.6.4 never powers it down. It sets the reader up again every
  minute while no tag is read (cheap, and it cannot hang it), and again the
  moment 100 g or more comes to rest on the scale with no tag read: a jar
  just put down is exactly when a deaf reader matters. If a tag reads right
  after that, the node counts a `cure` and the notebook's log warns: that
  count is the check for this fault coming back.
- **The reader's health check read the wrong register.** 0.6.2 and 0.6.3
  read 0x6302 (TxMode) for "is the antenna driven"; it is 0x6304
  (TxControl). Every answer from the reader is now checked to be the answer
  to the command that was sent.
- **A jar whose tag was read while the scale said zero got nothing.** A
  scale switched on with the jar already on it reads zero, and the feed
  silently did not start. Now every page says what is wrong and what to do
  ("the scale reads zero: lift the jar off and put it back"), and when the
  jar is lifted the scale is zeroed so that it reads true when the jar goes
  back. The same for a scale that is asleep, a jar lighter than it should
  be, and a jar never weighed empty: words, never nothing.
- **A jar stays known while it stands there.** The tag had to be read
  within 20 s of the jar coming to rest; a jar left on the reader while the
  scale woke was forgotten.
- **A jar whose tag cannot be read is known by its weight.** If nothing
  reads within four seconds and exactly one jar weighed this after its last
  feed on the scale (within 10 g, no other jar within 25 g), its feed
  starts, asking "this jar or a clean one?" as ever and written down as
  identified by weight. If not, the page says no tag was read.
- **A lid is not another jar.** A clean jar 26 g heavier than its recorded
  empty weight (its lid) was refused and wanted a button. The band is 40 g
  now, both ways.
- **The scale pressed twice answers every question in a feed**: "something
  is still on it" (it is the jar), "is this one empty?" (it is), "over by a
  lot" (it went in), and a jar that weighs like no empty jar the notebook
  knows (it is a clean one). Each used to need a finger on the screen.

## [1.23.1] - 2026-12-15

The day keeps the step in hand.

### Fixed

- **A step under way keeps its whole span on "The day".** It is solid from
  when it began to now and outlined, in the accent, from now to when it is
  meant to end: a cold retard to the hour you chose to bake, any other step
  its planned length from when it really began. A night in the fridge drew
  as a tick at 23:19 and then nothing until the score. A step still going
  past its end is solid to now and drawn as overdue.
- **The preheat is named** even when its band is too narrow to hold the
  word, and has no outline, so it no longer looks like a step overlapping
  the score and the bake. A two-minute step such as the score is always at
  least a visible mark.

## [1.23.0] - 2026-12-15

Bake next day.

### Added

- **"Bake next day" on a bake's Right now panel.** While the shaping is
  going, just after it, or in the first half hour of a final proof on the
  counter, a button turns the final proof into a night in the fridge. It
  asks when you want to bake, opened on twelve hours from now, and says as
  you change it how long the loaf will be in the fridge. Outside the
  recommended window (12 to 24 h for a wheat dough, 8 to 16 h for one that
  is half rye or more) it warns what that will do, and still lets you save.
  Counter mode has the button too.
- The proof becomes **Cold retard (fridge)** at about 38 °F, started now if
  the shaping is done, and ends at the hour you chose. The bake and cooling
  follow it; the oven's preheat heads-up comes before that hour, and
  nothing else rings in between. Re-planning keeps the hour. The step's
  note says when it was chosen.
- **Back to tonight** under the panel while the loaf is in the fridge puts
  the proof back as it was and re-plans the evening from now.
- Tips for the fridge step: cover it well, bake it straight from the cold
  (a rye: look for the cracks first).

## [1.22.2] - 2026-12-14

Firmware 0.6.3.

### Fixed

- **A healthy tag reader is no longer taken for a deaf one.** 0.6.2 read
  the reader's antenna register once a minute and woke the reader whenever
  the antenna bits were not both set, but a reader that was fine read that
  way too, so it was woken every minute. The register is now only written
  in the log. The three-hourly sleep and wake, and the wake when the
  reader stops going round, are unchanged.

## [1.22.1] - 2026-12-14

The counter node's tag reader stops going deaf. Firmware 0.6.2.

### Fixed

- **The tag reader no longer goes deaf after a day and a half.** The PN532
  on I2C stopped hearing tags after about forty hours of power each time
  (8, 12 and 14 December) while still answering the node, so the node
  thought it was fine and its own restart, which leaves the reader powered,
  did nothing. The node now puts the reader to sleep and wakes it every
  three hours when no tag is on it, which starts its radio afresh; checks
  once a minute that its antenna is really on; and wakes it at once if the
  antenna is off or its polling stops. Settings → Counter node says so while
  it happens.
- **What the reader does is written down.** Each change in the reader's
  state goes into the server log with how long the node had been up, how
  many polls and wake-ups it had done, and its free memory, so a reader that
  fails again can be traced instead of guessed at.

## [1.22.0] - 2026-12-13

The feeding station, after a real feed with full hands.

### Changed

- **Pressing the scale twice answers at once.** The second press counts the
  moment it lands instead of after the hand comes off, and the first gets a
  single soft tick straight away so it is known to have been felt. The two
  have to land within two seconds of each other (it was three), so two
  unrelated touches are less likely to pair up.
- **"This jar or a clean one?" needs no mouse.** When a hungry jar's tag
  starts its feed with starter in it, the station says: put an empty jar on
  the scale, or press the scale twice to feed in this jar. Lift the old jar
  off and put an empty one on, and if it weighs within 25 g of an empty jar
  the notebook knows (this jar's, its type's, any other jar's), it is taken
  as the clean jar and weighed there and then. The old jar put back is
  still a question. The two buttons are still there.
- **A jar with no flours of its own on the station is named by the jar**:
  its flour supply, else its flour type, and only then the last feed. A
  stopgap feed (bread flour in a rye jar) is no longer repeated aloud.

### Fixed

- **The scale's tare button pressed in the middle of a feed** no longer
  stops it. The scale reports every tare; the feed now carries on from what
  the scale read the moment before, so the jar, the starter and the water
  already in are kept, and the flour goes on counting from where it was.
  The tare is written on the feeding (`scale_log["tared"]`). The station's
  own zeroing at the clear step is unchanged.

## [1.21.0] - 2026-12-13

The proofing box collects a training set for its rise reader.

### Added

- **Training set**, on the Box page. "Start collecting" keeps every
  photograph whole instead of thinning it after three days, and keeps the
  ones already on disk. Each photograph remembers where every jar's box was
  when it was taken, so a box redrawn later does not change an old one.
- **Mark the rise** (`/box/label`): one jar in one photograph at a time, the
  jar large and the whole frame beside it. Click the starter's top, take the
  reader's own line with one press, or say "can't tell". Right after each
  feed comes first, then one photograph every half hour through the rise,
  then the ones the reader was unsure of. Keys: Enter, R, X, S.
- **How far along**: photographs, marks and marked rises for each jar, and
  how often the reader agreed with the marks. A rise counts once six
  different half hours after its feed are marked; ten a jar is enough to
  train a model on.
- **Download the set**: one zip of photographs, a crop of each jar, a
  `labels.csv` with each mark beside the reader's own reading and the time
  since the feed, and `feeds.csv`.

## [1.20.0] - 2026-12-12

The assistant can put a wrong entry right.

### Added

- **Corrections**, for the panel and every connected assistant. Tell it what
  is wrong and it changes only that, with the same checks as the page's own
  form:
  - `edit_feeding`: a feed's time, amounts, flour, temperatures or notes;
  - `edit_note`: a note on a jar, or whether it said the jar had peaked;
  - `edit_step`: when a bake step started or finished, or its notes;
  - `edit_bake_result`: how a bake turned out, as its result form does;
  - `edit_jar`: what a jar's Edit page changes (name, flour, state, feeds a
    day, intervals, control, lid colour, notes);
  - `edit_recipe`: a recipe, as its Edit page does, saved as a new version
    with every earlier version kept.
- Each correction is one line in the panel, from and to ("Changed feed 85
  (Old Rye): flour type bread flour → whole rye"), with an Undo that puts
  every field back. A recipe edit is not undone: the old version is still
  there.
- A feed or a jar note an assistant corrected keeps how it was first
  written (weighed, typed) and says **edited by assistant** on the timeline.

Still nothing can be deleted or archived from a chat.

## [1.19.0] - 2026-12-12

The charts show what really happened, and a late feed no longer brings the
next fixed-time feed three hours later.

### Changed

- **A fixed-time feed too soon after a late one is skipped.** Fed at 16:20
  after a couple of days unfed, a jar fixed at 19:30 is no longer asked for
  another feed at 19:30 the same evening: a slot less than half a cycle after
  a real feed (12 hours for a jar fed once a day, 6 for twice) is passed
  over, and no alert is raised for it. The time stays fixed, so the next feed
  is 19:30 tomorrow. The jar's page says "19:30 skipped: fed at 16:20". A
  feed you moved yourself is never skipped.

### Fixed

- **"The day" on a bake's page draws the day as it went.** Finished steps
  sit where they really happened, a step under way runs up to now, and only
  steps not yet begun are at their planned times. A step that took no time
  (a skipped bulk rise) is a thin mark, not a block the length of its plan.
  Before, every step was drawn at its planned time, so a proof could appear
  before the mix.
- **A jar's rise is solid only up to now.** The part still to come is a
  forecast and is drawn dashed, as the note under the chart says.
- **Labels stay clear of the now line.** The hour hidden under the time
  flag is left out instead of showing a cut-off "15:0"; a feed's ratio moves
  off the now line and the planned-feed rings; the jars' names are drawn over
  the line.
- **The jar page fits the window.** A hidden "Edit this jar" caption made
  every jar page about 107 px wider than the screen, and the home shelf
  could scroll to show nothing at some laptop widths. On a phone the Enlarge
  button stays beside a chart's title.

## [1.18.2] - 2026-12-12

The assistant panel looks like the rest of the app and takes less room.

### Fixed

- **The box you type in uses the app's own font and size.** It was left to
  the browser's default for a text box; it now gets the same rule as every
  other field. It starts one line high and grows as you type.
- **One header row.** "General · model (server)" stays on one line and is
  cut short with "…" when the drawer is narrow (the whole line shows on
  hover). Close is now a × beside New conversation.
- **Less padding** around the drawer, and the panel's sizes are the
  stylesheet's own: no sizes of its own any more.

## [1.18.1] - 2026-12-12

The counter node gets its tag reader back by itself.

### Fixed

- **A tag reader that locks up comes back without unplugging.** Counter
  node firmware 0.6.1 starts the reader's link over each time it retries,
  and if the reader answered earlier and then stopped, the node restarts
  itself once, about half a minute after it stopped. Not during an update or
  a sticker write. If the reader still does not answer after that, the page
  still says to unplug the node.
- **An update keeps the reader's build.** A C6 counter node with the I2C
  PN532 board is now sent the I2C build (`esp32c6_i2c`), never the UART one,
  which cannot see that reader. Nothing is offered until the node has said
  which reader it has.

## [1.18.0] - 2026-12-11

Chat with an assistant inside Zakvaska, with your own key.

### Added

- **The assistant panel.** Settings → AI assistant → **Use in Zakvaska**:
  pick Anthropic, OpenAI, Google Gemini or an OpenAI-compatible server
  (OpenRouter, or Ollama and LM Studio on this computer), paste your key,
  pick a model and switch it on. **Check it** sends one tiny request to
  show the key and model work. An **Ask** button then opens a drawer on the
  home page and on a bake's page, counter mode included, with one
  conversation for each bake and one general one.
- **Undo for what it wrote.** Each thing the panel's assistant writes shows
  as one line ("Logged a feed for Old Rye at 19:32"). A feed, a note on a
  jar, or a bake step it started, finished, noted on or answered the peak
  for can be taken back with **Undo** while nothing has been done on top of
  it. Everything it writes is marked "by assistant", as before.
- **Clear errors**: a refused key, too many requests, an account out of
  credit, an unknown model or address, or no network, each said plainly in
  the panel.
- **Nudges** (off until switched on): a few minutes before a feed or a bake
  step is due, the assistant is asked for one short line (what to do now,
  when to be back). It goes under the alert on your phone and into the
  panel. If the model is slow or fails, or the day's limit (20 by default)
  is reached, the alert goes out exactly as before.
- This month's requests and tokens on the settings card, and what they come
  to at the provider's list prices, so far and by the month's end.

### Privacy

- Off until you switch it on. While it is on, what you type in the panel and
  what the notebook's tools answer for it go to the provider you picked, and
  nothing else. The key stays on this computer: the page only ever shows its
  last four characters, it is never logged, and it is never put in a backup
  export.

## [1.17.0] - 2026-12-10

Claude, or any AI assistant that speaks MCP, can read the notebook and log
for you.

### Added

- **An AI assistant endpoint.** Zakvaska answers the Model Context Protocol
  at `/mcp`. An assistant can see what is due, read jars, recipes and bakes,
  work out a bake's timing, plan a bake, log a feeding, start and finish a
  bake's steps, answer whether a levain peaked, replan, add notes, and snooze
  or dismiss alerts. It cannot delete or archive anything. It answers this
  computer only, never a paired phone. A notebook that answers the whole
  network (`ZAKVASKA_HOST=0.0.0.0`, Docker) wants an access token from it.
- **"By assistant".** A feeding, note or bake step an assistant wrote is
  marked that way on the jar's timeline and the bake sheet.
- **A bake coach.** The `bake_coach` prompt starts a chat about the bake in
  hand, knowing what is wrong for a rye.
- **Settings → AI assistant.** One page to connect one: an "Add to Claude"
  button for Claude Desktop (a desktop extension, `zakvaska.mcpb`, also
  attached to each release); the command or setting to copy for Claude Code,
  Gemini CLI, Codex (CLI, IDE and the ChatGPT desktop app), Windsurf (now
  Devin Desktop), Zed, LM Studio, Cursor and VS Code, each with a link to
  that app's own instructions; and whether an assistant has connected. Bring
  the AI plan you already use. ChatGPT, Gemini and Claude on the web need a
  public `https` address and are planned for later.

### Changed

- The server now carries the official MCP SDK and what it brings
  (cryptography among them); `THIRD-PARTY-NOTICES.md` lists them.

## [1.16.1] - 2026-12-10

A jar's edit page no longer puts the jar back on the app's feeding rhythm.

### Fixed

- **Saving a jar's edit page kept its feeds a day.** The "Feeds a day"
  choice never showed the jar's own setting, so saving the page for any
  other reason (its name, lid or notes) put the jar back on the app's
  2 a day, and its feeds into the night. "Split from" had the same fault
  and forgot which jar a jar came from. Both now show what is stored.

## [1.16.0] - 2026-12-08

The feeding station waits for the scale and asks before it decides, and the
feed schedule's arches no longer pile up.

### Added

- **This jar or a clean one?** A jar's tag read with starter in the jar no
  longer goes straight into feeding it where it is. The station asks, and
  says it aloud: feed in this jar, or into a clean jar. For a clean jar it
  waits for the old one to come off before the new one is weighed. An empty
  jar is still fed as a clean jar straight away.
- **Back to the starter.** Until any water has gone in, the water step has
  a button to weigh the starter again.
- **A reader that has locked up says so.** When the counter node's tag
  reader stops answering, the pages that ask for a tag say to unplug the
  node for five seconds, which is the only thing that resets it.

### Fixed

- **Flour counted from a lifted jar.** A jar lifted off the scale to be
  stirred set the flour's starting point to nothing, so the whole jar was
  saved as flour and the step ended before any went in. The flour is now
  measured only from the jar at rest on the scale.
- **Steps that moved on under a hand.** A weighing step now moves on only
  once the weight has held steady for two seconds, and a weight far over its
  target waits for "Carry on with ..." instead of being taken.
- **Overlapping arches on the feed schedule.** A jar fed late had its rise
  drawn on past the next planned feed, over that feed's own rise. It now
  stops there, and a feed from before the window draws only its curve.

## [1.15.0] - 2026-12-07

The proofing box's node goes on Wi-Fi and takes its updates there.

### Added

- **The box node on Wi-Fi.** Plug it into this computer on its own and
  press Connect under Settings → Connections, as for the counter node: it
  is given your network and paired, then sends its readings and photographs
  to Zakvaska over Wi-Fi with no cable and no bridge. The card shows it on a
  line of its own.
- **Box node updates.** This release carries box node firmware 0.3.1, and
  "Update the box node" sends it over Wi-Fi (or over USB when it is plugged
  in). An update that does not work goes back to the firmware it had.

### Changed

- **Box node firmware 0.3.1** (flash it once over USB from
  `firmware/box-node/`; every update after that comes from here). It has the
  counter node's Wi-Fi, pairing and update code, and the camera is the
  Grove Vision AI V2's. The air sensor is not looked for until it is wired
  to the XIAO's own pins.

## [1.14.3] - 2026-12-07

Updates are in Settings.

### Changed

- **"Check for a newer version" moved from About to Settings**, at the foot
  of the General tab, where the other things you do to the app are. About
  keeps the version and a link there, and the desktop app's "Check for
  updates" menu opens Settings. It is still the browser asking GitHub, and
  only on a press.

## [1.14.2] - 2026-12-07

A jar's tag can be given from the jar's own Edit page.

### Added

- **Tag, on Edit jar.** Under the jar's form there is the same card the
  feeding station's settings have: hold a tag to the reader and press "Give
  this tag to …", or "Remove the tag". It was only on "Feed on the scale",
  which is not where anyone looks for it. That page still has it.

## [1.14.1] - 2026-12-06

Photos from the Mac's Photos app upload again.

### Fixed

- **"MPO is not supported."** Many phone photos are a JPEG with a second
  picture tucked in after the first (a depth map, a brightness map), and
  the Mac's Photos app hands them over that way under a `.jpg` name. The
  upload refused them. They are taken as the JPEG they are now: the first
  picture is what is shown, and the original is kept whole.

## [1.14.0] - 2026-12-06

A jar put on the scale starts its own feed.

### Added

- **Put the jar on the scale, and its feed starts.** When the reader reads
  a jar's tag and that jar settles on the scale, the feed begins by itself,
  with no picking. The scale decides the way: a jar with starter in it is
  fed in that jar, from the discard; a jar that weighs what it weighs empty
  is fed as a clean jar, with the starter spooned in. The first card says
  which, out loud and on screen ("Old Rye, with 180 g of starter in it.
  Feeding it in this jar."), and stays long enough to be heard. Cancel is
  still there if it chose wrong. A jar that was never weighed empty, or
  reads lighter than it does empty, starts nothing. Any open page goes to
  the feed.

## [1.13.0] - 2026-12-06

The counter node grows three things for the weigh station: a tag a phone can
tap, an LED stick that shows the pour, and stickers for loaves given away.
Counter node firmware 0.6.0.

### Added

- **A second counter node board.** The firmware also builds for a Seeed
  XIAO ESP32-C6 on a Grove Base, with its own 4 MB partition table. On it the
  Grove NFC reader works in its factory UART mode, no soldering; the S3
  node keeps its reader on I2C exactly as before. At start-up the node says
  plainly whether the reader and the tap tag answered.
- **The phone tap tag.** A Grove NFC Tag (ST25DV64) on the node holds one
  link, which the node writes itself and keeps up to date when the
  notebook's address changes. Holding a paired phone to it opens what the
  counter is busy with: the product whose fob was just read, with the
  barcode scanner ready; the jar on the scale; a loaf just baked that has
  no photo yet; or the jar due next. A phone that is not paired can ask to be,
  and you allow it in Settings → Devices.
- **The LED stick.** During a guided feed, ten lights fill as you pour: the
  first five up to 10 g short of the target, the last five 2 g each. Green
  on target, red over. Between feeds they breathe slowly while a jar is
  due, in that jar's lid colour (amber for a jar with none), taking turns
  when more than one is due. It can be switched off in Settings, next to
  the station's card time.
- **Gift loaf stickers.** On a finished bake, "Write gift sticker": hold a
  blank NTAG215 to the reader and it gets a link to a small page about the
  loaf (its name, the day it was baked, its flours). Everything the page
  shows is in the link itself; nothing is sent anywhere or kept. Jar and
  supply tags, and fobs, are never written to.
- **The loaf's photo on its gift page**, if you want it (Settings → Gift
  stickers, off to begin with). Writing a sticker then publishes the bake's
  newest photo beside the loaf's page, made smaller and without its camera
  details, under a name nobody can guess. If it cannot be published, the
  sticker is written without it and the page says why.

## [1.12.5] - 2026-12-04

Phone notifications reach the phone again from the desktop app.

### Fixed

- **Phone notifications never arrived from the desktop app.** Every one
  failed with "certificate verify failed": the server inside the desktop
  app looked for the list of trusted certificate authorities in a folder
  that exists only on the machine that built it, so it could not check
  ntfy's certificate and sent nothing. It now reads the list your system
  keeps (and keeps up to date) when its own is missing. Barcode lookups
  went the same way and are fixed with it. A desktop build that cannot
  check a certificate is now refused before it is published.

## [1.12.4] - 2026-12-04

The window no longer goes white when you answer an alert.

### Fixed

- **Dismissing or snoozing an alert could leave the window white.** An
  alert that fired while a page was already open arrived in the banner by
  itself, and that banner's Dismiss and Snooze buttons sent you back to the
  banner's own address rather than the page you were on. Once the alert
  was answered that address is empty, so the window showed a blank page
  while the notebook behind it was fine. It happened only to alerts that
  came in while you were looking, which is why reloading never showed it.
  The buttons now come back to the page they were pressed on, and a banner
  already on screen from before the update finds its way back too.

## [1.12.3] - 2026-12-03

The feeding station after a real feed: no screen to tap through, a kinder
voice, a scale that is pressed twice and heard, and a way back from taking
too much starter out.

### Changed

- **The station no longer opens on a "Tap to start" screen.** Browsers hold
  sound and speech back until the page is touched, and the station asked
  for that touch every time, which meant walking back to the computer. It
  now tries first, and only where the browser really holds something back
  does a bar along the foot of the page ask for one tap; the feed goes on
  meanwhile, without that sound.
- **The voice is softer.** It picks the kindest voice the browser has in
  the page's language (a downloaded premium or enhanced one, else one of the
  natural everyday voices, never a novelty or compact one), speaks a little
  slower and quieter, and says a step as one sentence: "Next, water: 50
  grams" rather than "Water. 50 grams."
- **Pressing the scale twice is heard more often.** A quick tap at five
  readings a second often leaves one reading, well under what a firm tap
  peaks at, so the bar is lower (25 g); a tap may last two seconds; and the
  swing under the resting weight as a hand comes off, which a load cell
  makes, is no longer read as the jar being lifted. Every press, taken or
  not, is now written on the feeding (`scale_log["presses"]`), so the next
  adjustment can be made against what the real scale showed.
- **Too much starter taken out has a way back.** The note says so: scrape
  some back off the spatula, or carry on with what is there; and the scale
  pressed twice carries on, so a hand holding a spatula need not reach for
  the screen. The same press keeps a spoonful too many in a clean jar.
- **A feed reminder's "Fed it" goes to the scale when the scale is up.**
  With the counter node reporting, the link opens the station with that
  jar first and marked "due a feed", still only offered; with nothing on
  the counter it opens the typed form as before. The jar page's own
  "Fed it" is always the typed form, since the scale has its own button
  beside it, and the picker links back to the form.

## [1.12.2] - 2026-12-03

The tag reader reads passive tags again.

### Fixed

- **The counter node's reader missed stickers and fobs** (firmware 0.5.3).
  Only a self-powered emulator, a Flipper or a phone, registered, and a new
  PN532 module made no difference. Since ingredient tags (1.8.0) each poll
  asked the chip for two tags at once, and asked that way it never found a
  real MIFARE Classic fob. A poll now asks for one; a second tag on the
  reader is found by halting the first and polling again. Every round also
  switches the RF field off and on, since the chip turns it off whenever a
  poll finds nothing and a passive tag has to sit in the field before it
  can answer. Checked on the real reader: the jar fob alone, and the fob
  with a second tag beside it.

## [1.12.1] - 2026-12-02

A jar's feeds stay on their usual times.

### Fixed

- **A feed logged twice no longer pushes the schedule out.** A second feed
  straight after the first was taken for the next feed come a day early,
  and every feed after it pushed the plan another day on, until the jar
  dropped off "The next while" and stopped being reminded. A feed nearer
  the last slot than the next one is now an extra feed and leaves the
  times alone.

### Changed

- **Phone notifications are on Settings → Devices**, with the phones,
  instead of Connections.
- **The scale line is gone from the home page.** The weight is on the
  feeding station.

## [1.12.0] - 2026-12-02

The feeding station, read from across the counter.

### New

- **"Up next" before every step.** Each step of a feed opens on a card that
  fills the screen: the ingredient's name as the biggest thing on it, the
  amount under it, its drawing, and "step 4 of 8". It stays at least three
  seconds (2 to 8 on Settings → Feeding station), then until the scale is
  still, so it never moves on while the jar is in your hand. Tap it to go
  on at once.
- **Every ingredient has its colour.** Water is blue, white and bread flours
  gold, whole wheat a darker brown-gold, rye the brown of a Borodinsky
  crust, the starter plum. Give a product its own colour on its Supplies
  page. The card, the band over the step, and the ring all wear it, so you
  know what to reach for before you can read the name.
- **The step keeps its name big.** While you pour, a band across the top
  holds the ingredient's name (never smaller than a third of the gram
  readout), the ring fills in its colour, and what is left is written large:
  "+23 g to go".
- **A tick when it is right.** On target and still for a second: a held
  tone, a green tick for about a second, then the next card. Over, and the
  tick is orange and says by how much.
- **A voice.** A new Voice button says each card out loud: "Whole rye. 40
  grams." It is on whenever the tone is, until you switch it yourself.
- **Sounds that say what happened.** A new card rises in two notes; the
  weight beeps as it goes in and ticks faster over the last tenth; a held
  tone on target; a low buzz past it. Switching the tone on plays it at
  once, so you know it works before you start.

### Fixed

- **The tone was silent** in the desktop app and on an iPhone. Their
  browser engine only lets a page make a sound once that page itself has
  been tapped, and a feed run from the scale never touches the screen. A
  feed with any sound on now starts with one "Tap to start", which turns
  on the sound and the voice. On an iPhone it plays past the ringer switch
  where iOS allows (17 and later); on older ones it says once that a phone
  on silent mutes it.
- Flour poured straight after pressing Done on the mix, while its card was
  still up, was not counted. It now starts from the jar's weight at rest.

### Notes

- Upgrading adds one column (a product's colour) in place; nothing is
  rebuilt.

## [1.11.0] - 2026-12-01

The cupboard keeps count of itself, and a phone can be let in.

### New

- **Supplies.** The ingredient list has moved to Settings → Supplies and
  each entry is now a product: its long name and brand beside the short
  name the scale shows, its barcode, the size of a package, and what is
  worth knowing about it (protein and grind for a flour; source, TDS and pH
  for a water).
- **It counts down by itself.** Log what you buy, or count what is left,
  and Zakvaska takes off what your feeds and bakes use. Nothing extra to
  log: a feed's flour comes off the jar's usual flours, its water off the
  water you picked, and a new bake asks once, "What did you use?", with the
  lines it recognises already filled in.
- **Running low.** A product with about a week left (or under a weight you
  set) raises one alert, on the banner and on your phone if notifications
  are on. It clears when you log a purchase or a count.
- **Scan to restock.** Type or scan a barcode on the Supplies page. One
  Zakvaska knows opens "Log purchase" for that product. A new one opens
  "New supply" filled in from Open Food Facts (or UPCitemdb) for you to
  check before anything is saved. A USB barcode scanner works as it is.
- **The tag stays with the product.** A fob can be given a label ("red
  fob") and shows as a coloured chip. Buying a new bag never touches it;
  moving a fob that already belongs to a jar or another product asks first.
- **You can see the reader working.** Hold a fob to the counter's reader and
  its row on the Supplies list lights up. A product's page draws the reader
  waiting, or reading, and says whose tag it has found.
- **Use it from your phone, paired.** Settings → Devices can let phones in
  over Wi-Fi. It is off until you switch it on, and a phone gets in only
  after scanning a pairing code shown at the notebook (good once, for five
  minutes). A paired phone gets the notebook but not Settings, backups or
  the nodes, and can be revoked from the list. The notebook is given the
  name `zakvaska.local` while this is on.
- **The phone is the barcode scanner.** On a paired phone the header leads
  to Supplies, and the first thing there is "Scan a barcode": it opens the
  camera, and the picture is read as soon as it is taken.
- More than one water can be kept ("Spring water", "Tap, filtered"); the
  feed form and the feeding station record which one went in.

### Notes

- Looking up a barcode is the one new thing that goes out to the internet:
  only for a barcode Zakvaska has not seen, only that number, and it can be
  switched off on the Supplies page. Offline, you get a blank form.
- On a phone, scan by taking a photo of the barcode: the Supplies page
  reads it. On a Raspberry Pi this needs 64-bit Pi OS; on 32-bit the photo
  button is not shown, and typing the digits or a USB scanner still work.
- In Docker, or with `ZAKVASKA_HOST=0.0.0.0`, nothing changes: the notebook
  is as open on your network as it was, and pairing is not used.
- Upgrading adds tables and columns in place; nothing is rebuilt.

## [1.10.0] - 2026-12-01

The counter node gets onto Wi-Fi by itself, and Zakvaska looks after its
firmware.

### New

- **Connect the counter node from Settings.** Plug it in by USB and press
  Connect. Zakvaska asks the board which networks it can see, picks the one
  this computer already knows, and gives the board the password (your
  computer may ask you to allow that once). After that the node needs only
  power: it sends its readings over Wi-Fi and no bridge has to run.
- **Paired, not open.** Each node gets its own key when it is connected and
  only a node with a key is answered. To let the node reach it, Zakvaska
  opens one small door on your home network, with your say-so, that serves
  paired nodes and nothing else: the notebook's pages stay on this computer.
- **It finds its way back.** The node looks Zakvaska up by name on the
  network each time, so a router handing out a new address changes nothing.
  It remembers up to three networks. Holding its BOOT button for five
  seconds makes it forget them.
- **Firmware comes with the app.** A new board is given its firmware the
  first time it is plugged in; an older one is offered "Update firmware",
  over USB or over Wi-Fi. A new version must prove it can still reach
  Zakvaska or the node goes back to the one before. Updates wait while a
  feed is in progress, and nothing is downloaded from the internet.
- In a browser that can talk to USB (Chrome, Edge), the node can be
  connected from the page itself, for when Zakvaska runs in Docker.
- **The feeding station can be followed by ear.** Switch on Tone and a
  pour beeps like a parking sensor: higher and closer together as the weight
  nears its target, three bells on it, a low slow beep past it. It goes
  quiet when the weight stops moving.
- **The flour gets stirred in.** A last step, Stir, comes after the flour
  and before the summary. Both mixes call you with three notes when they
  come up, and call again every twenty seconds while the jar just sits
  there.
- **Hands full of flour? Tap the scale twice.** At the two mixes and at
  the summary, two quick taps on the scale are the button on the card:
  Done, or Save. Two ticks say it was taken. Let the scale sit still for a
  moment first.
- **Save is the end of a feed.** Saving goes straight to the jar's page.
- **The wrong jar stops the feed.** Another jar's tag tapped during a feed,
  or in the minute before you picked a different jar, turns the whole
  screen red, sounds an alarm and holds everything until the right jar is
  tapped, or you say it is the right one after all.
- **Settings has a Connections tab.** Phone notifications, the nodes on
  your network and the counter node live there; General keeps the rest, in
  even rows.
- **A jar's tag opens its page.** Tap a jar on the reader when nothing is
  being fed and the page on screen goes to that jar.

### Notes

- **The counter node needs one full flash to move to this firmware** (0.5.0),
  because its storage is laid out anew to hold two versions side by side.
  Connect does it. Treat anything the old firmware had stored as lost; it
  stored nothing that matters.
- The password for your Wi-Fi is handed from your computer's keychain to
  the board and is never kept or written down by Zakvaska.
- Zakvaska now carries esptool (GPL-2.0-or-later) to put firmware on a
  board. It is a separate program beside Zakvaska, not part of it, and
  comes with its licence and its source; About has the details.
- A bridge (the program that carries a node's readings over a USB cable)
  now has to be paired too, under Settings, once any node is.
- When your Mac asks for its password during Connect, the box says
  "security", not Zakvaska: that is macOS's own wording for reading a saved
  Wi-Fi password. The card now says so before the box appears.

## [1.9.0] - 2026-12-01

The proofing box: a camera that watches the jars rise, thermometers in
them, and a heater that can be left to hold the temperature. Built ahead of
the hardware; `docs/box-bring-up.md` is the order to put it together in.

### New

- **The box's page** (`/box`). The newest photograph of the jars, what each
  thermometer reads, and the heater. Drag a box round the inside of each jar
  on the picture, once, and from then on every photograph is read: where the
  starter's top is, as a share of the jar.
- **A rise curve the camera drew.** Each jar's page shows how far it has
  risen since its last feed, read every five minutes, with the jar's own
  temperature and the air's alongside and a mark at each feed. The reader
  works on jars lit from behind and is not fooled by smeared walls,
  condensation, bubbles or the black feeding band.
- **Thermometers that name themselves.** A probe appears the first time it
  reports; give it a name and say which jar it stands in.
- **Ice-bath calibration** (`/box/calibrate`). Probes in a glass of ice and
  water; the page watches them settle and offers each its correction, and
  only once it is steady at freezing.
- **A heater that holds the box at temperature**, through a Shelly smart
  plug on the home network. Off unless switched on. It follows the
  temperature the jars' feeds assume, or a figure you give it, within a
  degree Fahrenheit either way and never switching more often than every
  three minutes. The plug is told to turn itself off again each time it is
  turned on, so a computer that stops leaves a heater that is off.
- **The box node's firmware** (`firmware/box-node/`, a XIAO ESP32-S3 Sense:
  camera, air sensor, five probes). Builds; has not yet run on a board.
- The counter bridge carries the box node too (`--node box-node`), and with
  two boards plugged in asks each which it is rather than guessing.

### Notes

- Level reading uses Pillow, which Zakvaska already had, not OpenCV: no new
  dependency.
- The box's photographs are kept in full for three days and one an hour for
  thirty; the readings taken from them are kept for good. Photographs are
  not part of a backup export.

## [1.8.1] - 2026-12-01

### Fixed

- **The ingredient list did not reach the scale.** Sending the scale its
  food menu means lines of a thousand characters to the counter node, which
  overran the node's USB buffer; nothing arrived whole, nothing was sent on,
  and the list was wrongly noted as sent. The node's buffer is larger now
  (firmware 0.4.1), every line carries a checksum so a damaged one is
  refused instead of being passed to the scale, and the menu is only noted
  as sent once the scale has answered every page. A menu that gets no
  answer is tried again a minute later.

### Changed

- The check on which commands the counter node will pass to the scale is
  its own small piece of code with its own tests (firmware 0.4.2), so it is
  proven without ever trying a harmful command on the real thing.

## [1.8.0] - 2026-12-01

Ingredients get tags too, and the feeding station checks what goes in.

### New

- **Ingredient tags.** A tag on the flour bin, the water bottle or the salt
  says what is in it. Hold a new tag to the reader and choose whether it is
  a jar's or an ingredient's; for an ingredient, pick which. A tag marks one
  thing, and it marks the contents, so it works on any container.
- **The feeding station checks the ingredient.** At the water and flour
  steps it says which tag to tap. The right one is confirmed and its name
  goes on the scale's screen. The wrong one, bread flour into a rye jar,
  stops the step with a red warning until the right tag is tapped or you
  press "Use it anyway", which is written down. With no tap the step still
  works and the feed is marked unverified on the jar's page.
- **A jar says which flour it is fed**, on its "at the feeding station"
  page, so the check has something to check against. Water is water.
- **An ingredient list** (`/ingredients`): rename, reorder, add, put away,
  and give or remove tags. It starts with thirty-one baking ingredients.
  The list is also the scale's own food menu, in the same order, and is
  sent to the scale whenever it changes.
- **Choosing the food on the scale itself**, with its arrow keys and SET,
  counts as the check as well, for when a container has no tag.
- **What each thing was** is kept with a feed weighed at the station: the
  ingredient, and whether it was checked by tag, chosen on the scale, used
  anyway, or not checked.

### Changed

- The scale is sent zeros for nutrition by default, so its table of
  calories and fat stays still beside a jar of starter. A switch on the
  ingredients page sends the real figures.
- The reader can hold two tags at once: a jar sitting on it while an
  ingredient is tapped. The counter node's firmware is 0.4.0.

## [1.7.0] - 2026-12-01

A jar can say which jar it is.

### New

- **Jar tags.** With an NFC reader on the counter node, a jar that has a
  tag stuck to it is recognised when it goes on the counter: the feeding
  station puts that jar first, marks it "On the reader", and you choose
  how to feed it. Nothing starts by itself.
- **Giving a jar its tag** is on the jar's "at the feeding station" page:
  hold the tag to the reader and press the button. A tag marks one jar, so
  giving it to another moves it. A tag nobody owns yet is pointed out on
  the station's first screen.
- **A jar already on the scale need not come off.** When the station
  starts with something on the scale, "The scale was at zero: carry on"
  skips the clearing step, which is what you want when the jar went on to
  be read.

### Changed

- The counter node's firmware (0.3.0) reads a PN532 on I2C, and the bridge
  passes tags along. A node with no reader says so once and carries on with
  the scale alone. Neither is part of the installers.

## [1.6.0] - 2026-11-30

The feeding station can move a starter into a clean jar.

### New

- **Two ways to feed at the station.** *Same jar* is the feed as it was:
  take starter out until what you keep is left. *Clean jar* is the other
  habit: put a clean, empty jar on the scale and spoon what you keep into
  it from the old one, then water, mix and flour as before. Each jar on the
  station's first screen now has a button for each.
- **A clean jar is weighed as it goes on**, so that way needs no weighing
  beforehand, and the jar's empty weight is updated to the new jar when the
  feed is saved. If what goes on is much heavier than the jar is known to
  weigh empty (the old, full jar, put on by habit) it asks before taking
  it.
- **The jar's page says how a feed was done:** "weighed" for a feed from
  the station, and "into a clean jar" when it moved.

## [1.5.0] - 2026-11-30

A feeding station: feed a jar on the kitchen scale, one step at a time,
without typing a number.

### New

- **Feeding station.** Pick the jar, put it on the scale, and the screen
  walks the feed through: take starter out until what you keep is left,
  pour the water, mix, sift in the flour. Each step shows the weight in
  numerals you can read from across the counter, with a ring that fills
  toward the target and turns green on it and red past it, and moves on by
  itself once the weight is right and still. What is saved is what was
  weighed. It needs the counter node and its bridge; "Feed on the scale" is
  on each jar's page.
- **It copes with a real counter.** Lift the jar mid-step and it waits for
  the jar to come back. Let the scale fall asleep and it says so, and picks
  up where it was when you tap it awake. Pour too much water and it offers
  to scale the flour to match. Cancel at any point and nothing is saved.
- **Jars have an empty weight**, by kind of jar or jar by jar, weighed on
  the scale from the jar's new "at the feeding station" page. That page
  also holds the jar's usual feed: starter kept, water, and one or more
  flours, weighed one after another.
- **A soft chime** when a target is hit, which the Chime button switches
  off.
- **Possible duplicate feedings** can be reviewed and merged, from a link
  on the jar's page that appears only when there are some.

### Fixed

- **A feeding could be saved twice** by a second tap while the first was
  still being sent. A form already on its way is no longer sent again, and
  the server now recognises the same submission arriving twice. Feedings
  already doubled are left as they are: see the review page above.

### Changed

- The counter node's firmware (0.2.0) and its bridge also send the weight
  as it moves, about five times a second. Neither is part of the
  installers.

## [1.4.0] - 2026-11-30

Zakvaska can take readings from a kitchen scale.

### New

- **A place for the scale to report.** A small counter node that reads a
  Bluetooth kitchen scale can post each settled weight and each tare to
  `POST /api/sensors/scale`, and `GET /api/sensors/scale/latest` answers
  the newest one. Nothing in the notebook acts on a reading yet: it is
  written down.
- **The scale's last reading on the home page**, on one quiet line at the
  bottom, in the weight unit you have chosen. It appears once the scale
  has sent anything and is absent until then.

The node's firmware, the bridge that carries its readings here, and the
write-up of the scale's Bluetooth protocol are in the repository under
`firmware/counter-node/`, `tools/counter-bridge/` and
`docs/cosori-protocol.md`. They are not part of the installers.

## [1.3.0] - 2026-11-30

Rye and the bread maker get tips of their own, and a rye is no longer
told to fold.

### New

- **Tips for rye.** A rye's own steps now have something said about them:
  the sponge, the scald, the scald-sponge, the final dough, bulk, shaping,
  the proof, the bake and the day of rest. They leave times and
  temperatures to the recipe.
- **Tips for the bread maker**, from the West Bend manual: seating the
  blades, the order things go in, checking the dough during the knead,
  keeping the lid shut, pulling the blades, and taking the pan out at the
  beep.
- **Three new drawings:** making a scald, a rye proof read from its top,
  and the dough a few minutes into the machine's knead.

### Changed

- **A rye bake gets rye advice.** A recipe with half its flour or more in
  rye no longer shows the folding, shaping, banneton and poke-test tips,
  which are for wheat, and a rye bulk started from now on has no fold
  reminders.

## [1.2.0] - 2026-11-29

Counter mode now teaches: the step in hand brings its tips and drawings
with it.

### New

- **Tips and drawings in counter mode.** With the phone propped up and a
  step on the screen, the tips for that step are under the Done button,
  and their drawings (one set of folds, bulk done against over, the poke
  test and the rest) are shown outright, with nothing to tap open. "Got
  it" puts a tip away for good, as it does on the bake's page.

### Fixed

- **Counter mode keeps your place.** The screen refreshes itself every 30
  seconds; it now stays where you had scrolled to, and anything you had
  opened stays open.
- **A long counter screen starts at the top.** When there was more than
  fitted, the step's name could be cut off above the screen.

## [1.1.0] - 2026-11-29

Alerts reach your phone, a recipe's own steps are what gets planned, and
the desktop window can no longer be left blank.

### New

- **Phone notifications** through [ntfy](https://ntfy.sh). Settings has a
  "Phone notifications" section: pick a topic (a long random one is
  offered), scan the QR code with the ntfy app, press "Send test". Every
  feeding and bake alert is then sent to the phone once, and again when a
  snooze runs out. Off until you switch it on. The access token, if you use
  one, is never shown, logged or put in an export.
- **"My levain is already built"** on the bake planner, with the time you
  built it. The plan starts from then, with no wait and no build step, and
  the bake is written down with the levain already rising.
- **Reload** in the desktop app: View, Reload (Cmd+R) on macOS, and "Reload
  the window" in the tray menu on every system.

### Fixed

- **The planner plans the recipe you chose.** A recipe with stages of its
  own was laid out as a generic pan loaf (machine mix, a greased tin, one
  20-minute bake), and "Start this bake" wrote that down. A recipe's stages
  are now the plan, in order, with their names, times, temperatures and
  notes. Lid on and lid off stay two steps, the preheat reminder lands on
  the first of them, and the folds on the bulk ferment. The generic plan is
  only for a recipe with no stages.
- **The levain is timed from what you enter.** Its rise comes from the
  ratio and temperature on the planner, not a fixed figure in the recipe,
  and the step says which was used.
- The planner no longer fills in a bake time or assumes kneading or a pan
  from fields left blank; covered and uncovered bake stages mean a pot.
- **The desktop window going white.** The window could lose its page, on
  opening or straight after a button was pressed, and stay blank while the
  notebook behind it was fine; closing and reopening brought back the same
  blank window. The app now checks the window reached the notebook, notices
  a page that never arrived and puts it back within about ten seconds, and
  reopening the window repairs it too.

### Upgrading

The notebook is brought forward by itself on first start, and a copy of it
as it stood is kept beside it first.

## [1.0.0] - 2026-11-27

The first public release. zakvaska is a lab notebook for sourdough starters
and the bread that comes of them: it runs on your own computer or a
Raspberry Pi, and everything you write in it stays there.

### Two ways to install

- **Desktop app** for macOS (Apple Silicon and Intel) and Windows. It keeps
  running in the system tray when the window is closed, so feeding and bake
  alerts still arrive, as native notifications. The notebook lives in your
  own app-data folder.
- **Docker image** for amd64 and arm64 (a 64-bit Raspberry Pi), published
  to GHCR. `docker compose up -d` with no configuration; the port and time
  zone are optional settings. One script installs or updates it on a Pi.

The desktop installers are not code-signed yet. The README has the one
extra step each system asks for.

### What it does

- **Starter jars**: feedings, rise observations, state changes and
  photos, on a timeline per jar. Two jars on the same flour are drawn
  against each other, which is how to compare a homemade starter with a
  bought one.
- **Feeding alerts** on the wall clock, with snooze, and a plan that keeps
  feeds out of the hours you are asleep or away.
- **Recipes** in baker's percentages, versioned: an edit writes a new
  version and old bakes keep meaning what they meant. A library of 33
  reference recipes, rye and wheat, can be added with one button.
- **Bakes**: plan one against the clock, follow it step by step with
  alerts for each step, the preheat, the folds and the lid, then record how
  it turned out and set two loaves side by side.
- **A West Bend bread maker's programs**, cycle by cycle, for timing a
  machine loaf.
- **Units**: grams, US cups and spoons, or ounces and pounds; Celsius or
  Fahrenheit. Stored in grams and Celsius whatever is shown.
- **Backup**: export everything as one zip (JSON, CSV and the photos) and
  restore it, with a check of the file first and a safety copy of what was
  there.

### New in this release

- A **demo notebook**, offered on an empty shelf: two rye jars with a few
  days of feedings, the recipe library and a finished loaf.
- **Check for a newer version** on the About page and in the desktop app's
  tray menu. It asks GitHub, from your browser, only when you press it.
- **Bakes are a wall of loaves**: each one a card led by its photograph,
  the newest photographed loaf hung larger, and a line that counts them up.
  A loaf not yet photographed gets the drawing of what it was.
- **Recipes are shelves to browse along**: what you have baked first, with
  your own photographs, then a shelf for each family of bread, each
  scrolling sideways. A card leads with its bread: the photo of the best
  loaf you baked from it, or the loaf drawn on a board in the shape it
  really is (a baguette is no longer a boule, and a tin loaf shows its
  crumb), with hydration, time and how often you have made it.
- **The feeding chart says where you are and what comes next**: the
  current time is flagged in red, the curve is thickest when the starter
  is at its best, each planned feed projects a dashed rise forward, and the
  hours a jar sits spent and hungry are drawn rather than left blank.
- **Compare jars on request**: "Add to comparison" on a jar's page, and a
  page that sets the jars you picked head to head on one clock.
- **A calmer header**: the three sections stand centred with the current
  one in the middle, Settings is an icon, and a jar is edited from the jar
  itself.
- A finished bake's day runs the full width under its figures, and
  "Compare with" sits under what went into the loaf.

### Known limits

- The desktop app listens on this computer only. To use the notebook from
  a phone, run it with Docker or from source.
- Phone notifications need the page open over HTTPS; a push to the phone
  is planned.
- 32-bit Raspberry Pi OS is not supported.
