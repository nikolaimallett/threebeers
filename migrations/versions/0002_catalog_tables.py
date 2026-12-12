"""producers, drinks, checkins, photos (design.md §4).

Notes:
- checkins.user_id, producers.created_by and drinks.created_by carry NO
  foreign key on purpose: deleting an account keeps those rows and the ids
  dangle deliberately (design.md §4/§5).
- M4/M5-marked columns (import markers, provenance) are deferred to their
  milestones, as design.md sanctions.

Revision ID: 0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str = "0001"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "producers",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_norm", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("location", sa.Text()),
        sa.Column("notes", sa.Text()),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("merged_into", sa.Text()),
        sa.ForeignKeyConstraint(
            ["merged_into"], ["producers.id"], name="fk_producers_merged_into_producers"
        ),
    )
    op.create_table(
        "drinks",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_norm", sa.Text(), nullable=False),
        sa.Column("producer_id", sa.Text(), nullable=False),
        sa.Column("category", sa.Text(), nullable=False),
        sa.Column("style", sa.Text()),
        sa.Column("abv", sa.Float()),
        sa.Column("vintage", sa.Integer()),
        sa.Column("details", sa.Text()),
        sa.Column("notes", sa.Text()),
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("merged_into", sa.Text()),
        sa.Column("active", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.ForeignKeyConstraint(
            ["producer_id"], ["producers.id"], name="fk_drinks_producer_id_producers"
        ),
        sa.ForeignKeyConstraint(
            ["merged_into"], ["drinks.id"], name="fk_drinks_merged_into_drinks"
        ),
    )
    op.create_index("ix_drinks_producer_id", "drinks", ["producer_id"])
    op.create_table(
        "checkins",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("user_id", sa.Text(), nullable=False),
        sa.Column("drink_id", sa.Text(), nullable=False),
        sa.Column("rating", sa.Integer()),
        sa.Column("note", sa.Text()),
        sa.Column("venue", sa.Text()),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("logged_at", sa.Text(), nullable=False),
        sa.Column("deleted", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.CheckConstraint("rating BETWEEN 0 AND 10", name="ck_checkins_rating"),
        sa.ForeignKeyConstraint(["drink_id"], ["drinks.id"], name="fk_checkins_drink_id_drinks"),
    )
    op.create_index("ix_checkins_user_id", "checkins", ["user_id"])
    op.create_index("ix_checkins_drink_id", "checkins", ["drink_id"])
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


def downgrade() -> None:
    op.drop_table("photos")
    op.drop_table("checkins")
    op.drop_table("drinks")
    op.drop_table("producers")
