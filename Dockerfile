# threebeers server image (design.md §7): one container, one volume at /data.
# Runs as root — deliberate for a minimal single-container self-hosted setup
# (README: "A note on the container user").
FROM python:3.12-slim

WORKDIR /srv

# Install the app and its dependencies from the project metadata. The wheel
# carries app/, templates/, and static/, so nothing else is needed at runtime.
COPY pyproject.toml README.md ./
COPY app/ app/
RUN pip install --no-cache-dir .

# Migrations and the server read the same database (migrations/env.py).
COPY migrations/ migrations/
COPY alembic.ini ./

# The database lives on the volume (design.md §7); compose mounts it at /data.
ENV THREEBEERS_DB_PATH=/data/threebeers.db

EXPOSE 8000

# Migrations run on every start before the server (design.md §7); exec hands
# uvicorn PID 1 so signals reach it.
CMD ["sh", -c, "alembic upgrade head && exec uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000"]