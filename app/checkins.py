"""Check-in domain (design.md §4): rating conversion and the drink resolution
the check-in form uses.

Rating: the API and UI speak 0-5 floats in 0.5 increments; storage doubles
them to integers 0-10 (7 == 3.5). 0 is the valid floor ("didn't like it");
NULL means no rating.
"""

import math

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Drink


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
