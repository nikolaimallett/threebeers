"""Catalog snapshot (design.md §5, §6, §7): a prebuilt SQLite file of the
live catalog, downloaded by the PWA to build its offline copy.

The snapshot is a derived object — built from the core tables by a plain SQL
export, cached to the volume, and rebuilt when stale. "Stale" is a watermark
comparison: the snapshot carries the newest catalog ``created_at`` it contains;
when the database's newest ``created_at`` has moved past it, the snapshot is
rebuilt on request. No background workers, no write counters (design.md §7).

Raw SQL lives here and in the Alembic migrations only (design.md §10).

The schema carries a version: a snapshot cached by an older release is stale
by definition and rebuilt on request, even when its watermark has not moved
(design.md §5, §7). v1: drinks + producers (+ FTS). v2: adds tags. v3: adds
drink_tags, so a drink's tags travel with it and a tag edit propagates.
"""

import os
import sqlite3
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.util import utcnow_iso

SCHEMA_VERSION = "3"

# The snapshot schema mirrors the columns the offline catalog needs: the live
# catalog rows plus the FTS5 indexes the local search runs against. Internal
# columns (created_by, merged_into, active, timestamps) stay server-side.
_SCHEMA = """
CREATE TABLE producers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL,
  location TEXT
);
CREATE TABLE drinks (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  producer_id TEXT NOT NULL REFERENCES producers(id),
  category TEXT NOT NULL,
  style TEXT,
  abv REAL,
  vintage INTEGER
);
CREATE TABLE tags (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL
);
CREATE TABLE drink_tags (
  drink_id TEXT NOT NULL REFERENCES drinks(id),
  tag_id TEXT NOT NULL REFERENCES tags(id),
  PRIMARY KEY (drink_id, tag_id)
);
CREATE TABLE meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""

# Same shape as the server's FTS5 indexes (migration 0003) so one query works
# against both: drinks over (name, producer name, style), producers over
# (name). Built only when this SQLite build has FTS5; the client falls back to
# the normalized-substring LIKE search otherwise (design.md §6).
_FTS_SCHEMA = """
CREATE VIRTUAL TABLE drinks_fts USING fts5(drink_id UNINDEXED, name, producer_name, style);
CREATE VIRTUAL TABLE producers_fts USING fts5(producer_id UNINDEXED, name);
"""

_LIVE_DRINKS = """
SELECT id, name, producer_id, category, style, abv, vintage
FROM drinks
WHERE active = 1 AND merged_into IS NULL
ORDER BY id
"""

_LIVE_PRODUCERS = """
SELECT id, name, kind, location
FROM producers
WHERE merged_into IS NULL
ORDER BY id
"""

# Tags have no liveness columns (no merges, no active flag): every row is
# live. The local catalog carries them so the drink form's tag typeahead
# suggests offline too (design.md §6).
_LIVE_TAGS = """
SELECT id, name
FROM tags
ORDER BY id
"""

# The drink <-> tag join travels with the drinks it points at: only live
# drinks' rows (a merged drink's tags belong to its survivor).
_LIVE_DRINK_TAGS = """
SELECT dt.drink_id, dt.tag_id
FROM drink_tags dt
JOIN drinks d ON d.id = dt.drink_id
WHERE d.active = 1 AND d.merged_into IS NULL
"""

# The FTS rows join the producer name onto each drink, matching the server's
# drinks_fts content (migration 0003).
_FTS_DRINKS = """
SELECT d.id, d.name, p.name, d.style
FROM drinks d
JOIN producers p ON p.id = d.producer_id
WHERE d.active = 1 AND d.merged_into IS NULL
"""

_FTS_PRODUCERS = """
SELECT id, name
FROM producers
WHERE merged_into IS NULL
"""


def fts5_available(db: Session) -> bool:
    """True when this SQLite build has FTS5. PRAGMA module_list reports the
    compiled-in modules; fts5 appears only when the build enables it — the
    same probe migration 0003 uses to decide whether to create the indexes."""
    try:
        modules = [row[0] for row in db.execute(text("PRAGMA module_list"))]
    except Exception:  # pragma: no cover - a dead connection has no modules
        return False
    return "fts5" in modules


def current_watermark(db: Session) -> str:
    """The newest catalog timestamp — the watermark a snapshot must reach to be
    current. Edits stamp ``updated_at``, so it is read alongside ``created_at``
    on both tables: an edit alone moves the watermark and rebuilds the snapshot.
    Empty catalog -> "" (compares below any ISO timestamp, so the first write
    always rebuilds)."""
    newest = db.scalar(
        text(
            "SELECT MAX(m) FROM ("
            "  SELECT MAX(created_at) AS m FROM drinks"
            "  UNION ALL SELECT MAX(updated_at) FROM drinks"
            "  UNION ALL SELECT MAX(created_at) FROM producers"
            "  UNION ALL SELECT MAX(updated_at) FROM producers)"
        )
    )
    return newest or ""


def _meta_value(snapshot_path: Path, key: str) -> str | None:
    """One value from a built snapshot's meta table, or None when the file is
    missing or unreadable — both mean "rebuild"."""
    if not snapshot_path.is_file():
        return None
    try:
        connection = sqlite3.connect(snapshot_path)
        try:
            row = connection.execute(
                "SELECT value FROM meta WHERE key = ?", (key,)
            ).fetchone()
        finally:
            connection.close()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def snapshot_watermark(snapshot_path: Path) -> str | None:
    """The watermark a built snapshot carries, or None when the file is
    missing or unreadable — both mean "rebuild"."""
    return _meta_value(snapshot_path, "watermark")


def snapshot_schema_version(snapshot_path: Path) -> str | None:
    """The schema version a built snapshot carries, or None when the file is
    missing or unreadable — both mean "rebuild"."""
    return _meta_value(snapshot_path, "schema_version")


def build_snapshot(db: Session, snapshot_path: Path) -> str:
    """Write the snapshot to `snapshot_path` and return its watermark. Built
    to a temp file and renamed, so a reader never sees a partial file. Raises
    on a database or filesystem failure; the caller decides what to do with a
    failed build."""
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    watermark = current_watermark(db)
    use_fts = fts5_available(db)

    temp_path = snapshot_path.with_name(snapshot_path.name + ".tmp")
    if temp_path.exists():
        temp_path.unlink()

    connection = sqlite3.connect(temp_path)
    try:
        connection.executescript(_SCHEMA)
        if use_fts:
            connection.executescript(_FTS_SCHEMA)

        producers = db.execute(text(_LIVE_PRODUCERS)).all()
        connection.executemany(
            "INSERT INTO producers (id, name, kind, location) VALUES (?, ?, ?, ?)",
            producers,
        )
        drinks = db.execute(text(_LIVE_DRINKS)).all()
        connection.executemany(
            "INSERT INTO drinks (id, name, producer_id, category, style, abv, vintage)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            drinks,
        )
        tags = db.execute(text(_LIVE_TAGS)).all()
        connection.executemany(
            "INSERT INTO tags (id, name) VALUES (?, ?)",
            tags,
        )
        drink_tags = db.execute(text(_LIVE_DRINK_TAGS)).all()
        connection.executemany(
            "INSERT INTO drink_tags (drink_id, tag_id) VALUES (?, ?)",
            drink_tags,
        )
        if use_fts:
            connection.executemany(
                "INSERT INTO drinks_fts (drink_id, name, producer_name, style)"
                " VALUES (?, ?, ?, ?)",
                db.execute(text(_FTS_DRINKS)).all(),
            )
            connection.executemany(
                "INSERT INTO producers_fts (producer_id, name) VALUES (?, ?)",
                db.execute(text(_FTS_PRODUCERS)).all(),
            )
        connection.executemany(
            "INSERT INTO meta (key, value) VALUES (?, ?)",
            [
                ("watermark", watermark),
                ("built_at", utcnow_iso()),
                ("fts", "1" if use_fts else "0"),
                ("schema_version", SCHEMA_VERSION),
            ],
        )
        connection.commit()
    finally:
        connection.close()

    os.replace(temp_path, snapshot_path)
    return watermark