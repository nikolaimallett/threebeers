"""Backfill the FTS5 search indexes from the core tables (design.md §5).

0003 creates drinks_fts / producers_fts and their sync triggers, but a
migration only ever sees the rows that exist when it runs: a catalog that
already had drinks or producers at upgrade time kept them out of the indexes
for good — picker and search said "no matches" for drinks that existed, while
the dedupe routine (reading the core tables) found them. This revision
rebuilds both indexes from the core tables, which is idempotent and repairs
any database that drifted.

The rebuild mirrors what the triggers would have written — every row, with
liveness filtered at query time, not here. Skipped when the build has no FTS5:
0003 skips the indexes there, so there is nothing to backfill.

Revision ID: 0004
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import inspect

revision: str = "0004"
down_revision: str = "0003"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    if not inspect(op.get_bind()).has_table("drinks_fts"):
        # 0003 skipped the indexes on an FTS5-less build; nothing to do.
        return
    op.execute("DELETE FROM drinks_fts")
    op.execute(
        """
        INSERT INTO drinks_fts (drink_id, name, producer_name, style)
        SELECT d.id, d.name, p.name, d.style
        FROM drinks d
        JOIN producers p ON p.id = d.producer_id
        """
    )
    op.execute("DELETE FROM producers_fts")
    op.execute("INSERT INTO producers_fts (producer_id, name) SELECT id, name FROM producers")


def downgrade() -> None:
    # A repair, not a schema change: the indexes stay exactly as 0003 left
    # them, so there is nothing to undo.
    pass
