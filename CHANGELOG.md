# Changelog

Release notes for threebeers, newest first.

## 0.5.0 (2026-12-18)

The catalog-you-shape release: drinks and producers get edited, the catalog
gets sliced by tag, and the check-in form gets a slider — behind a write
surface that got harder to guess.

**What you can do**

- Edit drinks and producers. The catalog was creation-only; the edit form
  opens pre-filled, a rename re-runs the dedupe check, and a drink can move
  to another producer — the check runs against the producer it is moving to.
  Edits propagate to other devices: the watermark moves and the changes delta
  carries them.
- Slice the catalog and timeline by tag. The 0.4.0 tags cut created, attached,
  and displayed; filtering was the missing piece. A name that matches no tag
  shows the empty list, not the full one.
- A tags page: every tag with its count of live drinks, most-used first.
- The check-in form suggests venues — the places you have logged before, your
  own only, most recent first. Any name is still accepted; the suggestions
  need the server, and offline the field works as plain text.
- The rating gets a slider beside the number field. The field stays the one
  that posts (empty = no rating); the slider appears only with JS.
- The Drinks and Producers indexes always offer creation — the link used to
  live only in the empty state.

**For operators**

- Migrations 0007 and 0008: `updated_at` on drinks and producers (the edit
  watermark), and unique indexes backing the catalog dedupe. Docker instances
  get them on startup; native instances run `alembic upgrade head`.
- Logins are throttled: five misses in a fifteen-minute window block a
  username — in-process counters, so a restart clears them, which only
  loosens the throttle. Every username misses alike, existing or not, so the
  answer reveals nothing about which exist. No new settings.
- The write surface is harder to guess: CSRF tokens stay bound to their
  session (and, for the anonymous forms, to their visitor), idempotent ids are
  scoped to their owner, numeric coercion catches overflow and refuses future
  timestamps, and blank API notes and venues store as null.

## 0.4.0 (2026-12-16)

The catalog release: drinks carry your own tags, the producer field gets a
search, and the photo feature is gone — a booze-ranking app, not a social
platform.

**What you can do**

- Tag drinks with your own descriptors — ciders "semisweet", wines "dry",
  beers "hoppy". The drink form's tag field suggests existing tags and lets
  you type a new one; names dedupe case-insensitively. Tags ride the drink
  creation offline, so they queue and sync like everything else. Filtering
  the catalog by tag is on the shelf.
- Pick a producer by search instead of a list that grew with the catalog.
  The picker runs against your device's copy of the catalog, so it works
  offline; without JS the field is a producer-name text input the server
  resolves.
- Photos are gone from check-ins. A device holding check-ins queued *with
  photos* syncs them **without** the photos — the check-in itself is never
  dropped; the bytes just have nowhere to go.
- The pickers survive an app update: they are precached with the shell, and
  a half-updated catalog now means no local rows, not a dead search.

**For operators**

- Migrations 0005 and 0006: the `photos` table is dropped, and `tags` +
  `drink_tags` land. Docker instances get them on startup; native instances
  run `alembic upgrade head`.
- The runtime no longer carries Pillow or pillow-heif — the image is
  lighter — and the `photos/` directory is no longer used.
- No new settings.

## 0.3.1 (2026-12-16)

Bugfixes and hardening from using the offline release: the catalog that
filled silently empty, check-in submits that died at the network, and a
tighter write surface.

**What you can do**

- The offline catalog actually fills and searches. Two defects left it empty
  on a first run — the usability probe rejected itself, and every named bind
  in the worker was missing the prefix token the SQLite build wants — so
  offline search found nothing and nothing reached the console. Both are
  fixed: the snapshot downloads and search works, online or not.
- Offline check-in submits stop dying at the network. Hitting Enter with no
  drink chosen used to let the raw POST reach the network and fail; the typed
  name now resolves against the local catalog — a unique match becomes the
  pick and queues, and anything else answers in the form with the server's
  own error.
- Nothing is dropped on the recovery path: a check-in that re-posts its
  drink now carries its photos through the retry, and the drink is posted
  once, not twice.
- The precache survives a write: the catalog worker and its OPFS proxy carry
  a query string and are recognised as precache entries, so they are no
  longer deleted from the shell cache after a form write — offline search
  keeps working until the next online load.
- The queued surface names what is waiting — "1 check-in and 1 drink are
  queued" — and a mangled rating sticks as an error instead of silently
  becoming "no rating".
