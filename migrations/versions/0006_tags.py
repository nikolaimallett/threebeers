"""tags and the drink_tags join (design.md §4).

Tags are user-created descriptors for drinks — "semisweet", "hoppy" — so
the catalog can be sliced by taste, not just by style. They attach to
drinks only and follow the Producer shape: global (the catalog is shared,
no per-user scoping), `name` + `name_norm`, deduped case-insensitively in
application code — one tag per normalized name.

Revision ID: 0006
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str = "0005"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tags",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_norm", sa.Text(), nullable=False),
        # No FK on purpose: catalog rows survive account deletion; the id
        # dangles (design.md §4/§5).
        sa.Column("created_by", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
    )
    op.create_table(
        "drink_tags",
        sa.Column("drink_id", sa.Text(), nullable=False),
        sa.Column("tag_id", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["drink_id"], ["drinks.id"], name="fk_drink_tags_drink_id_drinks"
        ),
        sa.ForeignKeyConstraint(
            ["tag_id"], ["tags.id"], name="fk_drink_tags_tag_id_tags"
        ),
        sa.PrimaryKeyConstraint("drink_id", "tag_id", name="pk_drink_tags"),
    )


def downgrade() -> None:
    op.drop_table("drink_tags")
    op.drop_table("tags")