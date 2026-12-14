# Changelog

Release notes for threebeers, newest first.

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