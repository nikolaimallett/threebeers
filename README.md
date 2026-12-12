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