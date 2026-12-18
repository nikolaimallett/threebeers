"""Catalog domain (design.md §4): name normalization, name slugs, the
centralized dedupe routine, category/kind validation, and the drink/producer
pages' check-in stats.

The dedupe checks live here — and ONLY here — so create/merge/sync/import all
call the same routine and the M5 barcode criterion is a one-place change
(design.md §4, flows.md: create drink / create producer).
"""

import math
import re
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Checkin, Drink, Producer, Tag
from app.util import new_id, utcnow_iso

CATEGORIES = ("beer", "cider", "wine", "mead", "spirits", "pop")
PRODUCER_KINDS = (
    "brewery",
    "cidery",
    "winery",
    "meadery",
    "distillery",
    "popmaker",
    "other",
)

# Recorded decision: the docs specify no name cap; 128 keeps rows sane.
NAME_MAX_LENGTH = 128

# Recorded decisions (flows.md specifies no bounds): ABV is a percentage —
# 0.0 is valid (non-alcoholic), and the cap sits above the strongest
# commercial spirits (absinthe, ~89%) so real products fit while typo-scale
# values (550 for 55.0) are caught. A vintage is a year: plausible vintages
# do not predate the year 1000, and a release at most one year ahead exists
# (wine futures).
ABV_MAX = 100.0
VINTAGE_MIN = 1000

_PUNCTUATION = re.compile(r"[^\w\s]", re.UNICODE)


