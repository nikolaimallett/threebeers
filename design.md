# Design: threebeers

A self-hostable, open alternative to Untappd. Server-rendered web app, installable as a PWA,
deployed as a single Docker container. Offline tolerant: drink lookup and check-in logging must work
without connectivity to the server.

## 1. Goals and non-goals

### Goals

- Users track what they drink across categories: beer, cider, wine, mead, spirits, and craft pop:
  search a catalog, add drinks, log check-ins with rating, note, venue.
- Self-hosters run one Docker container; backups = copying a volume.
- Works as an installable PWA on iOS and Android.
- Lookup and check-in logging work with no server connectivity.
- Multi-user: shared catalog, personal timelines, friends' activity feed.
- Buildable incrementally by AI coding agents with minimal boilerplate.

### Non-goals (for v1)

- No native mobile apps.
- No federation/multi-instance sync (single source of truth per instance).
- No geo/maps features, no venue database beyond free-text venue names.
- No importers except Untappd export (nice-to-have, later).
- No monetization, no public multi-tenant hosting.

## 2. Stack (decided — do not substitute)

### Server

- Python 3.12+, FastAPI, Jinja2 templates, served by uvicorn.
- SQLite as the database via SQLAlchemy 2.x (ORM) + Alembic (migrations). No Postgres. One container,
  one volume, one file.
- Auth: session cookies, argon2 password hashing (`argon2-cffi`). No OAuth in v1. Sessions are stored
  server-side in a `sessions` table (§4). All state-changing requests are CSRF-protected (§10).
- HTML interactions: HTMX for partial page updates, Alpine.js for local UI state. No JS bundler, no
  npm, no TypeScript. Static JS files only, served from `app/static/`.

### Client

- SQLite-WASM (official sqlite.org wasm build, vendored) for the offline catalog and search (FTS5).
  Pinned to **3.55.0** in `app/static/vendor/sqlite/` — `sqlite3.js`, `sqlite3.wasm`, and
  `sqlite3-opfs-async-proxy.js`, the async-OPFS proxy the build spawns as a nested worker (the build's
  FTS5 is compiled in; the snapshot builder skips the FTS tables and search falls back to LIKE only if a
  future build lacks it). Its OPFS VFS refuses to install on the main thread and blocks on
  `Atomics.wait()`, which a browser allows only on a cross-origin-isolated page — so the engine runs in
  a dedicated Web Worker (`app/static/js/offline/catalog.worker.js`), and every response carries
  COOP/COEP headers (the worker inherits them) — see §6.
- Vanilla JS otherwise: service worker, offline outbox, snapshot handling, HTMX/Alpine glue. Keep
  custom JS files small and single purpose. IndexedDB access uses `idb` (a tiny vendored wrapper) —
  recorded here so it's a dependency decision, not a surprise.
- Barcode scanning (M5) will need a vendored JS library (the native `BarcodeDetector` API is not
  reliably available on iOS Safari). Recorded here so it's a decision, not a surprise.

### Hard rules for agents

- No SSR frameworks on the client. No React/Svelte/Vue.
- Every page must work with JavaScript disabled except the offline features (check-in form posts
  normally; it just fails visibly when offline).
- Do not add dependencies without updating this doc's stack section.

## 3. Architecture overview

- FastAPI serves HTML (Jinja2) for all pages and a small JSON API under `/api/` for the PWA's
  offline/sync features.
- The service worker (`app/static/sw.js`) precaches the app shell and uses stale-while-revalidate for
  navigations, so recently visited pages open offline.
- Three pieces of state live client-side:
  1. `catalog.db`: a SQLite database (built server-side, downloaded via the snapshot API) containing
     the drink catalog with FTS5 search indexes, queried through SQLite-WASM running in a Web
     Worker in the browser.
  2. `outbox`: check-ins and deletes queued while offline, in IndexedDB.
  3. `meta`: snapshot watermark and sync state, in IndexedDB.
