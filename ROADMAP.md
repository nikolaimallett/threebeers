# Roadmap

Planned work beyond the current release. **0.4.0** is cut (the catalog
release); the items below are the **0.5.0** scope — the rest of the shelf
after the 0.4.0 work landed.

## 0.5.0

The 0.4.0 shelf, cleaned out — the two refactors from the 0.3.1 review, venue
suggestions, and login rate-limiting — plus the deferred decisions that came
due: changing a drink's producer, the index pages' creation links, and the
rating slider. The release also carries the catalog work that landed after
0.4.0 without its own scope section — drink and producer editing,
catalog/timeline filtering by tag, and the tags page.

### 1. Pickers: merge results as data, not DOM — landed

The three form pickers fetched an HTML partial and re-parsed it with
`DOMParser` just to merge the local and server rows by id. The pick endpoints
now answer JSON rows, a shared `picker.js` carries the escape, the guarded
local search, the merge, and the debounced trigger, and each picker renders
once. The pick partials are gone. design.md §5 records the endpoint shape.

### 2. Split offline_sync.js — landed

Queueing, flushing, and the queued/stuck surface stayed in `offline_sync.js`,
which exposes what the forms need; the form wiring (the submit handlers, the
redirects, the error slots, the outbox-to-form filling) moved to
`offline_forms.js`, which waits for the queue's database before it wires. The
surface is unchanged — the queued/stuck copy still renders on load, offline
or not, before any flush.

### 3. Venue suggestions on the check-in form — landed

The venue field was free text with nothing to reuse: every check-in at the
same place re-typed the name. It now suggests the venues the person has
logged before — their own only (check-ins are self-only), most recently used
first, case-insensitive substring — from `GET /checkins/venues`, with the
typeahead in `venue_picker.js` on the shared picker module. Any name is still
accepted; the suggestions need the server, and offline the field works as
plain text. design.md §5 and flows.md record it.

### 4. Login rate-limiting — landed

Five misses inside a fifteen-minute window block the username — in-process
counters per normalized username (a restart clears them, which only loosens
the throttle), answered before any password work, identical for existing and
unknown usernames so nothing reveals which exist. There is no per-IP counter:
behind the documented TLS proxy every request carries the proxy's address, so
a per-IP limit would let anyone lock out the whole instance. flows.md records
the variant.

### 5. Change a drink's producer — landed

The edit form showed the producer and did not change it. It now carries the
producer — the same picker the creation form runs, pre-filled with the row's —
and the move re-runs the dedupe check against the target producer, so one
active drink per (producer, name) still holds. The payload carries the
producer on both the HTML and the API edit, and the offline edit op rides it
too: a typed-but-unpicked name resolves against the local catalog first.
design.md §5 and flows.md record it.

### 6. Always offer creation on the index pages — landed

The "add a drink" / "add a producer" links existed only in the empty state, so
a catalog with rows offered no way to add. Both indexes now carry the link
under the title, always; the empty state keeps its "No drinks yet." line
without repeating the link.

### 7. Rating as a slider — landed

The deferred decision, settled. The number field stays the field that posts —
empty = no rating, the whole story with JS disabled — and a slider beside it
fills it. A slider has no "none" state, so the field stays authoritative: the
slider ships hidden, appears only once its script runs, and is enhancement
only. design.md §5 and flows.md record it.

## Also on the shelf (not committed scope)

- Offline venue suggestions — the local catalog would need to carry venues (a
  snapshot schema bump); the server-side typeahead covers the need for now.
  Earmarked as the next batch after 0.5.0.
- Container-as-root — deliberate for a minimal single-container setup
  (Dockerfile + README), kept.
- The snapshot watermark on merges — there is no merge tool yet; design.md §9
  records what the M4 merge tool owes (a merge must move the watermark, or
  the offline catalog keeps replaced rows).

The milestone after this shelf is **M4 — Community** (design.md §9): follows,
the feed, the merge admin tool, and the Untappd import.

## 0.4.0 (shipped)

### 1. Remove the photo feature — landed

A booze-ranking app, not a social platform. Photos carry a lot of weight — the
`photos` table, Pillow + pillow-heif, the upload/serve machinery, the offline
photo queue — for a feature the product does not need.

**Decisions (confirmed):**

- Drop the `photos` table in a new Alembic revision (`0005`, the next free one).
  Safe: `checkins` has no foreign key pointing *at* `photos` — the reference runs
  the other way (`photos.checkin_id` → `checkins.id`).
