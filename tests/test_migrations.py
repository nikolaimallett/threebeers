from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect

from app.config import get_settings
from app.models import Base

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_alembic_upgrade_and_downgrade(tmp_path, monkeypatch):
    db_path = tmp_path / "migrated.db"
    monkeypatch.setenv("THREEBEERS_DB_PATH", str(db_path))
    get_settings.cache_clear()
    monkeypatch.chdir(REPO_ROOT)

    command.upgrade(Config("alembic.ini"), "head")

    engine = create_engine(f"sqlite:///{db_path}")
    inspector = inspect(engine)
    assert {
        "users",
        "sessions",
        "producers",
        "drinks",
        "checkins",
        "photos",
    } <= set(inspector.get_table_names())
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
    assert not {"users", "sessions", "producers", "drinks", "checkins", "photos"} & set(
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
