"""Catalog domain (design.md §4): name normalization, the centralized dedupe
routine, and category/kind validation.

The dedupe checks live here — and ONLY here — so create/merge/sync/import all
call the same routine and the M5 barcode criterion is a one-place change
(design.md §4, flows.md: create drink / create producer).
"""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Drink, Producer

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

_PUNCTUATION = re.compile(r"[^\w\s]", re.UNICODE)


def normalize_name(raw: str) -> str:
    """Lowercase, strip punctuation, collapse whitespace (design.md §4:
    name_norm)."""
    return " ".join(_PUNCTUATION.sub("", raw.lower()).split())


def live_producers(db: Session) -> list[Producer]:
    """Producers offered for selection: live rows only (merged_into IS NULL —
    producers have no active column), sorted by name."""
    return list(
        db.scalars(select(Producer).where(Producer.merged_into.is_(None)).order_by(Producer.name))
    )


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
