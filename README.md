# threebeers

A way to keep track of your favorite drinks.

## Development

Requires Python 3.12+.

```sh
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/alembic upgrade head
```

Then run the dev server with `tools/dev`:

```sh
tools/dev          # start it, in the background, on <http://localhost:8000>
tools/dev status   # report whether it is running
tools/dev restart  # restart it
tools/dev stop     # stop it
```

`.py` and `.html` edits reload automatically; logs go to
`data/dev-server.log`. Run tests with `.venv/bin/pytest` and lint with
`.venv/bin/ruff check .`.

The dev key is generated once by the script and reused across restarts: CSRF
tokens are signed with it, so restarting with a different key invalidates the
tokens in pages the client has cached, and writes from those pages answer 400
until the pages are refreshed.

## Running with Docker

```sh
cp .env.example .env    # then set THREEBEERS_SECRET_KEY
docker compose up -d --build
```

Open <http://127.0.0.1:8000>. The container runs migrations on every start.

### Configuration

`docker compose` reads `.env` (see `.env.example`; full details in design.md
§7):

- `THREEBEERS_SECRET_KEY` — required: a long random string for session
  cookies and CSRF tokens. The server refuses to start without it.
- `THREEBEERS_BASE_URL` — the instance's public URL. Set it to the https URL
  when TLS terminates at a reverse proxy, so session cookies carry the
  `Secure` flag even though the proxy forwards plain HTTP to the app. The
  server warns at startup when it is unset.
- `THREEBEERS_ADMIN_USER` — optional: username made admin on startup and at
  signup. While signup is open the name is first-come-first-served: claim it
  before opening signup, or close signup until you have. The server warns at
  startup while the name is unclaimed.
- `THREEBEERS_ALLOW_SIGNUP` — optional: set to `0` to close signup (open by
  default).

### Data and backups

Everything the app writes lives in the `threebeers-data` volume, mounted at
`/data`: the SQLite database and the snapshot cache. Backups: stop the app
and copy the volume.

```sh
docker compose stop
docker run --rm -v threebeers-data:/data -v "$PWD":/backup alpine \
  tar czf /backup/threebeers-backup.tar.gz -C /data .
docker compose start
```

### Exposing it publicly

The compose file publishes the app on localhost only — a reverse proxy on the
same host can reach it there. For a public instance, put it behind TLS; Caddy
provisions certificates automatically:

```
example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Then set `THREEBEERS_BASE_URL=https://example.com` in `.env` and run
`docker compose up -d` again.

### A note on the container user

The container runs as root — deliberate for a minimal, single-container
self-hosted setup. Files it writes to the volume are root-owned; if that
matters to you, add a non-root user to the Dockerfile.