- The server is the source of truth. The client never resolves conflicts; append-only events with
  client-generated IDs make conflicts nearly impossible (see §6).

## 4. Data model

IDs: `TEXT` primary keys, client-generated UUIDv7 (or ULID) for user-created rows so offline creation
needs no server round-trip. Server-generated rows use the same scheme. Timestamps: UTC ISO 8601 TEXT.
Categories: `beer`, `cider`, `wine`, `mead`, `spirits`, `pop` (stored as TEXT, validated in
application code against this list; adding a category is a code change, not a migration).

```sql
users (
  id TEXT PRIMARY KEY,
  username TEXT NOT NULL UNIQUE,        -- 3-32 chars [a-z0-9_], stored lowercased
  password_hash TEXT NOT NULL,          -- argon2id
  display_name TEXT,                    -- optional at signup, editable
  is_admin INTEGER NOT NULL DEFAULT 0,  -- M1; bootstrapped by THREEBEERS_ADMIN_USER (§7)
  created_at TEXT NOT NULL
)

sessions (                              -- M1; server-side sessions
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL              -- 30-day sliding window; expired rows cleaned lazily
)

producers (                             -- brewery, winery, distillery, meadery, cidery, popmaker
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  name_norm TEXT NOT NULL,              -- lowercased, punctuation-stripped
  kind TEXT NOT NULL,                   -- brewery|cidery|winery|meadery|distillery|popmaker|other
  location TEXT,
  notes TEXT,
  created_by TEXT NOT NULL,              -- no FK on purpose: catalog rows survive
                                         -- account deletion (the id dangles; §5)
  created_at TEXT NOT NULL,
  updated_at TEXT,                       -- stamped on create, bumped on edit;
                                         -- the watermark + changes delta read it
  merged_into TEXT REFERENCES producers(id),
  -- M5 provenance (additive; deferrable without rewriting the model):
  barcode TEXT,
  source TEXT,
  external_id TEXT
)
-- Uniqueness intent: one live producer per name_norm, deduped
-- case-insensitively in application code — the same intent drinks carry —
-- backed by a partial unique index (WHERE merged_into IS NULL) so merging
-- stays possible.

drinks (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  name_norm TEXT NOT NULL,
  producer_id TEXT NOT NULL REFERENCES producers(id),
  category TEXT NOT NULL,               -- see categories above
  style TEXT,                           -- free text
  abv REAL,
  vintage INTEGER,                      -- wine/mead: year, nullable
  details TEXT,                         -- JSON: category-specific extras (e.g. {"barrel": "..."});
                                        -- free-form, not queried. Keep for non-identifying extras
                                        -- only so M5 provenance columns stay clean.
  notes TEXT,
  created_by TEXT NOT NULL,              -- no FK on purpose: catalog rows survive
                                         -- account deletion (the id dangles; §5)
  created_at TEXT NOT NULL,
  updated_at TEXT,                       -- stamped on create, bumped on edit;
                                         -- the watermark + changes delta read it
  merged_into TEXT REFERENCES drinks(id),
  active INTEGER NOT NULL DEFAULT 1,    -- 0 = hidden/merged
  -- M5 provenance (additive):
  barcode TEXT,
  source TEXT,
  external_id TEXT
)
-- Uniqueness intent: one active drink per (producer_id, name_norm).
-- Enforced in application code with a dedupe check on create, backed by a
-- partial unique index (WHERE active = 1) so a race between two concurrent
-- creates cannot land a duplicate — merged and inactive rows stay out of the
-- index, so merging stays possible. The dedupe check is centralized in ONE
-- routine that create/merge/sync/import all call, so a barcode criterion can
-- be added later (M5) as a one-place change.

checkins (
  id TEXT PRIMARY KEY,                  -- client-generated UUIDv7
  user_id TEXT NOT NULL,                 -- no FK on purpose: deleting an account
                                         -- keeps checkins; the id dangles and
                                         -- renders as a "deleted user" (§5)
  drink_id TEXT NOT NULL REFERENCES drinks(id),
  rating INTEGER CHECK (rating BETWEEN 0 AND 10),
                                        -- half-steps: stored int is 2x the displayed rating
                                        -- (7 == 3.5). API and UI use 0..5 floats in 0.5
                                        -- increments. 0 is the valid floor; NULL = no rating.
  note TEXT,
  venue TEXT,                           -- free text
  created_at TEXT NOT NULL,             -- when the user drank it
  logged_at TEXT NOT NULL,              -- when the row was created
  deleted INTEGER NOT NULL DEFAULT 0,   -- tombstone; rows are never hard-deleted or edited
  imported_from TEXT,                   -- M4: source-system marker for the imported badge ('untappd')
  source_checkin_id TEXT                -- M4: source system's check-in id (e.g. Untappd checkin_id),
                                        -- the idempotent-import dedupe key; NULL unless imported
)

tags (
  id TEXT PRIMARY KEY,                  -- client-generated UUIDv7
  name TEXT NOT NULL,
  name_norm TEXT NOT NULL,              -- lowercased, punctuation-stripped
  created_by TEXT NOT NULL,             -- no FK on purpose: catalog rows survive
                                        -- account deletion (the id dangles; §5)
  created_at TEXT NOT NULL
)
-- Uniqueness intent: one tag per name_norm, deduped case-insensitively in
-- application code and backed by a unique index — the same intent producers
-- carry. Tags attach to drinks only; producers and check-ins are not tagged.
-- The catalog is shared, so tags are global, not per-user.

drink_tags (
  drink_id TEXT NOT NULL REFERENCES drinks(id),
  tag_id TEXT NOT NULL REFERENCES tags(id),
  PRIMARY KEY (drink_id, tag_id)
)

follows (
  follower_id TEXT NOT NULL REFERENCES users(id),
  followee_id TEXT NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL,
  PRIMARY KEY (follower_id, followee_id)
)
```

