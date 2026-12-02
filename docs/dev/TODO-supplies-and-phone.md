# Supplies + phone access: handoff for the local Code session

Decided with Scott on 2026-12-01. Two features, one branch. Work through the
phases in order, commit at the end of each phase, and keep the suite green.
Follow CLAUDE.md, including the house comment and docstring style.

## Before you start

1. **Don't branch until PR #44 (`node-provisioning`) is merged.** This work
   builds on `app/lan.py`, which only exists on that branch. Once #44 is in
   `main`, create `supplies-phone` from `main`. If #44 is still open, stop and
   tell Scott. Don't stack the new work on an unmerged branch.
2. Back up the live DB (`data/zakvaska.db`) the same way earlier migrations
   did. Every migration adds tables or columns in place. Never rebuild `jar`,
   `ingredient` or `feeding`.
3. Read these first: `app/models/ingredient.py`, `app/services/ingredients.py`,
   `app/services/jar_ident.py`, `app/templates/station/ingredients.html`,
   `app/lan.py`, `app/services/push.py`, `app/services/qr.py`,
   `docs/node-protocol.md` (the `tag` line), and `desktop/` (the Tauri shell
   and its server sidecar).

## What was decided (don't reopen these)

- **A supply is one entry per product. It extends `Ingredient` and is not a
  new parallel table.** `Ingredient` is already "what is in a bag or bottle",
  and it already has the per-product `nfc_uid`. Scott's tags are reusable
  coloured key fobs on clips: the same fob moves from one bag of a product to
  the next. So the tag stays on the product, and buying a new bag never
  touches the tag. `name` stays the 20-character name the scale shows; add a
  longer `product_name` for everything else.
- **Stock is tracked as purchases in and usage out**, and drives repurchase
  reminders.
- **Phone access is off by default.** The notebook keeps listening on
  127.0.0.1 only. Phones reach it only after pairing.
- **The NFC reader works.** Scott burned the antenna on his reader, so until a
  new one arrives only an active Flipper Zero emulating a tag registers. Test
  tag flows with the existing tag-line simulator/tests. Scott can do a real
  check with the Flipper.

## Phase 1: Supply data (migration + services)

Add these columns to `ingredient` (all nullable or defaulted, added in place):
- `product_name` (≤120), `brand`, `barcode` (unique when set; store the
  digits, normalise UPC-A/EAN-13 so the same product can't be stored twice
  under both forms), `package_g` (net weight of one package), `notes`,
  `photo_id` (reuse the photo pipeline, HEIC included).
- `specs` JSON, keyed by role:
  - flour: protein %, ash/extraction, grind (fine/medium/coarse/meal), mill/origin
  - water: source (tap / filtered tap / bottled spring / distilled / RO),
    TDS ppm, pH, chlorine vs chloramine, hardness
  - others: free notes only
- `lookup_source` + `lookup_json`: the raw barcode lookup response, so a
  lookup is never repeated.
- `reorder_days` (default 7) and `reorder_min_g` (nullable).

New table `ingredient_stock_event`: `ingredient_id`, `kind`
(`purchase` | `count` | `adjust`), `grams`, `packages`, `price`, `store`,
`best_by`, `at`, `note`.
- `purchase` adds stock. `count` means "I weighed or eyeballed it, there's X
  left" and resets on-hand to that figure. `adjust` is a signed correction.

Usage comes from things already logged. Don't make a separate usage log the
user has to keep:
- Feeding flour: `jar_feed_flour.grams` where `ingredient_id` is set.
- Feeding water: add a nullable `feeding.water_ingredient_id`. Default it to
  the jar's last-used water, and let the feed form and the feeding station
  pick it. Put water sources in the same list as everything else, e.g. "Spring
  water" and "Tap, filtered".
- Bakes: add `bake_ingredient_use` (`bake_id`, `ingredient_id`, `grams`). When
  a bake is created, map each scaled recipe ingredient to a supply: first by an
  exact (normalised) name match, otherwise the user picks. Show this as a
  short "What did you use?" step with the matches pre-filled. Leave unmatched
  lines alone rather than guessing.

On-hand = the last `count` (or zero) + purchases − usage − adjusts since then.
**Tracking for a product starts at its first stock event.** Usage from before
that is ignored, so there's no history to backfill and no report needed.

Reminder: estimate days left from the last 14 days of usage, falling back to
all usage when there's too little. Raise one alert through the existing alerts
system (and push, if it's configured) when days left ≤ `reorder_days` or
on-hand ≤ `reorder_min_g`. The alert clears on the next purchase or count. One
alert per product per low spell; don't nag every time the scheduler runs.

Tests: stock arithmetic, normalising barcodes, usage from feedings and from
bakes, raising and clearing alerts, and a migration up/down against a copy of
a seeded DB.

## Phase 2: Setup → Supplies UI

- Move the ingredient list in `station/ingredients.html` into **Setup →
  Supplies**. Keep its drag-to-order (the scale menu order) and its
  tag-assign behaviour. The station page links there instead of being a
  second copy.
- List grouped by role, one row per product: scale name, brand, on-hand bar
  with days left, tag colour chip (add a short `tag_label` column such as
  "red fob", so a fob can be told apart at a glance), and a low-stock badge.
- Detail page: specs for its role, stock event history, "Log purchase" (a
  quick form defaulting to 1 × `package_g`), "Count it", and assigning or
  reassigning the tag through the existing tap flow. Reassigning a fob that
  already belongs to another product or jar asks for confirmation and clears
  it from the old owner (`jar_ident` already does this for jars).
- Layout follows the facelift design tokens. Check at 390 / 1280 / 1920 px
  and save screenshots under `docs/screenshots/supplies/`.

## Phase 3: Barcodes

Inputs, all ending at one `POST /supplies/scan` that takes a code:
1. **A keyboard-wedge field.** A USB barcode scanner types the code and presses
   Enter. Always present, and it also works for typing a code by hand.
2. **A photo**: `<input type="file" accept="image/*" capture="environment">`.
   The server decodes it with `zxing-cpp` (pip wheels, no system libraries).
   Confirm wheels exist for macOS arm64, Linux arm64 (the Pi) and the Docker
   base image *before* adding the dependency. If any is missing, stop and
   report. This is the phone path, because phones on plain HTTP can't open a
   live camera.
3. **Live camera on the Mac only**, where the page is a secure context because
   it's served from the same machine. Use a vendored zxing WASM build (no CDN;
   the app works offline). In the Tauri window this needs a camera usage
   description in the macOS Info.plist. If live scanning in the Tauri webview
   takes more than a short effort, drop it: (1) and (2) are enough.

