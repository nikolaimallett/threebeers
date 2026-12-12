"""FTS5 search indexes (design.md §5).

drinks_fts and producers_fts are FTS5 virtual tables over the catalog, kept
in sync by triggers on drinks/producers. They are derived objects —
rebuildable from the core tables at any time — and FTS5 is a compile-time
option of SQLite: when this build lacks it, the migration skips the indexes
entirely and the app searches with the normalized-substring LIKE fallback
(design.md §5). Liveness (merged/inactive rows) is filtered at query time,
not by the triggers, so merges need no FTS bookkeeping.

Revision ID: 0003
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import inspect

revision: str = "0003"
down_revision: str = "0002"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def _fts5_available() -> bool:
    """PRAGMA module_list reports the modules compiled into this SQLite
    build; fts5 is one of them only when the build enables it."""
    modules = [row[0] for row in op.get_bind().exec_driver_sql("PRAGMA module_list")]
    return "fts5" in modules


def upgrade() -> None:
    if not _fts5_available():
        return

    op.execute(
        "CREATE VIRTUAL TABLE drinks_fts USING fts5(drink_id UNINDEXED, name, producer_name, style)"
    )
    op.execute("CREATE VIRTUAL TABLE producers_fts USING fts5(producer_id UNINDEXED, name)")

    op.execute(
        """
        CREATE TRIGGER drinks_fts_ai AFTER INSERT ON drinks BEGIN
            INSERT INTO drinks_fts (drink_id, name, producer_name, style)
            SELECT NEW.id, NEW.name, p.name, NEW.style
            FROM producers p
            WHERE p.id = NEW.producer_id;
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER drinks_fts_ad AFTER DELETE ON drinks BEGIN
            DELETE FROM drinks_fts WHERE drink_id = OLD.id;
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER drinks_fts_au AFTER UPDATE OF name, style, producer_id ON drinks BEGIN
            DELETE FROM drinks_fts WHERE drink_id = OLD.id;
            INSERT INTO drinks_fts (drink_id, name, producer_name, style)
            SELECT NEW.id, NEW.name, p.name, NEW.style
            FROM producers p
            WHERE p.id = NEW.producer_id;
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER producers_fts_ai AFTER INSERT ON producers BEGIN
            INSERT INTO producers_fts (producer_id, name) VALUES (NEW.id, NEW.name);
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER producers_fts_ad AFTER DELETE ON producers BEGIN
            DELETE FROM producers_fts WHERE producer_id = OLD.id;
        END
        """
    )
    op.execute(
        """
        CREATE TRIGGER producers_fts_au AFTER UPDATE OF name ON producers BEGIN
            UPDATE producers_fts SET name = NEW.name WHERE producer_id = OLD.id;
            UPDATE drinks_fts SET producer_name = NEW.name
            WHERE drink_id IN (SELECT id FROM drinks WHERE producer_id = OLD.id);
        END
        """
    )


def downgrade() -> None:
    if not inspect(op.get_bind()).has_table("drinks_fts"):
        # upgrade() skipped the indexes (no FTS5 in this build); nothing to
        # drop.
        return
    for name in (
        "drinks_fts_ai",
        "drinks_fts_ad",
        "drinks_fts_au",
        "producers_fts_ai",
        "producers_fts_ad",
        "producers_fts_au",
    ):
        op.execute(f"DROP TRIGGER {name}")
    op.execute("DROP TABLE drinks_fts")
    op.execute("DROP TABLE producers_fts")