### Merge semantics

- Merging drink A into B: set `A.merged_into = B.id`, `A.active = 0`. Check-ins keep pointing at A;
  every read resolves through `merged_into` chains (single-hop is enough for v1; the merge tool must
  refuse to merge into a drink that is itself merged).
- Same for producers.
- The merge tool is an admin page: find duplicates by normalized name + producer, pick survivor,
  confirm. It is limited to **detected duplicates** (same normalized name), surfaced as an
  auto-listed worklist.

## 5. Server API

### HTML routes (Jinja2)

Split by the privacy stance (§ flows.md): **the catalog is public; everything about people requires an
account.**

**Public (no login required):**

- `GET /drinks`, `GET /drinks/{ref}`, `GET /producers`, `GET /producers/{ref}` — catalog pages.
  `{ref}` is the row id or the name slug ("miller-high-life"); an ambiguous drink slug — two
  producers, one drink name — redirects to the search page. `GET /producers/{slug}/{drink-slug}`
  is a drink under its producer, same page. `GET /drinks?tag=` narrows the list to drinks
  carrying the tag; a name that matches no tag shows the empty list, not the full one.
- `GET /search?q=&category=&tag=` — server-side search (FTS5 over drinks/producers with a normalized-
  substring LIKE fallback; HTMX partial results); returns drinks + producers. Each typed FTS token
  is a prefix query ("mill" finds "Miller Lite"), so partial names work. The category filter
  applies to drinks only (producers have no category); the tag filter narrows the drink results to
  drinks carrying the tag — drinks only too, and a name that matches no tag narrows them to
  nothing, where an unknown category is ignored. The FTS5 indexes (`drinks_fts`,
  `producers_fts`) are derived objects kept in sync by triggers and rebuildable from the core
  tables; the migration skips them when the SQLite build lacks FTS5, and search then runs on the
  LIKE fallback. Results are capped at 100 per section.
