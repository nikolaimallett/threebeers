# Roadmap

Planned work beyond the current release. **0.3.1** is cut (the bugfix
release); the items below are the **0.4.0** scope.

## 0.4.0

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

## Also on the shelf (not committed scope)

Deferred, available whenever: editing a drink or a producer — the catalog
only supports creation today; filtering the catalog / timeline by drink tag
(wanted; the first tags cut only creates, attaches, and displays); a dedicated
tags page (the drink form is the only management surface until then);
suggesting existing locations for a check-in's venue — search-like
suggestions with free text for a new one, so a new location needs no full
add-a-location page. From the
0.3.1 review: the double `get_session` per request, the `checkin_entries` N+1,
the picker's DOMParser merge, splitting `offline_sync.js`; plus the
out-of-scope notes (login rate-limiting, snapshot watermark not moving on
merges, container-as-root).