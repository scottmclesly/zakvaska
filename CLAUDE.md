# zakvaska — Claude Code context

A local, single-user **baking lab notebook**: sourdough starter jars, feedings, feeding alerts,
recipes (versioned, baker's %), bakes and their results, with photos. Owner: Scott McLeslie.

## Why it exists
Scott is building toward Russian **Borodinsky** (dark rye). He runs two rye starter jars side by
side as an experiment: his own homemade whole-rye starter and a purchased Soviet rye culture as
the **control**. He bakes in a cast-iron pot in the oven and in a **West Bend bread maker**.
Comparing jars and iterating recipes is the point, so the data must be structured, not free text.

## Stack (decided — do not swap without asking)
- Python 3.12+, **FastAPI** + Uvicorn (+ `python-multipart`, which FastAPI and
  starlette both require for *any* form parsing, not only file uploads)
- **SQLite** via **SQLAlchemy 2.0** (typed ORM), **Alembic** for migrations
- Server-rendered **Jinja2** templates + **HTMX** (vendored into `static/`, no CDN, no JS build step)
- **APScheduler** (in-process) for alerts; phone push is plain `urllib` to ntfy,
  no HTTP client dependency
- **Pillow** (+ **pillow-heif**, so iPhone HEIC opens) for photo renditions and thumbnails
- **pytest** + **httpx2** TestClient (starlette 1.10 deprecated plain `httpx` here)
- **tzdata** (data only): Windows and slim containers have no zone database
- The official **MCP** Python SDK (`mcp`), for the AI assistant endpoint at
  `/mcp` (Scott, 2026-12-11). It brings httpx2, jsonschema, PyJWT and
  cryptography into the runtime; cryptography is the server's own now, not
  esptool's alone (`desktop/build_server.py`)
- Build-time only, never imported by `app/`: **PyInstaller** (freezes the server) and
  **Tauri 2** (Rust shell; its CLI comes from npm in `desktop/`). The app itself still
  has no JS build step.
- Installable **PWA** (manifest + minimal service worker) so a phone on the LAN can use it

## Conventions
- All runtime data lives in `ZAKVASKA_DATA_DIR` (default `./data/`, gitignored): `zakvaska.db`, `photos/`.
- Config via `.env` (commit `.env.example` only). Keys: `ZAKVASKA_DATA_DIR`, `ZAKVASKA_HOST`,
  `ZAKVASKA_PORT`, `ZAKVASKA_TZ` (default `America/New_York`). The old `JARLOG_*` keys are
  still read as a fallback, and a `jarlog.db` is renamed to `zakvaska.db` on first open.
- Store timestamps in **UTC**; display in `ZAKVASKA_TZ`.
- **A rhythm is on the wall clock; a duration is real time.** Planned feeds step by
  whole cycles on the local clock (`plan.cycles_on`), as recurring busy blocks do, so
  eight-and-eight stays eight-and-eight across a daylight-saving change. Rise curves,
  bake steps and the preheat lead are elapsed time and never gain or lose the hour.
  `tests/test_alert_timing.py` holds both halves to it.
- Store weights in **grams**, temperatures in **°C**. Both have a display setting, picked by
  name on `/settings` (`POST /settings/units`): temperature **default °F**, weight **default
  grams**, the others US cups/spoons and oz/lb. Volume readings use the per-ingredient
  densities in `app/services/measures.py` and are approximate by nature; never store or
  round-trip through them.
- **Liquids** have a unit of their own (`settings_store.volume_unit`: litres or
  US gallons; unset, it goes with the temperature). `measures.volume_text` /
  `parse_volume`; ratios to a litre are shown to a gallon by `per_volume`. A
  field carries its stored figure as `exact_<name>`, and one sent back as it
  was drawn keeps it (`followed.Fields`), so looking never changes a brew.
- The display unit is also the **entry** unit: every weight field goes through
  `measures.parse_quantity` (`forms.req_weight` / `opt_weight`), so a bare number is read in
  the unit on display and a written-out unit ("250 g", "1 lb 2 oz", "1 ½ cups") wins over it.
  Totals use `parse_total` / `measure_total`, which take `flour=`: a **flour** total reads in
  cups at the generic flour density, a **dough** total never does — a mixture has no density
  anyone measures. Pass `flour=True` at every flour-total site, label included, so the box and
  the words over it agree about how a bare number will be read.
- Recipes are stored as **baker's percentages** relative to total flour; grams are derived.
  A recipe may be *typed* as amounts instead: the percentages come from them and the flour
  weight they came to is kept on the version as `batch_flour_g`, which is what lets a recipe
  written in cups read back in cups. Null means it was given as percentages.
- Recipes are **versioned**: editing a recipe creates a new version; bakes point at a version.
- **A recipe's own stages are the plan.** `bakeplan.step_specs` lays a version with
  stages out as exactly those stages (`_stage_specs`); the generic chain
  (`_generic_specs`) is only for a version with none. The one figure not taken from the
  recipe is the levain rise, which always comes from the timing model and the planner's
  ratio and temperature. Never infer a pan, kneading or a bake time from a blank field.
- **Every bake under way is on the clock** (1.47.0). A bake begun with "Bake
  this" has no hours; `followalong.lay_out` gives it them once, as `replan`
  would, when it is begun, on a tapped step, and in `alerts._reconcile_stages`
  for one already going. Always from now, so it makes no moment in the past
  and no alert; never a bake that has a plan, nor one untouched for
  `STAGE_GRACE_H`. The page draws the day for any
  bake with a plan or a step really begun (`followalong.on_the_clock`).
- **Hints are data.** Every tip the app gives a baker is a `Hint` in
  `app/data/hints.py`; `app/services/hints.py` decides which step, stage or page
  it belongs to (a bake's step by `step_key`, a recipe's stage by name). Templates
  include `partials/hints.html` and never carry hint wording themselves. A hint is
  one or two lines, never blocks a step, and is dismissed for good with "Got it":
  the dismissed ids are one row in the settings table (`hints_dismissed`).
  Counter mode shows the step in hand's hints through the same partial
  (`hints_bench`): under the buttons, drawings shown outright, nothing to unfold.
  A hint can be for one way of baking (`methods`) and one kind of dough
  (`doughs`): `services/hints.dough_of` calls a recipe rye when half its flour
  or more is, and a rye bake never gets the folding, shaping and poke-test
  hints, which are wrong for it. Rye's own stages (sponge, scald, final dough)
  are placed by name only and are never step keys, so they change no plan.
  Explainer drawings are inline SVG in `templates/partials/explainers/`, coloured
  only through the stylesheet's `.ex-*` classes so they follow the theme.
- **Bake next day** (`services/retard.py`, 1.23.0) turns a bake's final proof
  into a cold retard, offered only while shaping, just shaped or in the first
  30 min of the proof. The step is rewritten, never added: passive, at fridge
  temperature, holding its end at the chosen hour (`BakeStageLog.hold_until`),
  which `followalong.replan` keeps by stretching that step. What it was is
  JSON on `retarded_from`, which "Back to tonight" puts back. The window
  (`retard.WINDOWS`, by `hints.dough_of`) warns and never refuses.
- The drawn jar moves by one value, `Life` (`services/jars.life_of`: active, hungry,
  overdue, resting), carried as `life-*` on the SVG. Motion is CSS keyframes on
  `transform`/`opacity` only, all inside `prefers-reduced-motion: no-preference`.
- **The home page's clock is always up** (`services/kitchen_clock.py`, 1.27.0).
  Hands tell the time; each activity's next action is a mark where the hour
  hand will point, next twelve hours only. A new kind of process that runs
  beside a bake is one more function in `_SOURCES` and a shape in
  `partials/kitchen_clock.html`. A press on the card goes to the bake or
  brew due next (`Clock.active`) and opens the timer form only when none is under
  way (`.clock-open`, under its links, marks and stop buttons); a mark goes to its own. Timers (`timer`, `services/timers.py`) ring as
  alerts (`AlertKind.TIMER_DUE`, `Alert.timer_id`), and
  `scheduler.wake_for_timers` brings the next tick forward so they ring on time.
- Folds and the lid are **not steps**, for the reason the preheat is not: they are
  numbers on the step they happen during (`fold_sets`/`fold_every_min` on a bulk
  ferment, `lid_off_after_min` on a pot's single bake step), copied from the settings
  when a bake is written down. `followalong.fold_moments` / `lid_off_moment` work the
  times out from when the step really began; each has its own `AlertKind`.
- **A name `base.html` sets wins over the route's** inside every page's block,
  and only there: a partial fetched by itself is right, which hides it (1.33.0's
  planners posted Start to "settings/start"). Use `with` for names in the frame.
  `tests/test_form_targets.py` checks that, and that every form, button and htmx
  call on the kvas and cheese pages reaches a route: a new page goes in it.
- Never hard-delete jars, recipes or bakes — archive them. Lab-notebook history matters.
- Every schema change ships with an Alembic migration.
- Keep it dependency-light. Ask before adding a dependency not listed above.
- Must run on macOS (now) and a Raspberry Pi (later) with no code changes.

## Run
```
./scripts/setup.sh   # create .venv, install requirements, run migrations
./scripts/run.sh     # migrate if needed, then start on ZAKVASKA_HOST:ZAKVASKA_PORT
```
The runner is `app/migrate.py`. The app calls it in its own startup, so uvicorn
started directly migrates too, and `scripts/migrate.py` (which both scripts call)
is the same thing from the command line: silent when the schema is already at
head, and it copies the notebook to `data/zakvaska.db.before-<stamp>` before it
changes anything. `--check` reports without touching anything. A database with
tables but no schema version is refused and left untouched. `ZAKVASKA_MIGRATE=0`
turns the startup run off; that is for the test suite, whose schema comes from
the models.

Restore (Settings → Backup) is two steps: `POST /backup/inspect` reads the file
right through and shows it against what is here, `POST /backup/restore` replaces.
An export from an older schema is rebuilt in a scratch database and brought
forward by the real migrations, and the notebook as it stood is exported to
`data/backups/before-restore-<stamp>.zip` first.

## Shipping (v1.0.0 onwards)
Two install paths, both built by `.github/workflows/release.yml` on a `v*.*.*` tag.
`docs/RELEASING.md` is the checklist; `docs/SIGNING.md` is what to add for signing.
- **Docker**: `Dockerfile` + `docker-compose.yml` must stay zero-config: every
  `${VAR}` in the compose file has a default. Data is the named volume
  `zakvaska-data` at `/data`. `scripts/docker-install.sh` is installer and updater.
  `requirements.txt` is runtime only; test tools live in `requirements-dev.txt`.
- **Desktop**: `desktop/` (see its README). The shell starts the frozen server with
  the same `ZAKVASKA_*` variables, so nothing under `app/` may assume how it was
  started. The one thing pages know is the `ZakvaskaDesktop` mark in the browser
  name (`is-desktop` on `<html>`), used only to hide the browser-notification offer.
  A link the window should save (an export) needs nothing special; a link that
  leaves `127.0.0.1` opens in the real browser.
- **The server never calls out**, with five exceptions: the ntfy phone push
  (`app/services/push.py`) and the proofing box's heater plug, which is on the LAN
  and never the internet (`app/services/shelly.py`), each of which the baker
  switches on; and a barcode lookup (`app/services/barcode_lookup.py`), made only
  when the baker scans a barcode the notebook has never seen, carrying only that
  number, and switched off on the Supplies page (`barcode_lookup`); and a gift
  sticker's loaf photo (`app/services/gift_photo.py`), off by default
  (`gift_photos`), sent to api.netlify.com only when the baker presses "Write
  gift sticker" on a bake with a photo, smaller and without its EXIF; and the
  assistant panel (`app/services/assistant/providers.py`), off by default
  (`assistant_enabled`), which sends what the baker asks and what the tools
  answer to the model provider the baker picked, with the baker's own key,
  only when the baker asks in the panel. The update check is the browser
  asking GitHub, on a button press. Keep it that way.
- **The heater plug** (a Shelly Plug, switched by `app/services/heater.py` from the
  scheduler tick) is off by default and must never block or break anything: plain
  `urllib` with a 3 s timeout, every failure caught and kept as `last_error`. The
  client has two RPC methods, `Switch.GetStatus` and `Switch.Set`, and gets no
  others: no reboot, reset, update or config write, and the address is validated so
  none can be typed in. The watchdog is the plug's own timer: every ON is sent with
  `toggle_after=150` and renewed each 60 s tick, so a Zakvaska that dies, hangs or
  loses the network leaves a plug that turns itself off. Tests replace
  `shelly.http_get` and run against the simulator in `tests/test_heater.py`; never
  aim one at a real plug.
- **Phone push** is off by default and must never block or break anything: one
  POST per alert with a 5 s timeout, every failure caught and written on the alert
  (`push_error`). `Alert.pushed_at` is what makes it exactly once; a snooze that has
  run out is the only thing that sends an alert again. It runs in the scheduler tick
  after reconcile has committed. The access token (`push_token`) is never logged,
  never rendered into a page and never exported (`SECRET_SETTINGS`). Tests replace
  `push.http_post`; nothing in the suite may reach the network. The QR code on the
  settings page is drawn by `app/services/qr.py`, not a library.
- **One version, three places**: `app/__init__.py`, `desktop/src-tauri/Cargo.toml`,
  and the top section of `CHANGELOG.md`, which is also the release notes.
  `tests/test_release.py` holds them together.
- Keep `alembic.ini` plain ASCII: it is read in the system's encoding, and on
  Windows and in the frozen server that is not UTF-8.
- `app/services/demo.py` fills an **empty** notebook only, through the services.

## Out of scope for v1 (planned v2 — don't build yet, but don't block them)
Sensor ingest API (`POST /api/readings` for an ESP32 temp/humidity + ToF
rise sensor). It is the one thing left on that list. The kitchen scale's
ingest below is a separate, smaller thing and **is** built.
(The Pi is served by the Docker image now, not a systemd unit.)

Three things were on it and are **done**: ntfy phone push (see "Phone push"
above), back-scheduling a bake from a target time (the planner's "ready
by"), and rise-curve charts. Plots are drawn
server-side: `app/services/charts.py` works out the coordinates and the Jinja
partials emit inline SVG. No chart library — that would mean a JS build step.

**Scale ingest** (built): an ESP32 counter node reads a BLE kitchen scale and a
bridge posts each event as JSON to `POST /api/sensors/scale`:
`{"type":"weight","g":518.0,"stable":true,"ts":123456}` or `{"type":"tare"}`,
either with an optional `"device"`. `g` is grams; `ts` is the node's
milliseconds since boot, **not** a time of day, so the time that counts is the
server's own UTC `received_at`. Anything else is a 422. Events are rows of
`scale_event` (`app/models/scale_event.py`), the checking and the queries are in
`app/services/scale.py`, the routes in `app/routes/sensors.py`.
`GET /api/sensors/scale/latest` answers the newest weight and the last tare;
the home page shows the newest weight on one quiet line, through `weigh_total`
(never cups: nobody knows what is on the scale), and only once there is one.
Nothing else reads these yet, and the endpoint has no authentication, like the
rest of the app on the LAN.
**The feeding station** (`/station`) walks a feed through on the live scale.
Three things to hold to:
- **The live weight is never stored and never polled.** The bridge posts it
  to `POST /api/sensors/scale/live`, it lives in memory in
  `app/services/scale_live.py` (the `hub`), and pages get it as server-sent
  events from `GET /station/stream`. A reading over two seconds old is not
  shown. Commands for the scale (`tare`) go back in the answer to the
  bridge's next post.
- **The page decides nothing.** `app/services/station.py` holds the one
  feed in progress and every judgement in it (tolerance, when a step is
  done, a lifted jar, a scale that slept); `static/js/station.js` draws
  `Session.view()` and sends button presses. That is what lets the whole
  flow be tested against the simulated scale in
  `tools/counter-bridge/scale_sim.py`. Its wording is in
  `app/data/station.py`, its two tips are hints (`station.mix`,
  `station.flour`), its drawings are `templates/partials/station/`, and its
  styles are `static/css/station.css`, loaded by its own pages only.
- **Software tare.** What is in a jar is the reading less
  `Jar.empty_weight_g` (the jar's own `empty_g`, else its `JarType`'s). The
  scale is zeroed only when it sits empty and off zero. The raw readings go
  on the feeding as `scale_log`, and `Feeding.source` says `scale`.
  A feed is done one of two ways (`station.SAME`, `station.CLEAN`): in the
  jar the starter is in, discarding down to what is kept, or into a clean
  jar, spooning what is kept in. A clean jar is empty when it goes on, so
  its weight is read there and becomes `Jar.empty_g` when the feed is
  saved; `Feeding.fresh_jar` reads the way back out of `scale_log`.
  Which jar is being fed is asked of `app/services/jar_ident.py`. A jar
  with a tag (`Jar.nfc_uid`) answers for itself: the node's NFC reader
  reports tags through the bridge to `POST /api/sensors/tag`, held in
  memory like the weight (`jar_ident.reader`) and never stored. A known
  jar is marked on the picker. **A jar's tag read with that jar at rest
  on the scale starts its feed** (`station.start_by_tag`, Scott,
  2026-12-06): the weight against the jar's empty weight decides the way
  (`station.judge`: within `EMPTY_BAND_G` is empty, so CLEAN; more is
  starter, so SAME; lighter than the jar starts nothing, as does a jar
  never weighed empty). The first card says which, aloud and on screen
  (`opening`), and stays `OPENING_S` so it is heard. One tap, one feed;
  never over a feed under way. Open pages go to it (`tag_starts`).
  Starter in it asks "this jar or a clean one?", answered with full hands
  (Scott, 2026-12-13): the scale pressed twice is this jar; an empty jar
  put on in its place within `CLEAN_BAND_G` of a known empty weight is the
  clean jar (`Session._ask`). The second press counts as it lands.
  **A tare is not a restart**: the scale reports every tare, the hub passes
  it on (`Hub.tared`), and a feed under way carries what the scale read the
  moment before (`Session.on_tare`), except the clear step's own.

**The feed flow is one table** (`docs/feed-flow.md`, 1.23.2): the node's
reader, the scale link, the idle app and the feed, row by row, with the exact
figures. Change the table and the code together; `tests/test_feed_flow.py`
and `test_reader_watch.h` walk its rows. Things to hold to:
- **A jar that is known is never met with silence.** `station.start_by_tag`
  either starts the feed or leaves a reason for `station.waiting()`, which
  every page shows (`/api/station/tap` `note`, `.scale-note`). A jar stays
  armed while its tag is on the reader and `TAG_START_S` after
  (`TagReader.armed`). No tag after `NO_TAG_S`: the one jar that weighs
  this (`_jar_by_weight`) starts, asked, `identified_by: weight`; never a
  guess between two.
- **The PN532 is never powered down by firmware** (0.6.3 did, and hung it).
  `pn532::ReaderWatch` sets it up again each minute with no tag and when a
  weight lands with no tag; `cures` counts the times that was needed, and
  `node_lines._log_reader` warns on it. A PN532 that stops answering on I2C
  can only be brought back by cutting its power: software cannot.
- TxControl is CIU register 0x6304. 0x6302 is TxMode.

**Ingredients and their tags.** A tag is a jar's (`Jar.nfc_uid`: which
starter) or an ingredient's (`Ingredient.nfc_uid`: what is in a container),
never both; `jar_ident.assign*` moves it. The reader can hold two at once and
`jar_ident.reader` keeps both; an ingredient's tag *arriving* is a tap, told
to the feed in progress (`Session.on_ingredient`), and so is a food confirmed
on the scale with its SET key. The session checks the tap against what the
step expects (`FlourPlan.expected`, from `JarFeedFlour.ingredient_id`, else
`Jar.flour_ingredient_id`, else an ingredient of the same name; water is the
first ingredient whose role is water). A wrong tap blocks the step until it
is put right or overridden; no tap leaves the feed `unverified`. All of it is
written into the feeding's `scale_log` (`components`, `overrides`).
The ingredient list (`app/services/ingredients.py`, `/ingredients`) is also
the scale's own food menu: any change calls `mark_changed()`, and the menu is
sent the next time a live reading arrives. Two commands reach the scale, as
`send <opcode> <hex> <sum>` lines that the bridge and the node each check
against the same two opcodes (`0x4440` the menu, `0x4444` the food shown);
the sum is there because a long line damaged over USB must be refused, not
sent on. The menu counts as sent only when the scale has answered every page
(`menu_ack`). Nutrition
figures go as zeros unless `scale_food_figures` is on. **An empty ingredient
list must never be sent**: it would empty the scale's menu.

**Supplies** (`/supplies`, a tab of Settings; `app/services/supplies.py`). An
ingredient is also a product in the cupboard: one row per product, never per
bag, because the fob moves to the next bag. Things to hold to:
- **Stock is worked out, never stored.** In: `ingredient_stock_event`
  (purchase, count, signed adjust). Out: read from the notebook, never logged
  twice: a feeding's flour by the jar's usual flours
  (`JarFeedFlour.ingredient_id`, else `Jar.flour_ingredient_id`), its water by
  `Feeding.water_ingredient_id`, a bake's lines by `bake_ingredient_use`. A
  product is tracked from its first stock event; earlier usage is not counted.
- **A bake's lines are matched by exact name or by the baker, never guessed**
  ("What did you use?", `/bakes/{id}/supplies`).
- **One reorder alert per low spell** (`AlertKind.REORDER`, `Alert.ingredient_id`):
  a spell ends at the next purchase or count, and a dismissed alert is not
  made again by the next tick.
- **A lookup never writes.** `POST /supplies/scan` takes every barcode (typed,
  USB scanner, photo). Known: that product's Log purchase. Unknown: New supply,
  filled in from Open Food Facts then UPCitemdb for review; the raw answer is
  kept as `lookup_json` when the form is saved. Barcodes are kept as digits, a
  UPC-A as its EAN-13. Tests replace `barcode_lookup.http_get`.
- Any water is right at the station's water step; the one tapped is the one
  written on the feeding.

**Phone access** (`app/services/devices.py`, `app/routes/devices.py`, the
`Door` in `app/lan.py`). Off by default (`phone_access`). Things to hold to:
- **The main listener never leaves 127.0.0.1.** Phones come through the
  second listener, which lets a browser in only with a paired device's cookie.
- **Only hashes are stored**: of the pairing token (once, five minutes) and of
  the cookie. `GET /pair/<token>` spends nothing, because cameras and link
  previews fetch before anyone agrees; the form's POST does.
- **`lan.LOCAL_ONLY` is never served to a phone**: Settings (so the node pages
  and the pairing page too), backup, `/api/nodes`, `/demo`, the API docs. A
  new page that must stay on this computer goes under `/settings` or on that
  list. A request that changes anything must carry this listener's `Origin`.
- `device` and `pair_token` are never exported and are kept across a restore.
- `zakvaska.local` is published only while phone access is on, through
  `spawn_advert`; tests also replace `lan.name_taken` and `lan.lan_ip`.
- With `ZAKVASKA_HOST=0.0.0.0` none of it applies and nothing changed.

**The proofing box** (`/box`) is station 2: a second node
(`firmware/box-node/`, a XIAO ESP32-S3 Sense) that photographs the jars
against a light pad and reads the air and five probes. It is told one
thing back and has no other command: `aim <seconds>` (see "Aiming" below).
Things to hold to:
- **Readings are live every thirty seconds and written down every five
  minutes.** `POST /api/sensors/box` always lands in `box_live.live` (memory,
  stale after two minutes, what the heater and the pages read) and becomes a
  `BoxReading` only when the last one kept is `box.KEEP_EVERY` old. Probe
  temperatures are stored **raw**; `Probe.offset_c` is applied on the way
  out (`Probe.corrected`), so a recalibration corrects the past too.
- **A probe is its 64-bit address** (`Probe.rom`), met the first time it
  reports. Which jar it stands in is `Probe.jar_id`, a plain integer like
  every new pointer at `jar`. The ice bath (`/box/calibrate`,
  `box.ice_bath`) only offers an offset to a probe that is steady and within
  3 °C of freezing, so a probe on the bench cannot be "calibrated" by a slip.
- **Frames are files, readings are rows.** `POST /api/sensors/box/image`
  takes a raw JPEG into `data/box/YYYYMMDD/HHMMSS.jpg` (`BoxFrame`), reads
  every marked jar at once (`RiseReading`: level 0..1 of the jar's inside,
  confidence, band) and thins the files: all for three days, one an hour for
  thirty, then none. The readings outlive their frames. Frames are not in
  the backup export.
- **The reader is Pillow, not OpenCV** (`app/services/rise_vision.py`): one
  threshold and a scan up a column do not need a 60 MB dependency that has
  no wheel for every Pi. It reads the middle of the jar's box only, takes
  the dark run that starts at the floor, and knows the feeding band (above
  the starter, hidden behind it, or capping it, where the level is the
  band's middle). A `JarRoi` is the **inside** of a jar as fractions of the
  frame. Rise is against the **lowest** the starter has stood since each feed
  (`box._one_rise`), never the first reading: that is often the smear on the
  glass. **The fed level has to settle first** (1.36.0, `box._settled`):
  three photographs running within `STEADY`, or the baker's mark; a level
  left behind by a jump of `JUMP` in the first hour is never it, low or
  high. Until then the rise is `settling` and the pages say that word, never
  a percentage or 0%. `scripts/replay_rises.py` replays a whole notebook. Fed starter cannot stand lower than it was fed, so a level well
  under is starter taken out (`box.low_since`), and nothing is negative.
  Nothing is stored as a percentage.
- **On the home shelf** the box is `partials/box_art.html` from
  `box.glance`, and each jar's level is `box.rise_now` (the last point of
  `rise_series` since the feed, None once it is half an hour old). No
  figures or labels on or under the jars (Scott, 2026-12-25): they go in
  the hover card, `partials/jar_glance.html`. Nothing is written over the
  photograph either, and its window is cropped to the jars (`box._view`). A
  temperature nobody measures is dashes, never a guess.
- **`/box` shows, Settings sets** (1.28.0, Scott, 2026-12-25). The page
  (`services/box_view.py`, `box_chart.for_box`) is pictures first: the
  photograph at full width with upright gauges on its two edges, clear of
  the jars (green, amber, red: `box_view.temperature`/`humidity`; the heater
  under the first), a card per jar over the jars and the last day's chart
  under them, all on the photograph and in one window's height (the level
  zone stays clear: `box.wide_view`); on a phone they are cards below it; and one line with a button only when something is wrong
  (`box_view.concerns`). No forms, no hints, nothing about training. The one
  thing done on it is a jar's level (1.29.0): `box.level_marks` draws the
  line it is read at and, dashed and named "fed", the level the rise is
  measured from (the jar's foot is not drawn: it read as the 0%);
  the line is dragged and saved (`static/js/box_marks.js`, `POST /box/level`)
  as a `RiseLabel`. **Marks correct the rise** (`box._corrected`): by as much
  as the mark moved its own reading, the ones round it too, up to where the
  reader jumps. The `RiseReading` rows keep what the reader said. Its
  settings are the Proofing box tab: `/box/setup` (jar boxes, photos left
  out), `/box/heater`, `/box/calibrate` (probes), `/box/label` (with the
  training set). They are Settings by their looks only: their addresses stay
  outside `/settings` so a paired phone reaches them.
- **A feed is the signal that the jars are in hand** (1.36.0, Scott,
  2026-12-28: "expect jars moved after feeding, not prompting user with
  obvious question"). `box.handled`: a feed under way at the station, or a
  boxed jar fed within `HANDLED`. A photograph the app left out as moved,
  busy or misplaced in that time is `box.expected`: still left out, but no
  concern on `/box` and no question on `/box/setup`. Never the light off,
  never what the baker left out.
- **After a feed the view settles into a new normal** (1.45.0, Scott,
  2026-12-30: "Make it automatic"). `box._settled_after_feed`: a
  photograph left out as moved or busy becomes the reference when the view
  was last normal no later than `HANDLED` after a feed, no feed is under
  way at the station, and `SETTLE_SEEN` (3) photographs running since the
  feed show the same view (`box_track.still`). Three, because two is a jar
  out while the next is fed, and an empty place still "reads" a level. The
  boxes stay where they stood on the last normal photograph and the tubes'
  follow (`tubes.follow_reference`). **A moved jar is not re-found**: ring
  matching and the coloured band were both tried on the feeds of 28 to 31
  Dec and put boxes a tenth of the frame off (the red band reads as the
  wooden shelf). Never the light off, a swap, or what the baker left out.
- **It is tested against drawn frames.** `tests/synth_jars.py` draws backlit
  jars with smeared walls, condensation, bubbles and the band, with the
  truth known. No real frame has been read yet: every threshold in
  `rise_vision.py` is a first guess to be set against the real camera.
- **The training set** (`services/rise_dataset.py`, `/box/label`, off:
  `box_collect`): while collecting, frames are `BoxFrame.kept` and never
  thinned; every frame carries the jar boxes it was read with
  (`rois_json`), and a `RiseLabel` is the true level of one jar in one
  frame (null: can't tell). The export is a zip of frames, crops and
  `labels.csv`. Nothing here deletes a frame or a label.
- **The boxes follow the jars, and a box not as normal is left out**
  (`services/box_track.py`, 1.24.0). A frame is matched, at a quarter size,
  to the one the boxes were drawn on (`JarRoi.frame_id`): the camera's
  shift, then each jar's nudge by the ring round its box (its inside is the
  starter, which changes). `BoxFrame.unusual` says why a frame is not
  normal (`dark`, `moved`, `busy`, `baker`) and `unusual_by` who said so; a
  baker's word is never overruled. Such a frame gets no reading and is not
  in the queue, but a frame marked before it was found so stays in the set:
  its crop and mark agree. `rois_json` is the boxes the frame was read with
  (followed ones now) and a recheck never changes it on a marked frame.
  A jar with a colour (`Jar.cap_color`) is looked for at the foot of every
  box (`box_track.bands`, 1.35.1) and stands where it is clearly strongest;
  under another jar's box it is "misplaced". Faint, equal or grey says
  nothing: looking lower took the dark floor for a blue band and swapped two
  names. Check a change to it against the saved photographs, names permuted.
  The same whole swap on `box.SWAP_SEEN` photographs in a row is followed
  (1.25.3, `box._follow`): the jars' boxes are relabelled to where each
  stands, on that photograph, and it reads as normal (`followed` in
  `track_json`). A partial swap is never guessed, except one colourless jar
  left over (`box_track.swap_of`).
- **Projected against real is one graph** (1.38.0; Scott, 2026-12-28: "It
  needs to be 1 card"): what the camera saw is drawn on the feeding ribbon
  itself, home and jar page, never in a card of its own.
  `services/rise_compare.py` finds the marks and words (`onto`, from
  `box.feed_rises`) and `ribbon.py` lays them out (`RibbonSeries.seen`,
  `seen_peaks`, `said`); `rise_compare.ribbon` is `plan.build_ribbon` with
  them, opened back `BACK_H`, or to the feed before last within
  `BACK_MOST_H`. The top of a jar's curve is its usual peak (`usual_peak`:
  the median of feeds seen to peak, 100% under `USUAL_FROM`, and said). A
  peak is called only once clearly turned down (`real_peak`); gaps in the
  photographs stay gaps. **Comparison only: nothing in it may feed a
  prediction, a plan or an alert**: it is added to a series after the plan
  is made (`test_it_changes_no_prediction`).
- The chart on a jar's page is `services/box_chart.py` + inline SVG
  (`partials/box_chart.html`); its styles are in `app.css` because the jar
  page does not load `station.css`.
- Over USB instead of Wi-Fi the node's lines go through the same bridge:
  `bridge.py --node box-node`. With two boards plugged in each bridge asks
  the boards their names (`find_port(node=...)`) and never guesses.

- **Aiming** (1.41.0, `/box/aim`, Scott, 2026-12-29: "I'll grow old
  waiting 5 min for each adjustment try"). `box_live.aim` puts `aim <s>`
  in the answer to the box node's post; the node (fw 0.3.4,
  `lib/boxnode/src/aim.*`) then photographs every 5 s, 900 s at most, and
  runs out by itself. While aiming, `box.take_photo` only shows a
  photograph (`box_live.view`) and keeps none: no frame, no reading, no
  tube followed. `services/box_aim.py` says how sharp it is (no right
  value, only higher is sharper) and what each tube's place shows. All in
  memory.

**Sample tubes** (1.40.0, Scott, 2026-12-29; `services/tubes.py`,
`services/tube_vision.py`). A pinch of the dough in a banded tube in the
box, so a rise is done by what the camera saw. Things to hold to:
- **The bands are the scale.** Top edge of the lower band is the fill line
  (0), bottom edge of the upper is double (1): a `TubeReading.level` is in
  those band units, and the rise is `(1 + level) / (1 + base)`, the base
  being the lowest the sample stood in its first 20 minutes. Never a
  percentage stored. The opposite of a jar, where a band hides the level.
- **A tube is a place** (`BoxTube`, drawn on `/box/setup`, saved by
  `POST /box/tube`). Its bands (`zero`, `full`, `thick`) are its own once
  learnt from a photograph of it standing empty (`marks_at` set). The upper
  band, found again near where it stood, is what lets a tube put back a
  little off read the same.
- **A filled tube is read whether or not it was seen empty** (1.44.0,
  Scott, 2026-12-30: "It should read new tubes no matter if it's in one or
  2"). Bands with `marks_at` null are a working guess: carried into the new
  box when it is redrawn (`tubes._carry_marks`), or made out over the dough
  (`tube_vision._guess`: the upper band is the darkest stripe above the
  dough; the fill line is the top of the dark, or another tube's spacing
  below the upper band once the dough has left it). They are read by, and
  the empty tube's real pair replaces them. `unmarked` now means something
  is there that cannot be read; bare light is `absent` with or without
  bands. **Redrawing a box never ends a sample, takes its name or deletes
  its readings**; `tubes.reread_since` reads one tube again off the kept
  photographs and leaves samples alone. A jar's box drawn again
  (`box.set_roi`) makes the newest photograph the reference: the tubes'
  boxes move with the camera to it (`tubes.follow_reference`) and the
  tubes are read off it with the jars (`box.reread_latest`, 1.44.1).
- **In and out is seen, never asked** (`tubes._follow`): dough opens a
  `TubeSample`, empty or absent twice running closes it. So does dough
  standing `RENEWED_DROP` lower after a gap (1.43.0, `_renewed`: a
  photograph that did not show it, or `GAP` with none): emptied and
  refilled, the old sample ends where the gap began. A photograph that
  is not normal says nothing about the tubes.
- **Whose it is**: the one running step that wants a sample and began
  within `LINK_WINDOW` of it (`link_waiting`), else the baker's word
  (`POST /bakes/{id}/stages/{log}/sample`). Two candidates: nobody's.
- **Not a step**, for the reason a fold is not: `rise_pct` on the step
  (`BakeStageLog`, from `RecipeStage.rise_pct`, else the settings
  `sample_bulk_pct`/`sample_levain_pct` when a tube exists), written by
  `followalong.midway_reminders`. A later step with a figure and no sample
  of its own reads the bake's tube still in the box (`sample_for`).
- **The alert is a moment read off the readings** (`ready_moments`,
  `AlertKind.RISE_READY`): the second photograph running at the figure, or
  a sample clearly turned down. Reconciled like every stage alert, so it is
  made once. While `tubes.watching`, the step's planned end is not a
  `STAGE_DUE` moment; a tube gone quiet gives it back to the clock.
- **A sample that is nobody's alerts by itself** (1.42.0, Scott,
  2026-12-29: "Why should I be sitting and monitoring rise?"):
  `tubes.reconcile_alerts`, at `tubes.alone_pct` or a clear peak, once,
  as `Alert.tube_sample_id`. The figure is by its name (1.43.0, Scott,
  2026-12-30): "dough" takes `sample_bulk_pct`, a levain, starter or sponge
  `sample_levain_pct`, anything else `ALONE_PCT` (doubled). Nothing is set up or asked. A tube read absent
  and seen again within `SAME_WITHIN`, no lower and never empty in between,
  is the same sample (`_same_again`). `TubeSample.label` is what the baker
  calls it ("Wheat levain"): the sample's, never the tube's, so it goes
  with the sample (`tubes.called`, `POST /box/tube/sample`).
- **On `/box`** (Scott, 2026-12-29: "indicators for the tubes ... as we
  have for the main jars"): `tubes.on_photo` gives each place that holds a
  tube its two lines and the dough's top on the photograph, and a narrow
  tile in the jars' row, in standing order. A place with no tube in it
  (last read `absent`, no sample) gets neither; a tube that cannot be read
  gets its tile, saying "no bands", and no lines. No words on the photograph; not draggable.
- **The lines are drawn where the reading found them** (1.46.0):
  `TubeReading.zero_y`/`full_y` are the two edges on that photograph
  (fractions of its height), the marks moved by how far the upper band
  stood from them (`Seen.zero`/`full`). `on_photo` draws those, and the
  tube's marks only for a reading that has none.
- **The level is dragged like a jar's** (1.46.0, Scott, 2027-01-01):
  `POST /box/tube/level` keeps a `TubeLabel` (`tubes.mark_level`), and
  `tubes.levels` puts the sample's readings right through the jars' own
  `box._corrected` (`LEVEL_JUMP`, band units, past either band). Rise,
  card and alert read `levels`; the `TubeReading` rows keep what the
  reader said. Only a photograph the tube was read on with dough in it.
- The jar tracker leaves tube places out (`box_track.look(ignore=)`).
- **A band is a dip in the light, dough is dark** (1.40.1, the first real
  tubes: marker-pen rings read at 0.5 to 0.76 of the light). `FAINT` finds
  bands, `DARK` the dough. A tube's lit strip is a dozen pixels, less than
  the camera's shift is known to, so `tube_vision.find` tries a few pixels
  each side when no band is found. Marks are never learnt over dough.
- Tested against drawn tubes (`tests/synth_tubes.py`, `pair` for two
  places) and three real photographs: two empty tubes
  (`tests/fixtures/box-tubes-empty.jpg`), one filled tube in the second
  place with the first bare, and both risen (`box-tube-filled-` and
  `box-tubes-risen-2026-12-30.jpg`).

**Nodes on Wi-Fi** (`docs/node-protocol.md` is the contract; firmware and
app are both written to it). The counter node is given Wi-Fi over USB, is
paired with a token, and then posts its own lines without a bridge. Things
to hold to:
- **The Wi-Fi password is only passed through**: Keychain / nmcli / the form
  to the serial line. Never stored, logged, rendered back, or carried in an
  exception. Serial traces write `psk` and `token` as `***`
  (`node_serial.redact`); `TestThePasswordIsOnlyPassedThrough` hunts for it.
- **The network listener is for nodes, and for paired phones when that
  is switched on** (`app/lan.py`): a second listener on 8421 serving three
  token-checked routes through `lan.door`, and 404 for everything else from
  anyone without a paired device's cookie (see "Phone access"). The notebook stays on 127.0.0.1. It starts at
  Connect, with consent, and is advertised as `_zakvaska._tcp` with the
  notebook's `server_id`; the node finds its server by that id, not by a
  stored address. Never send a node a URL that means this machine.
- **Opening a node's port must not restart it** (`node_serial._open_serial`:
  both control lines raised, RTS lowered first on close). A restart throws
  away a new image that has not yet proved itself, and anything written to
  a chip that is still starting leaves its USB receiver deaf until the next
  flash. `Link.restart()` is the one deliberate restart, used only to hear
  who a silent board is. Both were found on the real board.
- **A board that named itself as another node is never flashed.** Only a
  board that says nothing at all, or an old counter node, gets the first
  flash; the box node is the same chip with the same USB id.
- **The partition table is frozen** (`firmware/counter-node/partitions_zk.csv`,
  8 MB, two 3 MB slots, spare room). An OTA cannot change it.
- **A new image proves itself or is rolled back**: Wi-Fi joined and one
  post answered (or, with no network stored, one `hello` over USB) within
  five minutes. `esp32s3_badimage` is the test image that never does.
- **Zakvaska stays MIT, so esptool (GPL) stays apart.** It is only ever
  run as a separate program (`node_flash.run_esptool`, two commands
  allowed), never imported: `TestEsptoolStaysApart` greps for an import.
  In the desktop build it is its own executable in its own folder
  (`desktop/esptool-tool.spec`, `Resources/esptool/`) with its LICENSE and
  the pinned source beside it; the server's spec excludes it and
  `build_server.py` refuses a server that holds any of it.
  `THIRD-PARTY-NOTICES.md` says what is carried and what is not yet listed.
- **A bridge is paired like a node** (`app/services/bridges.py`): once
  anything is paired, the older sensor endpoints want a bridge's token from
  everyone, this machine included. The token lives in a 0600 file
  (`--token-file`), never on a command line.
- **A USB update is windowed and falls back** (`node_flash.ota_usb`): the
  node says its window, the host keeps it full, and any stall drops to the
  slow, proven one-piece-at-a-time pacing for the rest of the update.
- The firmware bundle (`app/firmware_bundle/`, built by
  `scripts/build_node_firmware.py`, not in git) rides in each release.

**Never aim a destructive command at real hardware.** Not at the scale,
not at a Shelly plug, not at any device that is not ours: no factory reset,
firmware update or OTA, calibration, pairing or binding opcode is ever sent
toward one, **and not to test that a guard refuses it either**. A guard is
proven in unit tests and in the simulator, where a failure costs nothing; on
real hardware only send what is safe if every guard fails. The guards and
their tests: `firmware/counter-node/lib/hostline/` (which host lines the node
passes to the scale; `test/test_native/test_hostline.h` has the destructive
opcodes as cases that must be refused) and `allowed()` in
`tools/counter-bridge/bridge.py` (`test_bridge.py`). This rule exists
because a reset opcode was once written to the real node "to check the
allow-list". It held. That was luck, not a test.
**Zakvaska's own nodes are the one exception** (Scott, 2026-12-01): our own
firmware may be flashed and updated onto our own ESP32 nodes, a bad image
included when the point is to prove rollback, because a node is always
recoverable over USB. Chip-id first, name the port, never let an upload
choose: the counter node and the box node have the same USB id.

**The weigh station's additions** (1.13.0, firmware 0.6.0). Things to hold to:
- **Two node targets, one codebase.** The S3 keeps its PN532 on I2C; the
  XIAO C6 on a Grove Base has the Grove NFC unsoldered in UART (HSU) mode
  and the ST25DV64 alone on I2C. `src/pn532_link.cpp` is the only place
  that knows which; pins and the Grove port map are in `include/pins/`. The
  C6 has 4 MB and its own frozen table (`partitions_zk_4mb.csv`).
- **The app decides, the node draws.** The LED stick's mapping and colours
  are `services/ledbar.py` (LEDs 1-5 up to 10 g short, 6-10 for the last
  10 g, the station's own `zone()`), sent as `led ...` lines; the node only
  renders them, capped, and goes dark if they stop. `led_bar` switches it off.
- **`/tap`** (`services/tap.py`, `routes/tap.py`) is the tap tag's one link.
  Its order is fixed and tested: pairing, a supply fob in the last 30 s, a
  jar on the scale, a finished bake with no photo, the next due jar, home.
  An unpaired phone may reach `/tap` and `/tap/pair` and nothing else, and
  only **asks**: a person allows it at Settings → Devices (in memory, five
  minutes, three at most). A tap is never consent by itself.
- **Gift stickers** (`services/gift.py`, `site/loaf/`, on Netlify as
  `zakvaska-loaf`, published by hand with `scripts/deploy_loaf_site.py`): the
  loaf's day, name and flours travel after the `#` of the link and nowhere
  else; nothing personal, no server. Never written to a jar's or a supply's
  tag, never to a fob (four-byte UID, SAK 08), only an NTAG215 whose CC says
  writeable, pages 4..129, never locked, read back before `ok`. The app
  checks first and the node checks again. The one exception to "in the
  link": the loaf's photo, if `gift_photos` is on, published as
  `loaf/p/<12 random chars>.jpg` (`GiftPhoto`), named by `p=`. A Netlify
  failure never stops the sticker. The token (`netlify_token`, else
  `NETLIFY_AUTH_TOKEN`, else the Netlify CLI login) is a `SECRET_SETTINGS`
  key and never rendered. Netlify deploys whole sites, so both the app and
  `scripts/deploy_loaf_site.py` deploy by file digest and keep `loaf/p/`.

**The AI assistant endpoint** (`/mcp`, 1.17.0). The notebook is a Model
Context Protocol server, so Claude and other assistants can read it and log
to it. Things to hold to:
- **One registry.** Every tool is in `app/services/assistant/tools.py`:
  name, description, JSON schema, read-only or not, and a function taking
  the page's own `ViewContext`. Tools call the services the pages call, in
  the pages' order (`plan_timing`/`plan_bake` go through the planner's own
  `routes.plan._read_inputs`); nothing is worked out a second way. Skip a
  tool rather than invent logic for it.
- **No deleting.** No tool archives, clears, undoes or removes anything.
  `call` commits a write and rolls a read back.
- **Corrections (1.20.0, Scott, 2026-12-12).** The `edit_*` tools change
  only the fields given, through the same services and checks as the
  page's form (`edit_jar` the jar's Edit page, `edit_bake_result` the
  result form, `edit_recipe` the recipe form, which makes a new version).
  A feed and a jar note have no form; `edit_feeding`/`edit_note` go
  through `jars.update_feeding`/`update_observation` with the checks the
  tools that wrote them use, keep `source`, and set `edited_by`/`edited_at`
  ("edited by assistant"). `edit_step` corrects a step's times or notes
  (`bakes.correct_stage_times`). The panel's Undo puts each back field by
  field (`undo._ROW_TOOLS`); a recipe version is never taken back.
- **Marked.** What an assistant writes carries `source = "assistant"`
  (`Feeding.source`, `Observation.source`, `BakeStageLog.source`) and the
  pages say "by assistant". A tap on the bake page writes `source = None`,
  so the mark always names whoever said it last.
- **Display units out, written quantities in**, through
  `forms.req_weight`/`opt_total_weight` as a form field does; times in are
  the kitchen's wall clock.
- **Who gets in** (`app/routes/mcp.py`): loopback address and loopback Host
  with no foreign `Origin` while the notebook listens to this computer; a
  bearer token (`mcp_token`, a `SECRET_SETTINGS` key, made on first use,
  shown only on Settings) for everyone when `ZAKVASKA_HOST=0.0.0.0`. `/mcp`
  is in `lan.LOCAL_ONLY`, so a paired phone never reaches it.
- Stateless Streamable HTTP with JSON answers: the SDK serves both the
  2025-11-25 handshake and the 2026-07-28 stateless protocol, and
  `tests/test_mcp.py` runs the SDK's own client through both.
- The last client's name and time are `mcp_last_client`/`mcp_last_seen`,
  written at most once a minute.
- **Settings → AI assistant** (`app/routes/assistant.py`) gives out the
  address the page was opened on (the desktop app may not be on 8420), and
  its tips are hints (place `assistant`). The Claude Desktop extension
  (`zakvaska.mcpb`) is built on request by `services/assistant/bundle.py`
  from `app/mcpb/server/bridge.js`, a dependency-free Node relay that keeps
  nothing; `scripts/build_mcpb.py` writes the same file for each release.

**The assistant panel** (1.18.0): a drawer on home and a bake's page,
counter mode included, where the baker chats with a model they bring a key
for (Settings → AI assistant → Use in Zakvaska). Things to hold to:
- **One loop, four formats.** `services/assistant/chat.py` runs the loop
  over the same registry as `/mcp` (`tools.call`), at most `MAX_ROUNDS`
  model calls a reply. `providers.py` speaks each provider's own tool
  format: Anthropic Messages, OpenAI Responses (stateless, reasoning
  carried back encrypted), Gemini `generateContent`, and Chat Completions
  for OpenRouter, Ollama and LM Studio. Plain urllib, one `http_post` that
  tests replace; nothing in the suite reaches a provider.
- **The wire is append-only.** What a provider answered goes back to it
  word for word (`AssistantChat.wire_json`): thinking blocks, reasoning
  items and thought signatures depend on it. The system prompt is fixed for
  a conversation; the time rides on each message. A change of provider or
  model rebuilds the wire from what the panel shows.
- **Undo is the baker's, not a tool.** Each write is an `AssistantMessage`
  line; `services/assistant/undo.py` takes back a feed (and the schedule it
  moved), a jar note, or a step's start, finish, note or peak, only while
  nothing has been done on top of it. The MCP tools still cannot delete.
- **The key** (`assistant_key`) is a `SECRET_SETTINGS` key: never rendered
  beyond its last four characters, never exported, and taken out of any
  traceback that is logged (`chat._log_fault`).
- **Nudges** (`services/assistant/nudges.py`, off: `assistant_nudges`)
  ask for an alert's line `LEAD` before it is due, on a thread with a
  20 s timeout, and keep it on `Alert.nudge`; `push.message_for` adds it
  when it is there. The scheduler only starts threads: a slow or failed
  model never holds up or drops a push. At most `assistant_nudge_cap` a
  kitchen day, counted when asked.
- A reply runs on a background thread with its own session; the panel
  polls `/assistant/chat/{id}/log` while `busy_since` is set. Tests run it
  in line (`chat.spawn`, replaced in `tests/conftest.py`).

**Kvas** (`/kvas`, 1.30.0, Scott, 2026-12-25; `app/services/kvas.py`). Laid
out as the bakes are, on purpose: a new page or control there copies the bake
page that does the same thing. Things to hold to:
- **A `BrewStep` answers to the names a `BakeStageLog` does**, so
  `followalong`, `bakes.start_stage` and the bake templates
  (`partials/bake_now.html`, `bakes/parts/sheet.html`, `manage.html`) work on
  a brew. Those take `step_base` (default `/bakes/<id>`) and `thing`.
- **Ratios are grams to a litre**, kept on the brew; grams are worked out by
  `kvas.lines`. Sugar and culture follow `strained_l` once it is known.
  Every usual figure and word is in `app/data/kvas.py`.
- **The state is the clock and the temperature first, then the baker**
  (`state_of`): a taste or a pH overrules the hours. The box's air is used
  only when the brew stands in it (`in_box`) and only when it reports.
  A check moves the ferment's planned end (`retime`), so the alerts follow.
- **Poured into another** is `Brew.joined_id` (1.35.0): the brew is done, its
  page is drawn from `kvas.carried_by`, and its steps that never happened are
  not offered. Only a brew under way can be poured into; reopening clears it.
- **Taste** is a pick while it ferments (it judges the ferment) and, from then to
  the last step, the rating, taste and fizz under "How is it?" (1.35.5). Those
  are the result's own fields (`kvas/verdict.html`, both forms), and noting
  them does not finish the brew.
- The alcohol is from the same vessel's lost weight, and is an estimate.
- **Fresh bread** is `Brew.bread_g` (null: dried crusts), and gives the brew a
  `kvas_dry` step. `kvas.drying_of` is one exponential; a weight taken on the
  way sets its speed. The litres follow only a weight of the finished crusts.
- **Malt with crusts** is `Brew.malt_g`, grams in all and not to a litre: it is
  what went in, whatever the litres become.
- The assistant reads a brew (`get_brew`, `AssistantChat.brew_id`) and has no
  tool that writes to one.
- The darker brown is tokens on `.is-kvas` (set on `<body>` by the path), in
  both themes. Nothing else restyles a shared part.

**Cheese and kefir** (`/cheese`, 1.33.0, Scott, 2026-12-26;
`app/services/cheese.py`). Kvas's twin, for the fresh acid-set cheese Kate
makes. Things to hold to:
- **What the two share is in one place**: `services/ferment.py` (how far a
  ferment is by the clock, the temperature and the readings; the bar; the
  alerts), `routes/followed.py` (planner fields, the step routes, the page's
  timeline), `models/steps.py` (`WrittenStep`) and `partials/batch/`. "Right now" is
  `followed.Panel` through `partials/batch/now.html`, on a batch's own page,
  under way or finished, and **never on a section's page** (Scott, 2026-12-26:
  it "should not appear on Kvas top page, but be on the individual brews
  pages"). On the page of a brew poured into another its buttons send `back`,
  that page. A third thing of this kind starts from those and copies neither
  section.
- **Salt follows the weighed curd** (`Cheese.curd_g`, `salt_pct`), never the
  milk: until the curd is weighed there is no amount, and the page says so.
- **Cooled in the whey** (1.39.0) is `cool_min` on the figures, and only a
  warmed curd has it: `cheese_cool`, between the warming and the cloth. Its
  three hours (`COOL_MIN`) are an estimate; a temperature at or under
  `COOL_TO_C` overrules its clock.
- Only the steps chosen are written (`cheese.specs`). A kefir is a `Cheese`
  with `kind` "kefir" and has no curd, salt or press.
- A pH overrules a look and a look a taste (`cheese._word`); the newest check
  that says anything overrules the hours, and `retime` moves the plan.
- **What sets it** (1.34.0) is the method: `Reads.method` is sour (a culture),
  rennet or acid (hot milk), worked out from the figures, never stored. Rennet
  is dosed from the packet: `tablet_l` is what one tablet sets, remembered as
  the setting `rennet_tablet_l`, rounded to the scored quarters. Extension
  recipes assume a weaker tablet: never print their counts as the dose.
- **A recipe is figures, and a batch is the same figures** (`Figures` in
  `models/cheese.py`; `services/cheese_recipes.py`, `/recipes/cheese`). The
  planner's fields (`cheese/fields.html`, `routes/cheese.read_mix`) are the
  recipe form too, and the steps come from `cheese.specs`. Its tables are its
  own, so no bread code meets a cheese. Seeds (`app/data/cheese_recipes.py`)
  are added by `key` as the app starts and never changed after.
- Every usual figure, with where it came from or that it is a guess, is in
  `app/data/cheese.py`.
- Its milk white is on `<html>` (`html.is-cheese`), light in both themes, form
  controls too: the dark tokens are `:root:not(.is-cheese)`. No neutral there
  leans to green (Scott, 2026-12-26). The assistant reads (`get_cheese`) and
  writes nothing.

**Never rebuild `jar` or `feeding` in a migration.** SQLite adds a
constraint by rebuilding the table, the rebuild drops the old one, and with
foreign keys on that cascades through every feeding the jar owns. Add
columns and indexes in place (`op.add_column`, `op.create_index`), which is
why `jar.jar_type_id` is not a database foreign key and the feeding's
idempotency key is a unique index.

The node's firmware is `firmware/counter-node/` (PlatformIO, with its own
toolchain directory and tests; nothing under `app/` knows it exists), the
serial-to-HTTP bridge is `tools/counter-bridge/`, and the scale's protocol is
`docs/cosori-protocol.md`. None of the three is part of a release.

The original v1 plan and its acceptance checks are in `docs/dev/TODO-v1.md` (all done).
Commit at the end of each piece of work, and stop to ask if anything is ambiguous.