- `GET /checkins/pick?q=` — drink-picker results for the check-in form: the same search engine,
  drinks only, as JSON (capped at 10), plus the drink-creation handoff URL when nothing matched.
  The picker merges the local and server rows itself, local winning on id (design.md §6).
- `GET /producers/pick?q=` — producer-picker results for the drink form: the same search engine,
  producers only, as JSON (capped at 10); the picker merges the rows itself, local winning on id.
- `GET /tags/pick?q=` — tag suggestions for the drink form's tags field: existing tags whose
  names contain the query, as JSON (capped at 10); the picker merges the rows itself, one entry
  per name.
- `GET /tags` — the tags page: every tag with its count of live drinks, most-used first; each tag
  links to the tag-filtered drinks index.
- `GET /manifest.webmanifest` — the PWA manifest (§8), served from the root so its install
  scope stays `/` (the manifest file itself lives in `app/static/`).

**Session-authenticated:**

- `GET /` — timeline; `?tag=` narrows it to check-ins whose drink carries the tag (a name that
  matches no tag shows the empty feed). M1: self-only; M4: widened to followed users + self.
- `GET /u/{username}` — profile with check-in history (login required).
- `GET /checkins/{id}` — check-in detail (M1).
- `POST /checkins/{id}/delete` — soft delete (tombstone), owner only (M1).
- `GET /signup`, `POST /signup`, `GET /login`, `POST /login`, `POST /logout` — auth.
- `GET /settings` — account settings (M1): edit display name, change password
  (`POST /settings/profile`, `POST /settings/password`).
- `GET /checkins/new` — check-in form (M1): drink picker with JS, plain text
  input without; the rating is a number field, with a slider that fills it
  appearing beside it when JS is on; `POST /checkins/new` submits it (HTML;
  works with JS disabled). The PWA's offline batch path is `POST /api/checkins`.
- `GET /checkins/venues?q=` — venue suggestions for the check-in form: the
  requester's own past venues containing the query, most recently used first,
  as JSON (capped at 20). Check-ins are self-only, so the list never carries
  another user's venues; anonymous is `401`. A venue is free text, not a row —
  the list suggests, the field still accepts any name.
- `GET /producers/new`, `GET /drinks/new` — creation form pages (M1).
- `POST /drinks/new`, `POST /producers/new` — create drink / producer.
- `GET /drinks/{id}/edit`, `GET /producers/{id}/edit` — edit form pages, pre-filled with the
  row's values. The drink's producer is editable — the form carries it, pre-filled with the
  row's.
- `POST /drinks/{id}/edit`, `POST /producers/{id}/edit` — apply the edit. A rename re-runs the
  dedupe check excluding the row itself; moving a drink re-runs it scoped to the target producer
  (one active drink per producer + name); a merged row is refused (`409`).
- `POST /u/{username}/follow`, `POST /u/{username}/unfollow` — follow / unfollow (M4); follower and
  following lists are login-only.
- `GET /import/untappd`, `POST /import/untappd` — Untappd import (M4): instructions + upload, then a
  preview / confirm step.

**Admin-only:**

- `GET /admin` — user list (M1).
- `POST /admin/users/{id}/password` — reset a user's password (M1).
- `GET /admin/users/{id}/delete` — account-deletion confirmation page (M1).
- `POST /admin/users/{id}/delete` — delete a user's account (M1). Removes the `users` and `sessions`
  rows; their check-ins are kept and render under a "deleted user" placeholder (no profile link).
- `POST /admin/users/{id}/promote` — grant admin to a user (M1).
- `GET /admin/merge`, `POST /admin/merge` — merge admin tool (M4): worklist + confirm.

### JSON API (used by the PWA offline features; same session auth)

