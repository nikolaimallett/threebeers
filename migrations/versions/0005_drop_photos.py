"""Drop the photos table (design.md §4).

The photo feature is gone — a booze-ranking app, not a social platform: the
upload machinery, the offline photo queue, and the table with them. Nothing
points *at* photos — checkins has no foreign key into it; the reference ran
the other way (photos.checkin_id -> checkins.id) — so dropping the table
leaves every other row untouched. The stored files on the volume (photos/)
are no longer read or written; an operator can remove the directory.

Revision ID: 0005
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str = "0004"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.drop_table("photos")


def downgrade() -> None:
    # Recreate the table empty so the chain stays reversible; the rows are
    # gone with the feature, and the feature is not coming back.
    op.create_table(
        "photos",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("checkin_id", sa.Text(), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("thumb_path", sa.Text(), nullable=False),
        sa.Column("width", sa.Integer()),
        sa.Column("height", sa.Integer()),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["checkin_id"], ["checkins.id"], name="fk_photos_checkin_id_checkins"
        ),
    )
    op.create_index("ix_photos_checkin_id", "photos", ["checkin_id"])