"""Check-in domain (design.md §4): rating conversion, the drink resolution
the check-in form uses, and check-in list entries.

Rating: the API and UI speak 0-5 floats in 0.5 increments; storage doubles
them to integers 0-10 (7 == 3.5). 0 is the valid floor ("didn't like it");
NULL means no rating.
"""

import math

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Checkin, Drink, User
from app.util import format_timestamp

# Check-in lists (timeline, profile, drink detail) paginate at this size.
PAGE_SIZE = 20


def checkin_entries(db: Session, checkins: list[Checkin]) -> list[dict]:
    """Render-ready entries for a check-in list: the row, its drink, its
    user (None when the account was deleted — the row renders as the
    "deleted user" placeholder), and the formatted time.

    The distinct drinks and users ride two batched queries, not one lookup per
    row — a list page used to issue up to two queries per check-in (the 0.3.1
    review's N+1). A missing drink or user still resolves to None."""
    drink_ids = {checkin.drink_id for checkin in checkins}
    user_ids = {checkin.user_id for checkin in checkins}
    drinks = (
        {row.id: row for row in db.scalars(select(Drink).where(Drink.id.in_(drink_ids)))}
        if drink_ids
        else {}
    )
    users = (
        {row.id: row for row in db.scalars(select(User).where(User.id.in_(user_ids)))}
        if user_ids
        else {}
    )
    return [
        {
            "checkin": checkin,
            "drink": drinks.get(checkin.drink_id),
            "entry_user": users.get(checkin.user_id),
            "when": format_timestamp(checkin.created_at),
        }
        for checkin in checkins
    ]


def validate_rating(rating: float) -> str | None:
    """Return an error message, or None when valid. NaN is rejected outright:
    every comparison with it is False, so range checks alone miss it (the
    same trap validate_abv documents)."""
    if math.isnan(rating):
        return "Rating must be a number."
    if rating < 0 or rating > 5:
        return "Rating must be between 0 and 5."
    if abs(rating * 2 - round(rating * 2)) > 1e-9:
        return "Rating must be in 0.5 steps."
    return None


def rating_to_stored(rating: float) -> int:
    """Displayed 0-5 float -> stored half-step integer (design.md §4)."""
    return int(round(rating * 2))


def find_drinks_by_name(db: Session, name_norm: str) -> list[Drink]:
    """Active, unmerged drinks with exactly this normalized name — the
    no-JS drink resolution (flows.md: check-in). The caller decides what 0,
    1, or many matches mean."""
    return list(
        db.scalars(
            select(Drink).where(
                Drink.name_norm == name_norm,
                Drink.active == 1,
                Drink.merged_into.is_(None),
            )
        )
    )


def format_rating(stored: int) -> str:
    """Stored half-step integer -> displayed number: 7 -> '3.5', 6 -> '3'
    (flows.md: check-in — number-only display, no star widget)."""
    return f"{stored / 2:g}"


def soft_delete_checkin(db: Session, checkin: Checkin) -> None:
    """Tombstone a check-in (design.md §4: rows are never hard-deleted or
    edited). Commits."""
    checkin.deleted = 1
    db.commit()