Every endpoint requires a logged-in session and answers JSON `401` otherwise. State-changing
endpoints also verify a CSRF token carried in an `X-CSRF-Token` header — the client reads the token
the page already renders and echoes it back; missing or invalid is `400`. All writes are idempotent
on client-generated ids: re-posting an id you own is an accepted no-op, so a flush that retries
after a dropped connection never duplicates. An id owned by someone else is refused instead —
accepting it would settle the poster's record as sent while nothing of theirs is stored
(check-ins report it per item; drink/producer creates answer `409`).

- `GET /api/snapshot` — full catalog snapshot as a prebuilt SQLite database file, generated on demand
  and cached to the volume (`snapshot/catalog.db`). Schema: `drinks`, `producers`, `tags`, and
  `drink_tags` tables with live rows only — merged rows are excluded and any reference to one
  resolves to the surviving row (drinks: `active = 1`; producers have no `active` column, so live =
  `merged_into IS NULL`; tags have neither, so every row is live; `drink_tags` ships only for live
  drinks) — plus FTS5
  virtual tables over (drink name, producer name, style) and (producer name), and a `meta` table. The
  FTS tables are omitted when this SQLite build lacks FTS5 and the client falls back to the LIKE
  search. Served with `ETag` (the file's watermark); `If-None-Match` returns `304`. The ETag may
  trail the database's newest `created_at`/`updated_at` — a `304` means the file has not moved, and
  the client closes the gap with `/api/changes`. The file is rebuilt when it is missing or
  unreadable, when it carries an older schema version (an old-schema file never `304`s, so the
  client always lands on the new shape), or on a request without `If-None-Match` — a full download
  always gets the current catalog. Target < 10 MB gzipped for 100k drinks.
- `GET /api/changes?since=<iso8601>` — JSON delta of rows created or edited since `since`:
  `{ "watermark": ..., "drinks": [...], "producers": [...] }`, each entry carrying an
  `op: "upsert"`. An edit stamps `updated_at`, so it rides the delta too; drink entries carry
  `tags` (a list of `{id, name}`) so a tag edit propagates as well. The client applies these to
  its local SQLite copy (upserts by id). Only live rows ride the delta — merged and hidden rows
  stay out, the same rule the snapshot carries, so a delta never resurrects a replaced row. The
  `merged`/`tombstone` ops arrive with the M4 merge tool; only `upsert` is reachable today.
  `since` is required — missing or not ISO 8601 is `400`.
- `POST /api/checkins` — accepts a batch:
  `{ "checkins": [ {id, drink_id, rating, note, venue, created_at} ] }`. `rating` is
  a 0–5 float in 0.5 increments; the server stores it doubled as an integer half-step. `created_at`
  is optional (defaults to now); a timestamp more than five minutes in the future is refused — it
  is the device's clock at logging time, and a wrong-year clock must not stick rows at the top of
  the timeline. Response:
  `{ "accepted": [ids], "rejected": [ {id, error} ] }` — each item is validated on its own, so a bad
  item never blocks a good one.
- `POST /api/drinks`, `POST /api/producers` — same idempotent contract as check-ins (client-generated
  ids), and the same optional `created_at` with its future bound; used when offline-created rows
  flush. A drink body may carry `tags`: a list of names,
  resolved to tag rows on create — a name that matches nothing becomes a new tag, deduped
  case-insensitively. A name that duplicates an existing row under a different id is refused
  (`422`); the client surfaces the item as stuck rather than dropping it.
- `POST /api/drinks/{id}`, `POST /api/producers/{id}` — apply an edit flushed from the outbox
  (design.md §6): the row is addressed by its id, and re-posting the same edit lands the same row.
  A rename re-runs the dedupe check excluding that row; a drink edit may carry `producer_id`,
  moving the row — the dedupe check then runs against the target producer; a merged row is
  refused (`409`); a missing row is `404`.
- `DELETE /api/checkins/{id}` — soft delete (sets tombstone), also queued in the outbox when offline;
  represented in batches as `{id, deleted: true}`. Owner-only; idempotent.
- `GET /api/barcode/{code}` — M5: server-side proxy that queries the external source, caches, and
  returns the result. Cleaner than client-side (CORS, rate limits, key hygiene). Sends only the
  barcode string off-instance — no user-identifying data.

### Sync rules

- The client outbox flushes oldest-first; a rejected item (e.g., `drink_id` unknown to the server
  because that drink was created offline too) is resolved in this order: (1) drink exists → accept;
  (2) drink was created offline by this user → client re-posts the drink first, then the check-in;
  (3) still failing → mark the item `stuck` and surface it in the UI rather than dropping it.
- Server never mutates client-generated ids.

## 6. Offline contract (the important part)

### Service worker (`sw.js`)

- Precache: app shell (HTML pages are dynamic, so precache only static assets, manifest, icons, the
  vendored SQLite-WASM binary, and a small `offline.html` fallback).
- Navigations: stale-while-revalidate — serve cached copy if present, always revalidate in background.
  This gives "recently visited pages open offline" for free.
- A version bump moves the visited pages into the new cache before older caches are deleted — only
  the precache is versioned — so the guarantee above holds across releases.
- A successful form submission clears the cached navigations before its redirect is answered, so the
  page you land on is never the pre-write copy.
- A cached navigation is dropped when its background revalidation comes back bounced to login, so a
  logged-out browser stops serving the previous session's pages.
- Never cache: `/api/*` POSTs, the login and signup pages. The snapshot GET may be cached by the SW
  opportunistically, but the app must not depend on it.

### Client storage (IndexedDB via the `idb` library; SQLite-WASM uses its own OPFS-backed database
file, not IndexedDB)