- Remove `pillow-heif` from the runtime dependencies — only `app/photos.py`
  used it. Move `pillow` to dev-dependencies — only `tools/make_icons.py` (not
  in the wheel) and the test suite use it. The runtime image gets lighter.

**Scope:**

- Server: `app/photos.py`, the `Photo` model + `Checkin.photos`, photo handling
  in `app/checkins.py` / `app/routers/checkins.py` / `app/routers/api.py` /
  `app/main.py` (the `photos_dir` + the `"photos"` startup-table check), the
  check-in form's `photos` upload and `serve_photo`.
- Client: `outbox.js` (`uploadPhotos` / `settleCheckin`), `offline_sync.js`
  (`queueCheckin`'s photo collection).
- Templates: `checkin_new.html`'s file input, `photo_row.html`, photos in
  `checkin_detail.html` / `checkin_entry.html`.
- Tests: `test_photos.py`, the photo tests in `test_api.py` / `test_checkins.py`,
  the photo cases in `tests/js/outbox.test.js`.
- Contract docs, same commit: design.md (§1 goals, §2 stack, §3, §4 photos
  table, §5 endpoints, §6 outbox, §7 volume, §9 milestones), flows.md (photo
  lifecycle), README.md, AGENTS.md.

**Consequence for the CHANGELOG:** a device holding check-ins queued *with
photos* will sync those check-ins **without** the photos. The outbox never drops
the check-in itself — the bytes just have nowhere to go.

### 2. Producer selection → search — landed

The drink form's producer `<select>` renders every producer: unwieldy as the
catalog grows, and stale or empty offline. Replace it with a search.

**Approach:** mirror the check-in form's drink picker — a **local-first** picker
layered over the server search. The offline catalog already carries `producers` +
`producers_fts`; the catalog worker gains a `searchProducers` to sit beside its
existing `searchDrinks`. The no-JS fallback becomes a producer-**name** text
input the server resolves — and because producer names are deduped (one live
producer per normalized name), a name resolves to **at most one** producer, so
this path is simpler than the drink case (no ambiguity branch).

### 3. The 400 on offline producer creation — confirmed: a dev-environment artifact

**Symptom:** creating a producer offline sometimes answers a 400.

**Analysis (confirmed):** the only 400 `POST /producers/new` can emit is the CSRF
check, and that check cannot fail against a stable `THREEBEERS_SECRET_KEY` (the
token is a stateless HMAC verified against the current key). The dev run command
generated a **new key on every start**
(`THREEBEERS_SECRET_KEY=$(openssl rand -hex 32)`), and the service worker serves
a cached page carrying a now-stale token — so the form (or an offline-created
producer's flush) verifies against a key that did not issue it. A dev-environment
artifact, not a production bug (prod sets the key once).

**Experiment (2026-12-16):** with a fixed key, issue a token, restart with the
*same* key, reuse the token — form POST 303, API flush 200. Restart with a
*different* key, reuse it — both answer 400. A token issued by the current key
verifies fine. The mechanism is exactly the key rotation above.

**Resolution:** a docs matter — the dev run command (README, AGENTS.md) now
generates the key once (`data/dev-key`, gitignored) and reuses it; design.md §7
records that the key must stay stable across restarts. No code fix: none exists
that does not undercut the stateless-CSRF design, and production sets the key
once.

### 4. Custom tags on drinks — landed

Users tag drinks with their own descriptors — ciders "semisweet", wines "dry",
beers "hoppy" — so the catalog can be sliced by taste, not just by style.

**Shape (settled):**

- Data: a `tags` table (user-created names, deduped case-insensitively the way
  producers are) plus a `drink_tags` join — many-to-many. Tags attach to
  **drinks** only; producers and check-ins are not tagged. The catalog is
  shared — no per-user scoping — so tags follow the `Producer` shape: global,
  `name` + `name_norm`.
- Input: suggest **and** allow new — a typeahead over existing tags with free
  text; a typed name that matches nothing becomes a new tag, deduped
  case-insensitively on the server.
- Offline: the drink op extended to carry tags — no new op type. There is no
  drink-edit flow, so tags only ride the creation record, and the flush
  ordering already works. The worker's local catalog carries tags too, so
  suggestions work offline.
- Migration: `0006`, after the photo removal (`0005`).
- Contract docs, same commit: design.md §4 (tables), §5 (endpoints), §6
  (outbox ops), flows.md.

**Deferred:** filtering the catalog / timeline by tag — wanted, but not in the
first tags cut (see the shelf below).