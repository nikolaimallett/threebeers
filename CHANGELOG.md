# Changelog

Release notes for threebeers, newest first.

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