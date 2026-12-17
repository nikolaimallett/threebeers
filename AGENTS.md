# AGENTS.md

## Project Overview

threebeers is a self-hostable app for keeping track of the drinks you drink. A
person keeps a catalog of drinks and producers, logs check-ins (an optional
half-step rating, note, and venue), and sees a timeline and profile.
It is server-rendered — FastAPI + Jinja2 over SQLite (SQLAlchemy + Alembic) —
and ships as a PWA that keeps working offline: a local SQLite-WASM catalog with
FTS5 search, an outbox that queues check-ins / deletes / offline-created rows,
and a service worker that caches the app shell. The target user is a single
self-hosting drink enthusiast at personal scale. The client is vanilla JS — no
framework, no bundler.

## Critical Rules

These cause crashes, data loss, or security failures if violated:

- `THREEBEERS_SECRET_KEY` signs session cookies. It is required and must never
  be a default or a leaked value; a weak/known key means forged sessions.
- The offline outbox never silently drops a queued item. A check-in, delete, or
  creation that cannot flush stays queued with the reason shown (design.md §6).
  Dropping one is data loss.
- Every state-changing request — form POST and `/api/` write — is
  CSRF-protected under session-cookie auth. A write route without it is a hole.
- The catalog's SQLite engine runs in a dedicated Web Worker; the OPFS VFS
  refuses the main thread. Moving SQLite operations to the main thread breaks
  the catalog.
- Never edit a pushed Alembic migration; one revision per schema change. Editing
  a migration a deployed instance has run corrupts its schema.

## Commands

- Install: `python3 -m venv .venv && .venv/bin/pip install -e ".[dev]" && .venv/bin/alembic upgrade head`
- Run: `tools/dev` — starts the dev server in the background at <http://localhost:8000>. `tools/dev stop` stops it, `tools/dev restart` restarts it, `tools/dev status` reports whether it is running. `.py` and `.html` edits reload automatically; logs go to `data/dev-server.log`. The dev key is generated once and reused (`data/` is gitignored); rotating it between starts invalidates the CSRF tokens in pages the client has cached, and writes from them answer 400.
- When you start the server to verify a flow, use `tools/dev` — never a raw uvicorn command — and `tools/dev stop` it when you are done. Never leave a server you started running.
- Test (full): `.venv/bin/pytest`
- Test (single): `.venv/bin/pytest tests/test_checkins.py::test_name`
- JS logic tests: `node --test tests/js/`
- JS syntax check: `node --check app/static/js/offline/catalog.worker.js`
- Lint: `.venv/bin/ruff check .`

## Project layout

- `app/` — the FastAPI app: `main.py` (the `create_app` factory), `routers/`
  (HTML + JSON API routes), `models.py` (SQLAlchemy), `db.py`, `config.py`, and
  the domain modules `catalog.py`, `checkins.py`, `search.py`, `snapshot.py`,
  `security.py`, `users.py`, `util.py`.
- `app/templates/` — Jinja2 templates; reusable components in `partials/`, HTMX
  partials suffixed `_partial.html`.
- `app/static/` — CSS, JS, the service worker (`sw.js`), the offline stack
  (`js/offline/`), and the vendored SQLite-WASM build (`vendor/sqlite/`).
- `tests/` — the pytest suite; `tests/js/` holds `node:test` cases for the pure
  JS logic (`outbox.js`).
- `migrations/` — Alembic revisions.
- `data/` — the runtime data volume: the database and the `snapshot/` cache.
- `tools/` — `dev`, which runs and stops the dev server; `make_icons.py`, which regenerates the PWA icons.
- Root docs: `design.md` (the contract), `flows.md` (per-screen flows), `UI.md`
  (UI rules), `CHANGELOG.md` (release notes).

## Naming conventions

- Python: `snake_case` for modules, functions, and variables; tests are
  `test_*.py`.
- Templates: `.html`, components in `templates/partials/`, HTMX partials
  suffixed `_partial.html`.
