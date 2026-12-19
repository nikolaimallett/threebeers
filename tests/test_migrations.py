from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Base
from app.search import search_catalog

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_alembic_upgrade_and_downgrade(tmp_path, monkeypatch):
    db_path = tmp_path / "migrated.db"
    monkeypatch.setenv("THREEBEERS_DB_PATH", str(db_path))
    get_settings.cache_clear()
    monkeypatch.chdir(REPO_ROOT)

    command.upgrade(Config("alembic.ini"), "head")

    engine = create_engine(f"sqlite:///{db_path}")
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert {"users", "sessions", "producers", "drinks", "checkins", "tags"} <= tables
    # 0005 drops the photos table with the feature.
    assert "photos" not in tables
    assert "drink_tags" in tables
    assert {column["name"] for column in inspector.get_columns("users")} == {
        "id",
        "username",
        "password_hash",
        "display_name",
        "is_admin",
        "created_at",
    }
    assert {column["name"] for column in inspector.get_columns("sessions")} == {
        "id",
        "user_id",
        "created_at",
        "expires_at",
    }
    assert {column["name"] for column in inspector.get_columns("checkins")} == {
        "id",
        "user_id",
        "drink_id",
        "rating",
        "note",
        "venue",
        "created_at",
        "logged_at",
        "deleted",
    }

    # The user-facing foreign keys that must NOT exist (account deletion keeps
    # those rows; the ids dangle deliberately — design.md §4/§5):
    assert [fk["constrained_columns"] for fk in inspector.get_foreign_keys("checkins")] == [
        ["drink_id"]
    ]
    assert [fk["constrained_columns"] for fk in inspector.get_foreign_keys("producers")] == [
        ["merged_into"]
    ]
    assert {tuple(fk["constrained_columns"]) for fk in inspector.get_foreign_keys("drinks")} == {
        ("producer_id",),
        ("merged_into",),
    }

    command.downgrade(Config("alembic.ini"), "base")
    inspector = inspect(engine)
    assert not {"users", "sessions", "producers", "drinks", "checkins", "tags"} & set(
        inspector.get_table_names()
    )


def test_models_match_migrations(tmp_path, monkeypatch):
    """The app fixture builds the schema with create_all, so a models edit
    without a matching migration would pass the suite and break production.
    Compare the migrated schema against the models instead.

    The FTS5 search indexes (migration 0003) are derived, SQL-only objects —
    not in the models — so they are excluded from the comparison."""
    db_path = tmp_path / "drift.db"
    monkeypatch.setenv("THREEBEERS_DB_PATH", str(db_path))
    get_settings.cache_clear()
    monkeypatch.chdir(REPO_ROOT)

    command.upgrade(Config("alembic.ini"), "head")

    engine = create_engine(f"sqlite:///{db_path}")
    with engine.connect() as connection:
        context = MigrationContext.configure(connection)
        diffs = compare_metadata(context, Base.metadata)

    # The FTS5 search indexes (migration 0003) and their shadow tables are
    # derived, SQL-only objects — not part of the models contract.
    def _is_fts_object(diff) -> bool:
        for obj in diff[1:]:
            name = getattr(obj, "name", None)
            if name and name.split("_fts")[0] in ("drinks", "producers"):
                return True
        return False

    diffs = [diff for diff in diffs if not _is_fts_object(diff)]
    assert diffs == [], f"models and migrations have diverged: {diffs}"


def test_search_indexes_and_triggers(tmp_path, monkeypatch):
    """Migration 0003 creates the FTS5 indexes and their sync triggers when
    the SQLite build has FTS5 (design.md §5); the LIKE fallback covers the
    rest."""
    db_path = tmp_path / "fts.db"
    monkeypatch.setenv("THREEBEERS_DB_PATH", str(db_path))
    get_settings.cache_clear()
    monkeypatch.chdir(REPO_ROOT)

    engine = create_engine(f"sqlite:///{db_path}")
    with engine.connect() as connection:
        modules = [row[0] for row in connection.exec_driver_sql("PRAGMA module_list")]
    if "fts5" not in modules:
        pytest.skip("this SQLite build has no FTS5")

    command.upgrade(Config("alembic.ini"), "head")
    inspector = inspect(engine)
    assert {"drinks_fts", "producers_fts"} <= set(inspector.get_table_names())
    with engine.connect() as connection:
        triggers = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'trigger'"
            )
        }
    assert {"drinks_fts_ai", "drinks_fts_ad", "drinks_fts_au"} <= triggers
    assert {"producers_fts_ai", "producers_fts_ad", "producers_fts_au"} <= triggers

    command.downgrade(Config("alembic.ini"), "0002")
    inspector = inspect(engine)
    assert not {"drinks_fts", "producers_fts"} & set(inspector.get_table_names())
    get_settings.cache_clear()