Lookup, for an unknown code:
- First Open Food Facts: `https://world.openfoodfacts.org/api/v2/product/<code>.json`.
  Send a real User-Agent (`Zakvaska/<version> (+hackaday project URL)`) and
  map `product_name`, `brands`, `quantity` → `package_g`, and the nutriments
  per 100 g → the eleven `FIGURES`.
- Fallback: UPCitemdb's free endpoint `https://api.upcitemdb.com/prod/trial/lookup?upc=<code>`.
  It needs no key and allows about 100 requests/day per IP. Handle 429
  quietly.
- Cache every response in `lookup_json`. Offline or no hit → a blank form
  with the barcode filled in. The user always reviews before saving; a lookup
  never writes directly.
- Credit Open Food Facts (ODbL) in `THIRD-PARTY-NOTICES.md` and with a small
  "data from Open Food Facts" line on the review form.

Scan behaviour: a **known** barcode opens "Log purchase" for that product (the
restock path). An **unknown** one opens "New supply" pre-filled from the
lookup.

Tests: mock both HTTP services (no network in the suite); decode fixture
images (a UPC-A and an EAN-13 photo committed under `tests/fixtures/`).

## Phase 4: Phone access (pairing)

Background: the notebook has no login, so `app/lan.py` deliberately keeps the
notebook on 127.0.0.1 and opens only a nodes-only second listener (8421).
Phones go through that second listener, gated by a paired-device cookie.

- New setting `phone_access`, **off by default**. Turning it on starts the
  second listener if `lan_access` hasn't already. Turning it off makes the
  listener nodes-only again, or stops it if nodes don't need it.
- **Setup → Devices → Pair a phone**: a one-time token (single use, expires in
  5 minutes, stored hashed) in a QR code (reuse `services/qr.py`) for
  `http://zakvaska.local:<port>/pair/<token>`. Show a second, smaller QR with
  the LAN IP version labelled "didn't open? try this one" (older Android
  phones can't resolve `.local`).
- `/pair/<token>` sets a device cookie: 32 random bytes, stored hashed,
  HttpOnly, SameSite=Lax, about a year long. It then asks for a device name
  ("Scott's iPhone"). The Devices list shows name and last seen, with Revoke.
- Extend the `NodesOnly` gate: a request with a valid device cookie gets the
  notebook. On the network listener, everything except these stays
  localhost-only: Settings, backup/restore, node flashing/firmware/provisioning,
  and pairing itself. Reject POSTs whose `Origin` doesn't match the host.
  Rate-limit `/pair/*`.
- **A `zakvaska.local` hostname**, published only while phone access is on.
  Do it the same way `lan.py` already runs the system tools: on macOS,
  `dns-sd -P Zakvaska _http._tcp local <port> zakvaska.local <lan-ip>`; on
  Linux, `avahi-publish -a zakvaska.local <ip>` (or `-s` with a host). If the
  name is taken, use `zakvaska-2.local` and so on, and put the name actually
  in use into the QR. Keep the existing `_zakvaska._tcp` sign as it is. Route
  the process start through `spawn_advert` so tests never start it, and
  republish when the IP changes.
- **Docker / `ZAKVASKA_HOST=0.0.0.0` mode:** leave its current behaviour
  unchanged (that user chose to open it). Document that pairing applies to the
  desktop/run.sh build only. If the code makes this ambiguous, stop and ask.
- Phone niceties: `capture="environment"` on the bake and observation photo
  inputs; a web app manifest and apple-touch-icon so "Add to Home Screen"
  looks right. No service worker: it needs HTTPS. Push stays on the existing
  ntfy route.
- README "Use it from your phone" section. macOS asks once to allow incoming
  connections for the server, and that's expected. Explain the `.local`
  versus IP QR codes.

Tests: token single use and expiry, cookie gate, the localhost-only paths
returning 403/404 over the network listener, the Origin check, and that the
listener is off by default.

## Phase 5: Wrap-up

- CHANGELOG, screenshots, PR against `main` with a short summary.
- Report to Scott only what needs his hands (below).

## Scott's hands-on checks (keep this list this short)

1. Click "Allow" on the macOS incoming-connections prompt once.
2. Turn on phone access, scan the pairing QR with his phone, and add it to the
   home screen.
3. Scan one real flour bag's barcode (Mac or phone) and log a purchase.
4. With the Flipper, tap a fob emulation on the counter node to assign a tag
   to a supply.

## Stop and ask Scott if

- #44 isn't merged yet.
- A `zxing-cpp` wheel is missing for any target platform.
- Extending `Ingredient` would break the scale menu sync (name length,
  ordering, the 50-food cap). Don't work around it quietly.
- Anything would need the main listener to leave 127.0.0.1.
