"""Check-in domain (design.md §4): rating conversion, the drink resolution
the check-in form uses, and check-in list entries.

Rating: the API and UI speak 0-5 floats in 0.5 increments; storage doubles
them to integers 0-10 (7 == 3.5). 0 is the valid floor ("didn't like it");
NULL means no rating.
"""

import logging
import math
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Checkin, Drink, Photo, User
from app.util import format_timestamp

# Check-in lists (timeline, profile, drink detail) paginate at this size.
PAGE_SIZE = 20


def checkin_entries(db: Session, checkins: list[Checkin]) -> list[dict]:
    """Render-ready entries for a check-in list: the row, its drink, its
    user (None when the account was deleted — the row renders as the
    "deleted user" placeholder), its photos, and the formatted time."""
    checkin_ids = [checkin.id for checkin in checkins]
    photos_by_checkin: dict[str, list[Photo]] = {}
    if checkin_ids:
        photo_rows = db.scalars(
            select(Photo)
            .where(Photo.checkin_id.in_(checkin_ids))
            .order_by(Photo.created_at, Photo.id)
        )
        for photo in photo_rows:
            photos_by_checkin.setdefault(photo.checkin_id, []).append(photo)
    return [
        {
            "checkin": checkin,
            "drink": db.get(Drink, checkin.drink_id),
            "entry_user": db.get(User, checkin.user_id),
            "photos": photos_by_checkin.get(checkin.id, []),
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


def soft_delete_checkin(db: Session, checkin: Checkin) -> list[tuple[str, str]]:
    """Tombstone a check-in and remove its photo rows (design.md §4: rows are
    never hard-deleted or edited; flows.md: photo files are removed on
    delete). Commits, then returns the (path, thumb_path) pairs whose files
    the caller must delete — the rows are gone, so the paths have to be
    captured first. Shared by the HTML delete route and the API, so the two
    can't drift."""
    checkin.deleted = 1
    photo_rows = list(db.scalars(select(Photo).where(Photo.checkin_id == checkin.id)))
    paths = [(photo.path, photo.thumb_path) for photo in photo_rows]
    for photo in photo_rows:
        db.delete(photo)
    db.commit()
    return paths


def remove_checkin_photo_files(photos_dir: Path, paths: list[tuple[str, str]]) -> None:
    """Delete the stored files behind a soft-deleted check-in. Best effort:
    a file that is already gone or unwritable is logged, not raised — the
    tombstone has committed either way."""
    for path, thumb_path in paths:
        for relative in (path, thumb_path):
            try:
                (photos_dir.parent / relative).unlink(missing_ok=True)
            except OSError:
                logging.getLogger(__name__).warning(
                    "Could not remove photo file %s", relative
                )