- The vendored SQLite-WASM build is pinned by version in the repo; note it in
  design.md when bumped.

## Code conventions

From design.md §10 — read it before changing §4, §5, or §6 (the contract);
changing them requires updating the doc in the same commit.

- No SSR frameworks on the client (no React/Svelte/Vue); vanilla JS otherwise.
- No npm, no bundlers, no CSS frameworks with build steps — plain CSS or a
  single vendored file.
- Keep the dependency list short. Every new dependency is a decision, not a
  default. The vendored SQLite-WASM binary is the one exception.
- Python: type hints everywhere; ruff for lint/format.
- Every API endpoint gets a test; outbox/sync logic gets tests for the offline
  cases (re-post, stuck, tombstone) explicitly; rating half-step conversion
  (API float ↔ stored int) gets boundary tests.
- Do not introduce: ORM-free SQL outside Alembic and the snapshot builder, or
  background task queues (nothing in v1 needs one).
- Cutting a release is one commit: bump the version in `pyproject.toml`, write
  the `CHANGELOG.md` entry, and bump `sw.js` `VERSION` when the app shell
  changed.

## Testing

- Python: `pytest`. Full suite `.venv/bin/pytest`; a single test
  `.venv/bin/pytest tests/test_foo.py::test_name`.
- JS (pure logic only): `node --test tests/js/`. Syntax: `node --check <file>`.
- Lint: `.venv/bin/ruff check .`.
- Expectation: every API endpoint is tested, and the offline cases (re-post,
  stuck, tombstone) are tested explicitly.

## Git

**Always commit directly to the current branch.** Never create feature branches
— all work is done on the active release branch (e.g. `0.3.0`) and never on
`main`. Do not use `git checkout -b` or `git switch -c` unless explicitly asked.

Never use `git stash` to separate your changes from unrelated working-tree
changes; use `git stash push -- <paths>` or compare against a clean checkout
(`git worktree add`) so the user's in-progress work is not touched.

**Never commit before you are sure a feature is working.** Confirm it first —
tests pass and the flow actually runs in the browser — then commit. Do not cut a
release commit while the milestone it ships is still broken.

### Commit messages

Strict format, no deliberation: `type: subject` — one line, nothing else. No
scopes, no other prefixes.

Types:

- `feat:` a new user-facing feature
- `fix:` a bugfix
- `chore:` maintenance — tooling, config, releases, recurring tasks
- `docs:` documentation-only changes
- `test:` tests only
- `refactor:` a code change with no behavior change

The subject is lowercase, imperative mood ("add picker search", not "added
picker search"), no trailing period, 50 characters or fewer. When two types
fit, prefer the more specific one — a bugfix in feature code is still `fix:`.

The body is optional. When a commit needs more than the subject, leave a blank
line and then explain *why*, not *what*; wrap at 72 characters.

Release commits are chores: `chore: cut the 0.4.0 release`.

Examples:

```
feat: add custom tags on drinks
fix: keep the dev key stable across restarts
docs: record the settled 0.4.0 decisions
test: cover the stuck-outbox re-post case
chore: cut the 0.4.0 release
```

This applies to new commits; do not rewrite history to match.

## Scoped guides

- `UI.md` — UI rules: motivated design only, plain literal copy, no context
  leakage. Read before building or changing any user-facing screen.
- `design.md` — the contract: §4 data model, §5 API, §6 offline. Read before
  changing those sections.
- `flows.md` — per-screen flows and the product detail behind design.md.

## MCP usage policy

MCP servers may be available, but consume context budget.

**Use MCP only when the task requires**:
- ticket lookup/update
- live API investigation for debugging integration or tool code
- verifying behavior

**Do not use MCP for:**
- codebase discovery (use local search instead)
- implementation pattern lookup (read the repo files)
- routine bugfixes, tests, or frontend work
- static configuration changes

When using MCP, prefer targeted lookups over broad listings.
