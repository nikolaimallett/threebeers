# threebeers

A way to keep track of your favorite drinks.

## Development

Requires Python 3.12+.

```sh
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/alembic upgrade head
THREEBEERS_SECRET_KEY=$(openssl rand -hex 32) \
  .venv/bin/uvicorn app.main:create_app --factory
```

Open <http://localhost:8000>. Run tests with `.venv/bin/pytest` and lint with
`.venv/bin/ruff check .`.

## Running behind a proxy

For a public instance, put the app behind a reverse proxy (Caddy, NGINX) that
terminates TLS, and set `THREEBEERS_BASE_URL` to the instance's public https
URL: session cookies then carry the `Secure` flag even though the proxy
forwards plain HTTP to the app. The server warns at startup when the variable
is unset. See design.md §7.