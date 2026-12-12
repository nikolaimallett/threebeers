from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

from app.config import get_settings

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
