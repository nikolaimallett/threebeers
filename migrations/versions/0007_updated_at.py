"""updated_at on drinks and producers (design.md §4).

Catalog rows are editable: an edit stamps updated_at, so the snapshot
watermark and the /api/changes delta can see it and the edit propagates.
Existing rows are backfilled with their created_at — a row that was never
edited carries its creation time, and a fresh row is stamped on create.

Revision ID: 0007
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str = "0006"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("drinks", sa.Column("updated_at", sa.Text()))
    op.add_column("producers", sa.Column("updated_at", sa.Text()))
    op.execute("UPDATE drinks SET updated_at = created_at")
    op.execute("UPDATE producers SET updated_at = created_at")


def downgrade() -> None:
    op.drop_column("producers", "updated_at")
    op.drop_column("drinks", "updated_at")