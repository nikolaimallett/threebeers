# Roadmap

Planned work beyond the current release. **0.3.1** is the bugfix release (code
complete, release cut held); the items below are scoped for **0.4.0**.

## 0.4.0

### 1. Remove the photo feature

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

### 2. Producer selection → search

The drink form's producer `<select>` renders every producer: unwieldy as the
catalog grows, and stale or empty offline. Replace it with a search.

**Approach:** mirror the check-in form's drink picker — a **local-first** picker
layered over the server search. The offline catalog already carries `producers` +
`producers_fts`; the catalog worker gains a `searchProducers` to sit beside its
existing `searchDrinks`. The no-JS fallback becomes a producer-**name** text
input the server resolves — and because producer names are deduped (one live
producer per normalized name), a name resolves to **at most one** producer, so
this path is simpler than the drink case (no ambiguity branch).

### 3. The 400 on offline producer creation — open, unconfirmed

**Symptom:** creating a producer offline sometimes answers a 400.

**Analysis:** the only 400 `POST /producers/new` can emit is the CSRF check, and
that check cannot fail against a stable `THREEBEERS_SECRET_KEY` (the token is a
stateless HMAC verified against the current key). Leading hypothesis: the
documented dev run command generates a **new key on every start**
(`THREEBEERS_SECRET_KEY=$(openssl rand -hex 32)`), and the service worker serves
a cached page carrying a now-stale token — so the form (or an offline-created
producer's flush) verifies against a key that did not issue it. That would make
this a dev-environment artifact, not a production bug (prod sets the key once).

**To confirm or kill it:** run once with a *fixed* `THREEBEERS_SECRET_KEY`,
restart, and retry the offline producer create. No 400 → it was key rotation (an
operational / docs matter — there is no clean code fix that does not undercut the
stateless-CSRF design). Still 400s → reproduce and dig deeper.

### 4. Custom tags on drinks

Users tag drinks with their own descriptors — ciders "semisweet", wines "dry",
beers "hoppy" — so the catalog can be sliced by taste, not just by style.

**Shape (forks to settle when picked up):**

- Data: a `tags` table (user-created names, deduped case-insensitively the way
  producers are) plus a `drink_tags` join — many-to-many. Tags attach to
  **drinks** for now; producers and check-ins are not tagged.
- Management: tags are created from the drink form — free text with a
  typeahead over existing tags — and attached/detached there. A dedicated tags
  page can come later.
- Offline: tag changes ride the outbox like every other write — either a new op
  type or the drink op extended to carry tags. The worker's local catalog
  carries tags too, so suggestions work offline.
- Migration: a new Alembic revision — `0006` if it lands after the photo
  removal (`0005`).
- Contract docs, same commit: design.md §4 (tables), §5 (endpoints), §6
  (outbox ops), flows.md.

**Open questions:**

- Drinks only, or producers too?
- Suggestions over existing tags, free-form only, or both (suggest + allow
  new)?
- Filtering the catalog / timeline by tag in the first cut, or later?

## Also on the shelf (not committed scope)

Deferred from the 0.3.1 review, available whenever: the double `get_session` per
request, the `checkin_entries` N+1, the picker's DOMParser merge, splitting
`offline_sync.js`; plus the out-of-scope notes (login rate-limiting, snapshot
watermark not moving on merges, container-as-root).