- The check-in, drink, and producer forms no longer load 440K of SQLite they
  never use, and the picker no longer repeats the form's "create this drink"
  hint.

**For operators**

- The write surface is hardened: client-supplied ids are validated as UUIDs
  at every write (check-ins, photos, drinks, producers), photo reads are
  capped while reading so an oversized upload is refused before it is
  buffered, and `/api/changes` normalizes `since` — a "Z" suffix or another
  ISO 8601 shape no longer skips rows the watermark then advances past.
- No migrations and no new settings.

## 0.3.0 (2026-12-14)

The offline release (M3): the app keeps working without a connection. Drink
search, check-ins, deletes, and drink and producer creation queue up on your
device and sync when you reconnect.

**What you can do**

- Log drinks without a connection. The check-in form's drink search runs
  against a copy of the catalog kept on your device — it fills from the server
  the first time you are online — so picking a drink works offline. Submitting
  queues the check-in, photos and all; the timeline shows what is waiting
  ("1 drink is queued — it will sync when connected.").
- Delete check-ins offline; the delete queues the same way.
- Create drinks and producers offline. They join your device's catalog copy at
  once, searchable immediately, and sync on reconnect. The chain works offline
  too: create a producer, add its drink, log the check-in.
- Nothing is dropped: an item the server refuses stays in the queue with the
  reason shown, and is retried on the next sync.
- Know when you're offline: a plain bar at the top of every page while the
  connection is down, gone when it returns. Pages you've visited keep opening
  offline across app updates.

**For operators**

- No migrations and no new settings. The server now builds and serves the
  snapshot cache (`snapshot/` beside the database, on the existing data
  volume); the backups you already take cover it.
- The app shell now carries the offline stack, the catalog's SQLite worker
  (the OPFS database runs there — the main thread cannot host it), and the
  vendored SQLite-WASM build (3.55.0) with the async-OPFS proxy worker it
  needs. Installed clients pick it up automatically and purge older caches on
  activation.

## 0.2.1 (2026-12-14)

Fixes and quality-of-life from use: the search index, check-in links, the profile grid, producer
scores, and human-readable URLs.

**What you can do**

- Find drinks you already have. The search index now covers drinks that predated it, and partial
  names work — "mill" finds "Miller Lite". Before, some existing drinks were invisible to the
  picker: it offered to create a duplicate, or pressing Enter logged a check-in for a drink you
  thought didn't exist.
- Tap a check-in's timestamp — on the timeline, your profile, or a drink page — to open the
  check-in.
- The profile activity grid is one weekday row per week (wide and short) instead of a tall column
  that pushed the page down.
- Producer pages show the average rating across their drinks' check-ins.
- Pages address by name: `/drinks/miller-lite`, `/producers/miller-brewing`,
  `/producers/miller-brewing/miller-high-life`. Links you already have (`/drinks/{id}`) keep
  working; a drink name two producers share goes to search, where you pick.

**For operators**

- Migration 0004 rebuilds the search indexes on upgrade — derived objects, no data change. Docker
  instances get it on startup; native instances run `alembic upgrade head`.

## 0.2.0 (2026-12-12)

The first self-hostable release: the core drink-tracking loop (M1), plus Docker packaging and
PWA support (M2).

**What you can do**

- Keep a catalog: create drinks and producers with categories; duplicates are caught at creation.
- Check in a drink: rating in half steps (optional), a note, the venue, and multiple photos.
- See your timeline and profile — check-ins, unique drinks, an activity grid — and search drinks
  and producers with a category filter.
- Manage your account: display name, password change. Admins get a minimal admin area: user list,
  promote, password reset, account deletion.
- Install the app (PWA): manifest, icons, install prompt. A service worker caches the app shell
  and the pages you visit.

**For operators**

- Run with Docker: `docker compose up -d --build`. The container runs migrations on every start.
- Configure through `.env` (see `.env.example`): `THREEBEERS_SECRET_KEY` is required;
  `THREEBEERS_ADMIN_USER` bootstraps the first admin; `THREEBEERS_ALLOW_SIGNUP=0` closes signup.
  Behind a TLS-terminating reverse proxy, set `THREEBEERS_BASE_URL` to the public https URL — the
  README carries a Caddy example.
- Back up by copying the `threebeers-data` volume: the database, `photos/`, and the snapshot cache.