def test_search_index_backfill(tmp_path, monkeypatch):
    """Rows that predate the FTS indexes are indexed by the backfill (0004).

    0003 creates the indexes and their triggers but never sees rows that
    already existed: a catalog with drinks at upgrade time stayed invisible
    to picker and search while the dedupe routine — reading the core tables —
    found it. The backfill rebuilds both indexes from the core tables."""
    db_path = tmp_path / "backfill.db"
    monkeypatch.setenv("THREEBEERS_DB_PATH", str(db_path))
    get_settings.cache_clear()
    monkeypatch.chdir(REPO_ROOT)

    engine = create_engine(f"sqlite:///{db_path}")
    with engine.connect() as connection:
        modules = [row[0] for row in connection.exec_driver_sql("PRAGMA module_list")]
    if "fts5" not in modules:
        pytest.skip("this SQLite build has no FTS5")

    # Seed the catalog in the 0002 state: rows with no indexes to feed. The
    # raw INSERT names the columns 0002 actually has — the model has moved on
    # (updated_at, tags) and must not leak into a pre-0007 schema.
    command.upgrade(Config("alembic.ini"), "0002")
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO producers (id, name, name_norm, kind, created_by, created_at)"
                " VALUES ('producer-1', 'Miller Brewing', 'miller brewing', 'brewery',"
                " 'seed', '2026-12-13T00:00:00+00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO drinks (id, name, name_norm, producer_id, category,"
                " created_by, created_at) VALUES ('drink-1', 'Miller Lite',"
                " 'miller lite', 'producer-1', 'beer', 'seed',"
                " '2026-12-13T00:00:00+00:00')"
            )
        )

    # 0003 creates the (empty) indexes; 0004 backfills them.
    command.upgrade(Config("alembic.ini"), "head")
    with engine.connect() as connection:
        drinks_indexed = connection.exec_driver_sql("SELECT COUNT(*) FROM drinks_fts").scalar()
        producers_indexed = connection.exec_driver_sql(
            "SELECT COUNT(*) FROM producers_fts"
        ).scalar()
    assert (drinks_indexed, producers_indexed) == (1, 1)

    # The repair is what the app sees: the search engine finds the old rows.
    with Session(engine) as db:
        results = search_catalog(db, "miller")
    assert [hit.name for hit in results.drinks] == ["Miller Lite"]
    assert [hit.name for hit in results.producers] == ["Miller Brewing"]

    # Re-running the cycle keeps the repair exact (the rebuild is idempotent).
    command.downgrade(Config("alembic.ini"), "0002")
    command.upgrade(Config("alembic.ini"), "head")
    with engine.connect() as connection:
        drinks_indexed = connection.exec_driver_sql("SELECT COUNT(*) FROM drinks_fts").scalar()
    assert drinks_indexed == 1


def test_0008_resolves_pre_existing_duplicates(tmp_path, monkeypatch):
    """Rows that predate the unique indexes are resolved before they are
    built (design.md §4): the survivor is the oldest row per name — drink
    losers are hidden, producer losers are merged into it, tag losers are
    rewired and deleted — and the indexes then refuse duplicates."""
    db_path = tmp_path / "dedupe.db"
    monkeypatch.setenv("THREEBEERS_DB_PATH", str(db_path))
    get_settings.cache_clear()
    monkeypatch.chdir(REPO_ROOT)

    # The 0007 schema, before the indexes exist.
    command.upgrade(Config("alembic.ini"), "0007")
    engine = create_engine(f"sqlite:///{db_path}")
    with engine.begin() as connection:
        # Two producers and two drinks share names; two tags do too. The
        # older row of each pair (the ...01 timestamps) is the survivor.
        connection.execute(
            text(
                "INSERT INTO producers (id, name, name_norm, kind, created_by, created_at)"
                " VALUES ('p1', 'Test Brewery', 'test brewery', 'brewery', 'seed',"
                " '2026-01-01T00:00:00+00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO producers (id, name, name_norm, kind, created_by, created_at)"
                " VALUES ('p2', 'Test Brewery', 'test brewery', 'brewery', 'seed',"
                " '2026-01-02T00:00:00+00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO drinks (id, name, name_norm, producer_id, category,"
                " created_by, created_at) VALUES"
                " ('d1', 'Test Beer', 'test beer', 'p1', 'beer', 'seed',"
                " '2026-01-01T00:00:00+00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO drinks (id, name, name_norm, producer_id, category,"
                " created_by, created_at) VALUES"
                " ('d2', 'Test Beer', 'test beer', 'p1', 'beer', 'seed',"
                " '2026-01-02T00:00:00+00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO tags (id, name, name_norm, created_by, created_at)"
                " VALUES ('t1', 'IPA', 'ipa', 'seed', '2026-01-01T00:00:00+00:00')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO tags (id, name, name_norm, created_by, created_at)"
                " VALUES ('t2', 'IPA', 'ipa', 'seed', '2026-01-02T00:00:00+00:00')"
            )
        )
        connection.execute(
            text("INSERT INTO drink_tags (drink_id, tag_id) VALUES ('d1', 't1')")
        )
        connection.execute(
            text("INSERT INTO drink_tags (drink_id, tag_id) VALUES ('d2', 't2')")
        )

    command.upgrade(Config("alembic.ini"), "head")

    with engine.connect() as connection:
        # Drink losers are hidden; the survivor is the oldest.
        assert connection.exec_driver_sql(
            "SELECT id, active FROM drinks ORDER BY id"
        ).all() == [("d1", 1), ("d2", 0)]
        # Producer losers are merged into the survivor.
        assert connection.exec_driver_sql(
            "SELECT id, merged_into FROM producers ORDER BY id"
        ).all() == [("p1", None), ("p2", "p1")]
        # Tag losers are gone; the links moved to the survivor.
        assert connection.exec_driver_sql("SELECT id FROM tags").all() == [("t1",)]
        assert connection.exec_driver_sql(
            "SELECT drink_id, tag_id FROM drink_tags ORDER BY drink_id"
        ).all() == [("d1", "t1"), ("d2", "t1")]
        indexes = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE 'uq_%'"
            )
        }
    assert indexes == {
        "uq_drinks_producer_name",
        "uq_producers_name_norm",
        "uq_tags_name_norm",
    }

    # The indexes are live: a duplicate insert is refused.
    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO drinks (id, name, name_norm, producer_id, category,"
                    " created_by, created_at) VALUES"
                    " ('d3', 'Test Beer', 'test beer', 'p1', 'beer', 'seed',"
                    " '2026-01-03T00:00:00+00:00')"
                )
            )
