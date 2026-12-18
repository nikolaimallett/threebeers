"""Server-side catalog search (design.md §5): FTS5 over drinks and producers,
with a normalized-substring LIKE fallback for SQLite builds without FTS5.

Recorded decisions:

- FTS matches on raw query tokens, each as a prefix query: unicode61 splits
  names on punctuation, so the user's typed tokens are quoted as-is and
  "O'Brew!" is found by "o'brew" or "brew"; the trailing star lets "mill"
  find "Miller Lite". The LIKE fallback normalizes the query and matches it
  against name_norm, so "obrew" finds it there. Each engine is internally
  consistent; the two differ for queries straddling token boundaries — FTS
  prefixes whole tokens ("mill"), LIKE matches fragments inside a name
  ("iller lit").
- Results are capped at RESULT_LIMIT per section: search narrows, the index
  pages browse.
- The category filter applies to drinks only (producers have no category);
  an unknown category is ignored, not an error.
- The tag filter (a normalized tag name) narrows the drink results to drinks
  carrying the tag, drinks only too. A name that matches no tag narrows them
  to nothing: the category is an enum and an unknown value is a client bug,
  but a tag is typed text, and dropping it silently would show the
  unfiltered set under a filter the user asked for.
"""

import re
from dataclasses import dataclass

from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.catalog import CATEGORIES, normalize_name
from app.models import Tag

RESULT_LIMIT = 100

# Characters with meaning in FTS5 query syntax that carry none in a search
# token; dropping them keeps every token a safe quoted prefix.
_FTS_UNSAFE = re.compile(r"[\"*]")


@dataclass(frozen=True)
class DrinkHit:
    id: str
    name: str
    producer_name: str
    category: str


@dataclass(frozen=True)
class ProducerHit:
    id: str
    name: str
    kind: str


@dataclass(frozen=True)
class SearchResults:
    drinks: list[DrinkHit]
    producers: list[ProducerHit]
    queried: bool  # False when the query was empty: don't search, show a prompt


def search_catalog(
    db: Session, query: str, category: str | None = None, tag: str | None = None
) -> SearchResults:
    """Search drinks and producers. Returns drinks + producers, or an empty
    result with queried=False when the query has no searchable content.

    `tag` is a normalized tag name (the caller resolves the raw value); it
    narrows the drink results to drinks carrying the tag."""
    normalized = normalize_name(query)
    if not normalized:
        return SearchResults(drinks=[], producers=[], queried=False)
    if category not in CATEGORIES:
        category = None
    if _fts_ready(db):
        return _search_fts(db, query, category, tag)
    return _search_like(db, normalized, category, tag)


def _fts_ready(db: Session) -> bool:
    """True when the FTS5 indexes exist. The probe doubles as the
    FTS5-availability check: migration 0003 creates the indexes only when
    the build has FTS5, so a missing table means the fallback is due."""
    try:
        db.execute(text("SELECT 1 FROM drinks_fts LIMIT 0"))
    except OperationalError:
        db.rollback()
        return False
    return True


def _search_fts(db: Session, query: str, category: str | None, tag: str | None) -> SearchResults:
    tokens = [token for token in (_FTS_UNSAFE.sub("", part) for part in query.split()) if token]
    if not tokens:
        return SearchResults(drinks=[], producers=[], queried=False)
    match = " ".join(f'"{token}"*' for token in tokens)

    params: dict = {"match": match, "limit": RESULT_LIMIT}
    category_clause = ""
    if category:
        category_clause = "AND d.category = :category"
        params["category"] = category
    tag_clause = ""
    if tag:
        tag_clause = """
               AND EXISTS (SELECT 1 FROM drink_tags dt
                           JOIN tags t ON t.id = dt.tag_id
                           WHERE dt.drink_id = d.id AND t.name_norm = :tag)"""
        params["tag"] = tag
    drink_rows = db.execute(
        text(
            f"""
            SELECT d.id, d.name, p.name, d.category
            FROM drinks_fts
            JOIN drinks d ON d.id = drinks_fts.drink_id
            JOIN producers p ON p.id = d.producer_id
            WHERE drinks_fts MATCH :match
              AND d.active = 1
              AND d.merged_into IS NULL
              {category_clause}
              {tag_clause}
            ORDER BY bm25(drinks_fts)
            LIMIT :limit
            """
        ),
        params,
    )
    producer_rows = db.execute(
        text(
            """
            SELECT p.id, p.name, p.kind
            FROM producers_fts
            JOIN producers p ON p.id = producers_fts.producer_id
            WHERE producers_fts MATCH :match
              AND p.merged_into IS NULL
            ORDER BY bm25(producers_fts)
            LIMIT :limit
            """
        ),
        {"match": match, "limit": RESULT_LIMIT},
    )
    return SearchResults(
        drinks=[DrinkHit(*row) for row in drink_rows],
        producers=[ProducerHit(*row) for row in producer_rows],
        queried=True,
    )


def _search_like(
    db: Session, normalized: str, category: str | None, tag: str | None
) -> SearchResults:
    pattern = "%" + _escape_like(normalized) + "%"
    params: dict = {"pattern": pattern, "limit": RESULT_LIMIT}
    category_clause = ""
    if category:
        category_clause = "AND d.category = :category"
        params["category"] = category
    tag_clause = ""
    if tag:
        tag_clause = """
               AND EXISTS (SELECT 1 FROM drink_tags dt
                           JOIN tags t ON t.id = dt.tag_id
                           WHERE dt.drink_id = d.id AND t.name_norm = :tag)"""
        params["tag"] = tag
    drink_rows = db.execute(
        text(
            f"""
            SELECT d.id, d.name, p.name, d.category
            FROM drinks d
            JOIN producers p ON p.id = d.producer_id
            WHERE d.active = 1
              AND d.merged_into IS NULL
              AND (d.name_norm LIKE :pattern ESCAPE '\\'
                   OR p.name_norm LIKE :pattern ESCAPE '\\')
              {category_clause}
              {tag_clause}
            ORDER BY d.name
            LIMIT :limit
            """
        ),
        params,
    )
    producer_rows = db.execute(
        text(
            """
            SELECT id, name, kind
            FROM producers
            WHERE merged_into IS NULL
              AND name_norm LIKE :pattern ESCAPE '\\'
            ORDER BY name
            LIMIT :limit
            """
        ),
        {"pattern": pattern, "limit": RESULT_LIMIT},
    )
    return SearchResults(
        drinks=[DrinkHit(*row) for row in drink_rows],
        producers=[ProducerHit(*row) for row in producer_rows],
        queried=True,
    )


def _escape_like(value: str) -> str:
    """Escape the LIKE wildcards so a literal query matches literally."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_tags(db: Session, query: str) -> list[Tag]:
    """Tags whose normalized names contain the query — the drink form's
    typeahead (flows.md: create drink). A plain substring, not FTS: tags are
    few and short, and the field suggests, it does not search the catalog."""
    normalized = normalize_name(query)
    if not normalized:
        return []
    pattern = "%" + _escape_like(normalized) + "%"
    return list(
        db.scalars(
            select(Tag)
            .where(Tag.name_norm.like(pattern, escape="\\"))
            .order_by(Tag.name)
            .limit(RESULT_LIMIT)
        )
    )