- `catalog.db` — SQLite-WASM database in OPFS: `drinks`, `producers`, `tags`, `drink_tags`, FTS5
  index. The OPFS VFS
  refuses to install on the main thread, so the engine runs in a dedicated Web Worker
  (`catalog.worker.js`); the main-thread `catalog.js` orchestrates the refresh and proxies every
  SQLite operation over postMessage (search/inserts are asynchronous, `isReady()` is not). The VFS
  runs its async side in a second, nested worker (the vendored `sqlite3-opfs-async-proxy.js`):
  `catalog.js` spawns its worker with `?sqlite3.dir=` so the build locates the proxy beside itself,
  and the precache holds both URLs with their queries — cache keys carry the query string. Search =
  FTS5 queries against the local copy, with a category filter. The snapshot holds live rows only, so
  its tables carry no active/merged or normalized-name columns; the LIKE fallback (used only if FTS
  fails to initialize) is therefore a plain case-insensitive substring of the name.
- `outbox` — queued check-ins, deletes, offline-created drinks/producers, and edits to them:
  `{ id, op: 'checkin'|'delete'|'drink'|'producer'|'drink_update'|'producer_update', payload, created_at, status: 'pending'|'sent'|'stuck', last_error }`
  (IndexedDB). An offline-created drink or producer flushes through `POST /api/drinks` /
  `POST /api/producers` on its client-generated id before any check-in that points at it. An edit
  flushes through `POST /api/drinks/{id}` / `POST /api/producers/{id}`, and the queue is walked
  oldest-first, so a create always lands before an edit of it. A drink's payload may carry `tags`
  (names); the server resolves them on flush — the creation record and the edit record both carry
  them.
- `meta` — snapshot watermark + ETag (IndexedDB).

### Client behavior

- On load and on `online` event and on `visibilitychange`: if outbox has pending items, flush.
- Check-in form: if `navigator.onLine` is false or the POST fails, write to outbox and show "queued —
  will sync when connected". Never silently drop input.
- Search bar on the check-in flow searches the local catalog (FTS5) first, then (if online) the
  server; results merge, local wins on id.
- **Offline-created drinks/producers are inserted into the local catalog on creation** so they are
  searchable offline right away (not just after a round-trip); the queued record is saved first and
  the insert is best-effort. The later sync reconciles by the same client-generated id (an upsert,
  no conflict).