def normalize_name(raw: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace (design.md §4:
    name_norm)."""
    return " ".join(_PUNCTUATION.sub("", raw.lower()).split())


def name_slug(name: str) -> str:
    """The URL slug for a catalog name: the normalized name with spaces as
    hyphens. Names contain no hyphens (punctuation is stripped), so the
    mapping is injective and needs no stored column. Idempotent on an
    already-normalized name, so it works on raw names and name_norm alike."""
    return normalize_name(name).replace(" ", "-")


def find_duplicate_drink(db: Session, producer_id: str, name_norm: str) -> Drink | None:
    """The ONE dedupe routine for drinks: one active drink per
    (producer, name_norm), enforced in application code (design.md §4)."""
    return db.scalar(
        select(Drink).where(
            Drink.producer_id == producer_id,
            Drink.name_norm == name_norm,
            Drink.active == 1,
        )
    )


def find_duplicate_producer(db: Session, name_norm: str) -> Producer | None:
    """The ONE dedupe routine for producers: an existing live producer with
    the same normalized name. Merged producers do not block the name."""
    return db.scalar(
        select(Producer).where(
            Producer.name_norm == name_norm,
            Producer.merged_into.is_(None),
        )
    )


def find_live_drink_by_slug(db: Session, slug: str) -> list[Drink]:
    """Active, unmerged drinks whose slug is this. One per producer with
    that drink name — the list can hold more than one: a bare slug is
    ambiguous when two producers share the name."""
    return list(
        db.scalars(
            select(Drink).where(
                func.replace(Drink.name_norm, " ", "-") == slug,
                Drink.active == 1,
                Drink.merged_into.is_(None),
            )
        )
    )


def find_live_producer_by_slug(db: Session, slug: str) -> Producer | None:
    """The live producer with this slug — one per normalized name (the
    dedupe rule), so at most one row."""
    return db.scalar(
        select(Producer).where(
            func.replace(Producer.name_norm, " ", "-") == slug,
            Producer.merged_into.is_(None),
        )
    )


def find_live_producer_by_name(db: Session, name_norm: str) -> Producer | None:
    """The live producer with this normalized name — at most one (the dedupe
    rule), so the drink form's typed-name fallback never has an ambiguity
    branch (flows.md: create drink)."""
    return db.scalar(
        select(Producer).where(
            Producer.name_norm == name_norm,
            Producer.merged_into.is_(None),
        )
    )


# --- tags ----------------------------------------------------------------------


def clean_tag_names(names: Iterable[str]) -> list[str]:
    """The tag names of a submission: stripped, empties dropped (a name that
    normalizes to nothing carries no descriptor), deduped case-insensitively,
    order preserved."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for name in names:
        stripped = name.strip()
        normalized = normalize_name(stripped)
        if normalized and normalized not in seen:
            seen.add(normalized)
            cleaned.append(stripped)
    return cleaned


def _resolve_tags_once(db: Session, names: list[str], created_by: str) -> list[Tag]:
    tags: list[Tag] = []
    for name in names:
        normalized = normalize_name(name)
        tag = db.scalar(select(Tag).where(Tag.name_norm == normalized))
        if tag is None:
            tag = Tag(
                id=new_id(),
                name=name.strip(),
                name_norm=normalized,
                created_by=created_by,
                created_at=utcnow_iso(),
            )
            db.add(tag)
        tags.append(tag)
    # Flush here, before the caller's row: a tag name a concurrent create
    # committed in the meantime surfaces as an integrity error at the retry
    # below, not as a duplicate row.
    db.flush()
    return tags


def resolve_tags(db: Session, names: list[str], created_by: str) -> list[Tag]:
    """Resolve tag names to rows, creating the ones that do not exist yet:
    one tag per normalized name (the same dedupe intent producers carry), so
    a suggested-and-typed name that matches nothing becomes a new tag.

    The lookup-and-create is not atomic, and the unique index (design.md §4)
    is the last line of defense: a concurrent create that committed the same
    name between our lookup and our flush makes the flush fail, and one
    retry — its lookup now finding the winner — settles it. A second collision
    re-raises; the caller's error handler logs it."""
    try:
        return _resolve_tags_once(db, names, created_by)
    except IntegrityError:
        db.rollback()
        return _resolve_tags_once(db, names, created_by)


def find_tag_by_norm(db: Session, name_norm: str) -> Tag | None:
    """The tag with this normalized name — at most one (the dedupe rule), so
    a `?tag=` filter value resolves to a row or to nothing."""
    return db.scalar(select(Tag).where(Tag.name_norm == name_norm))


# --- drink page stats ----------------------------------------------------------------


def drink_checkin_stats(db: Session, drink_id: str) -> tuple[int, float | None]:
    """(live check-in count, average displayed rating or None when no
    check-in is rated). Deleted check-ins count nowhere (flows.md: drink
    stats recalculate on delete)."""
    checkin_count = db.scalar(
        select(func.count())
        .select_from(Checkin)
        .where(Checkin.drink_id == drink_id, Checkin.deleted == 0)
    )
    avg_stored = db.scalar(
        select(func.avg(Checkin.rating)).where(
            Checkin.drink_id == drink_id,
            Checkin.deleted == 0,
            Checkin.rating.isnot(None),
        )
    )
    avg = round(avg_stored / 2, 2) if avg_stored is not None else None
    return checkin_count or 0, avg


def producer_checkin_stats(db: Session, producer_id: str) -> tuple[int, float | None]:
    """(rated check-in count, average displayed rating or None when nothing
    is rated) pooled over the producer's live drinks: live check-ins with a
    rating on active, unmerged drinks. Deleted check-ins, unrated check-ins,
    and other producers' drinks count nowhere (flows.md: producer detail)."""
    count, avg_stored = db.execute(
        select(func.count(), func.avg(Checkin.rating))
        .select_from(Checkin)
        .join(Drink, Drink.id == Checkin.drink_id)
        .where(
            Drink.producer_id == producer_id,
            Drink.active == 1,
            Drink.merged_into.is_(None),
            Checkin.deleted == 0,
            Checkin.rating.isnot(None),
        )
    ).one()
    avg = round(avg_stored / 2, 2) if avg_stored is not None else None
    return count or 0, avg


def validate_name(raw: str) -> str | None:
    """Return an error message, or None when valid."""
    if not raw.strip():
        return "Name is required."
    if len(raw.strip()) > NAME_MAX_LENGTH:
        return f"Name must be at most {NAME_MAX_LENGTH} characters."
    if not normalize_name(raw):
        return "Name must contain letters or numbers."
    return None


def validate_category(raw: str) -> str | None:
    if raw not in CATEGORIES:
        return "Pick a category."
    return None


def validate_kind(raw: str) -> str | None:
    if raw not in PRODUCER_KINDS:
        return "Pick a kind."
    return None


def validate_abv(abv: float) -> str | None:
    """Return an error message, or None when valid. NaN is rejected outright:
    every comparison with it is False, so range checks alone miss it."""
    if math.isnan(abv):
        return "ABV must be a number."
    if abv < 0:
        return "ABV cannot be negative."
    if abv > ABV_MAX:
        return f"ABV must be at most {ABV_MAX:g}%."
    return None


def validate_vintage(vintage: int) -> str | None:
    """Return an error message, or None when valid."""
    latest = datetime.now(UTC).year + 1
    if vintage < VINTAGE_MIN:
        return f"Vintage must be {VINTAGE_MIN} or later."
    if vintage > latest:
        return f"Vintage must be at most {latest}."
    return None
