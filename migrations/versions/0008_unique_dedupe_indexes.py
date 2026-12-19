"""Unique dedupe indexes (design.md §4).

The dedupe checks are application-level (the centralized routines in
app/catalog.py), so two concurrent creates can both pass the check and both
insert — a duplicate drink, producer, or tag. Each dedupe intent now carries
a matching unique index, so the database is the last line of defense: the
loser of a race gets an integrity error, and the create sites turn it into
their ordinary duplicate response. The indexes are partial exactly where the
dedupe routines filter — merged and inactive rows stay out, so merging stays
possible (design.md §4).

Rows that are already duplicated when this revision runs are resolved first —
the index cannot be built on top of them. The survivor is the oldest row per
name (created_at, then id — UUIDv7 ids are time-ordered, so the tie-break is
deterministic):

- drinks: the losers are hidden (active = 0), the state a merge leaves them
  in. Their check-ins survive — the timeline renders them regardless.
- producers: the losers are merged into the survivor. Their drinks keep
  pointing at them; a full merge (rewiring reads) is the merge tool's job —
  this hides the loser from lists and search, which is what the index needs.
- tags: the losers' drink_tags links move to the survivor and the loser rows
  are deleted — tags carry no liveness columns (no merge, no hide), and the
  survivor keeps the name.

Resolution is one-way: downgrade drops the indexes but cannot un-hide,
un-merge, or un-delete the resolved rows.

Revision ID: 0008
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0008"
down_revision: str = "0007"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None

# The losers of each duplicate group: every row of a duplicated name except
# the oldest one (created_at, then id).
_DRINK_LOSERS = """
    SELECT d.id FROM drinks d
    WHERE d.active = 1
      AND (d.producer_id, d.name_norm) IN (
          SELECT producer_id, name_norm FROM drinks
          WHERE active = 1
          GROUP BY producer_id, name_norm
          HAVING COUNT(*) > 1
      )
      AND d.id <> (
          SELECT s.id FROM drinks s
          WHERE s.producer_id = d.producer_id
            AND s.name_norm = d.name_norm
            AND s.active = 1
          ORDER BY s.created_at, s.id
          LIMIT 1
      )
"""

_PRODUCER_LOSERS = """
    SELECT p.id FROM producers p
    WHERE p.merged_into IS NULL
      AND p.name_norm IN (
          SELECT name_norm FROM producers
          WHERE merged_into IS NULL
          GROUP BY name_norm
          HAVING COUNT(*) > 1
      )
      AND p.id <> (
          SELECT s.id FROM producers s
          WHERE s.name_norm = p.name_norm
            AND s.merged_into IS NULL
          ORDER BY s.created_at, s.id
          LIMIT 1
      )
"""

_TAG_LOSERS = """
    SELECT t.id FROM tags t
    WHERE t.name_norm IN (
        SELECT name_norm FROM tags
        GROUP BY name_norm
        HAVING COUNT(*) > 1
    )
    AND t.id <> (
        SELECT s.id FROM tags s
        WHERE s.name_norm = t.name_norm
        ORDER BY s.created_at, s.id
        LIMIT 1
    )
"""


def upgrade() -> None:
    # Drinks: hide the losers.
    op.execute(f"UPDATE drinks SET active = 0 WHERE id IN ({_DRINK_LOSERS})")
    # Producers: merge the losers into the survivor (the oldest row of the
    # name, which is never itself a loser).
    op.execute(
        f"""
        UPDATE producers
        SET merged_into = (
            SELECT s.id FROM producers s
            WHERE s.name_norm = producers.name_norm
              AND s.merged_into IS NULL
            ORDER BY s.created_at, s.id
            LIMIT 1
        )
        WHERE id IN ({_PRODUCER_LOSERS})
        """
    )
    # Tags: move the links to the survivor, then delete the losers. The
    # survivor may already carry a link to the same drink — the join's
    # primary key is the pair, so INSERT OR IGNORE settles that.
    op.execute(
        f"""
        INSERT OR IGNORE INTO drink_tags (drink_id, tag_id)
        SELECT dt.drink_id, (
            SELECT s.id FROM tags s
            WHERE s.name_norm = d.name_norm
            ORDER BY s.created_at, s.id
            LIMIT 1
        )
        FROM drink_tags dt
        JOIN tags d ON d.id = dt.tag_id
        WHERE dt.tag_id IN ({_TAG_LOSERS})
        """
    )
    op.execute(f"DELETE FROM drink_tags WHERE tag_id IN ({_TAG_LOSERS})")
    op.execute(f"DELETE FROM tags WHERE id IN ({_TAG_LOSERS})")

    op.execute(
        "CREATE UNIQUE INDEX uq_drinks_producer_name"
        " ON drinks (producer_id, name_norm) WHERE active = 1"
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_producers_name_norm"
        " ON producers (name_norm) WHERE merged_into IS NULL"
    )
    op.execute("CREATE UNIQUE INDEX uq_tags_name_norm ON tags (name_norm)")


def downgrade() -> None:
    op.execute("DROP INDEX uq_tags_name_norm")
    op.execute("DROP INDEX uq_producers_name_norm")
    op.execute("DROP INDEX uq_drinks_producer_name")