- Snapshot refresh: on app load when online, `GET /api/snapshot` with `If-None-Match`; on 304, then
  `GET /api/changes?since=<watermark>` and apply deltas to the local DB. On first run, on corruption,
  or when the stored watermark is empty (an empty-catalog snapshot cannot feed the delta): full
  snapshot download. Re-download the full snapshot only on integrity failure, not on every
  mismatch.
- Storage: request persistence via `navigator.storage.persist()` after first install (OPFS files are
  not subject to the 7-day eviction rule for installed PWAs; this protects the non-installed case).

### iOS specifics

- PWA must be installed to Home Screen for reliable storage; show a one-time install hint on iOS (no
  `beforeinstallprompt` there).
- Use the single-threaded SQLite-WASM build. Its OPFS VFS refuses the main thread outright and
  still blocks on `Atomics.wait()`, which a browser allows only on a cross-origin-isolated page
  (a dedicated worker inherits the page's isolation), so every response carries
  `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Embedder-Policy: require-corp`. Every
  resource the app loads is same-origin, so `require-corp` blocks nothing.
- No Background Sync API reliance; the flush-on-open pattern above is the mechanism.

## 7. Deployment

Single Dockerfile (python:3.12-slim base):

- Install deps, copy app, run Alembic migrations on container start (`alembic upgrade head` before
  uvicorn), serve with uvicorn.
- Volume mount: `/data` containing `threebeers.db` and `snapshot/` (generated snapshot cache).
- Config via env:
  - `THREEBEERS_SECRET_KEY` — signing key for session cookies and CSRF tokens. CSRF tokens are
    stateless HMAC-SHA256 signatures over the binding and a random nonce, rendered as hidden form
    fields and verified on every state-changing request. Each token is bound to the session that
    asked for it — the anonymous login and signup forms are bound to a per-visitor random cookie
    (`threebeers_csrf`, set when the form renders) instead of to nothing: a token harvested under
    one login does not verify on another, and one harvested from an anonymous form cannot force a
    login or signup on another visitor. Keep the key stable across restarts: rotating it invalidates
    every outstanding token, including the ones in pages the client has cached — writes from those
    pages answer 400 until the pages are refreshed.
  - `THREEBEERS_DB_PATH` (optional) — SQLite file path; defaults to `./data/threebeers.db` (the Docker
    compose file sets `/data/threebeers.db`).
  - `THREEBEERS_ADMIN_USER` (optional) — bootstraps the first admin by setting `is_admin`: on
    startup an existing user with that username is made admin, and a signup with that username is
    admin from the start. Additive and idempotent — it never demotes. While signup is open the name
    is first-come-first-served: whoever signs up with it first becomes admin, so claim it before
    opening signup, or close signup until you have. The server warns at startup while the name is
    unclaimed and signup is open.
  - `THREEBEERS_BASE_URL` — the instance's public base URL, used to build absolute links
    and to decide the session cookie `Secure` flag. Instances behind a TLS-terminating
    reverse proxy (Caddy, NGINX) must set it to the public https URL: the proxy forwards
    plain HTTP to the app, but the browser sees HTTPS, so the flag works — the app cannot
    infer the public scheme on its own. Unset → a startup warning; plain-HTTP local
    development needs nothing.
  - `THREEBEERS_ALLOW_SIGNUP` (optional) — signup is open by default; set this only to close signup.
- The snapshot is rebuilt lazily when stale — its watermark (the newest catalog `created_at` it
  contains) trails the database's, or it carries an older schema version — or on request when
  missing or unreadable; building it is a plain
  SQL export, no background workers needed.

docker-compose.yml: one service (the app), one named volume (`threebeers-data`, fixed name), published
on localhost only. TLS termination is left to the operator: the README carries a Caddy example instead
of a compose service. The container runs as root — deliberate for a minimal single-container setup.
Backups: copy `/data`. Do not add a database server.

## 8. PWA requirements

- `manifest.webmanifest`: name "threebeers", icons (192/512, maskable), `display: standalone`,
  `start_url: /`, theme color. Icons are generated by `tools/make_icons.py` (flat, single
  accent; the 512 icon doubles as the maskable icon).
- Installable and functional on iOS Safari 17+ and Android Chrome.
- Lighthouse PWA installability: passing.

## 9. Milestones

**M1 — Core loop (online only)**
signup/login (server-side `sessions` table, open signup) · account settings (display name, change
password) · admin password reset + account deletion + promote (minimal admin area: user list) · create
producer/drink with category (dedupe check centralized in one routine, so a barcode criterion can be
added later) · check-in with half-step rating/note/venue (rating optional, floor 0, number-only
display) · timeline (self-only) · user profile (check-ins + unique drinks count +
server-rendered activity grid) · server-side search with category filter (returns drinks + producers).

**M2 — Docker + PWA**
Dockerfile · compose · manifest · service-worker shell caching · install prompt.

**M3 — Offline**
snapshot generation + download · SQLite-WASM local catalog + FTS5 search · changes/delta application ·
outbox + flush · stuck-item UI · offline-created drinks/producers inserted into the local catalog on
creation (sync reconciles by id).

**M4 — Community**
follows (online-only; follower/following lists login-only) · feed (widen timeline to followed users +
self) · merge admin tool (auto-listed worklist, detected duplicates only) · Untappd import (JSON +
CSV).

> The merge tool owes the snapshot its watermark: a merge sets `merged_into`
> and touches no timestamp, while the watermark reads `created_at`/`updated_at`
> — unless the merge stamps one (or the watermark query accounts for merged
> rows), the snapshot is not rebuilt and the offline catalog keeps the replaced
> row until some other write moves the watermark. The delta owes the matching
> `merged` op that takes the row back out of the local copy; only `upsert` is
> reachable today (§5).

**M5 — Barcode + external sources**
barcode scanning (vendored JS lib) · external-source proxy (Open Food Facts / TTB COLA / OpenBeerDB —
to be evaluated) · provenance fields on drinks/producers (`barcode`, `source`, `external_id`) ·
barcode dedupe criterion · scan → pull in drink → rate flow.

**Cross-cutting — releases**

Cutting a release is one commit:

1. Bump the version in `pyproject.toml`.
2. Write the `CHANGELOG.md` entry — newest first, hand-written and plain: what a user can notice,
   plus anything an operator must do (env vars, migrations, data). A release bundles the milestones
   it ships (0.2.0 is M1 + M2); a patch release lists the fixes.
3. Bump the `VERSION` in `sw.js` when the app shell changed — sw.js's own rule.

> Standing rule: each milestone ends in a working, committed state with tests passing.

## 10. Conventions for coding agents

- Read this doc before changing anything in §4, §5, or §6; those are the contract. Changing them
  requires updating the doc in the same commit.
- Python: type hints everywhere, ruff for lint/format, pytest for tests. Every API endpoint gets a
  test; outbox/sync logic gets tests for the offline cases (re-post, stuck, tombstone) explicitly.
  Rating half-step conversion (API float <-> stored int) gets boundary tests.
- CSRF: all state-changing requests (form POSTs and API writes) are CSRF-protected. Not optional with
  session-cookie auth.
- Templates: Jinja2 components in `app/templates/partials/`, HTMX partials suffixed `_partial.html`.
- Keep the dependency list short. Every new dependency is a decision, not a default. The vendored
  SQLite-WASM binary is the one exception; pin its version in the repo and note it here when bumped.
- Migrations: one Alembic revision per schema change, never edit a pushed migration.
- Release notes: `CHANGELOG.md` gets an entry in the commit that cuts each release; hand-written
  and plain — what changed, what an operator must do.
- Do not introduce: npm, bundlers, CSS frameworks with build steps (plain CSS or a single vendored
  file), ORM-free SQL outside Alembic and the snapshot builder, background task queues (nothing in v1
  needs one).