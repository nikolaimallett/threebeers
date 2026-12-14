"""User domain (flows.md: signup, profile): input validation, the admin
bootstrap, and the profile stats + activity grid."""

import re
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Checkin, User

USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 32
USERNAME_PATTERN = re.compile(r"^[a-z0-9_]{3,32}$")

PASSWORD_MIN_LENGTH = 8
PASSWORD_MAX_LENGTH = 128

DISPLAY_NAME_MAX_LENGTH = 64


def normalize_username(raw: str) -> str:
    """Usernames are stored lowercased (design.md §4): normalize before
    validating so typed uppercase is accepted."""
    return raw.strip().lower()


def validate_username(raw: str) -> str | None:
    """Return an error message, or None when valid."""
    normalized = normalize_username(raw)
    if not normalized:
        return "Username is required."
    if not USERNAME_PATTERN.match(normalized):
        return (
            f"Username must be {USERNAME_MIN_LENGTH}-{USERNAME_MAX_LENGTH} characters: "
            "lowercase letters, numbers, and underscores."
        )
    return None


def username_taken(db: Session, normalized: str) -> bool:
    return db.scalar(select(User.id).where(User.username == normalized)) is not None


def bootstrap_admin(db: Session, username: str | None) -> None:
    """Make the user named by THREEBEERS_ADMIN_USER an admin (design.md §7).
    Additive and idempotent — it never demotes, and a name that matches no
    user is a no-op. Commits."""
    if not username:
        return
    user = db.scalar(select(User).where(User.username == username))
    if user is not None and not user.is_admin:
        user.is_admin = 1
        db.commit()


def validate_password(raw: str) -> str | None:
    if not raw:
        return "Password is required."
    if len(raw) < PASSWORD_MIN_LENGTH:
        return f"Password must be at least {PASSWORD_MIN_LENGTH} characters."
    if len(raw) > PASSWORD_MAX_LENGTH:
        return f"Password must be at most {PASSWORD_MAX_LENGTH} characters."
    return None


def validate_display_name(raw: str) -> str | None:
    if len(raw.strip()) > DISPLAY_NAME_MAX_LENGTH:
        return f"Display name must be at most {DISPLAY_NAME_MAX_LENGTH} characters."
    return None


# --- profile (flows.md: profile) ------------------------------------------------------

# The activity grid is plain HTML/CSS so pages work with JS disabled: one
# column per week, one row per weekday, cells shaded by check-in count. The
# window is the 52 weeks back from today (recorded decision: flows.md
# specifies the grid, not its window); days are UTC — timestamps are UTC by
# design.
GRID_WEEKS = 52


def profile_stats(db: Session, user_id: str) -> tuple[int, int]:
    """(check-in count, unique drink count) over live check-ins — deleted
    check-ins are tombstones and count nowhere (flows.md: drink stats
    recalculate on delete)."""
    checkin_count = db.scalar(
        select(func.count())
        .select_from(Checkin)
        .where(Checkin.user_id == user_id, Checkin.deleted == 0)
    )
    drink_count = db.scalar(
        select(func.count(func.distinct(Checkin.drink_id)))
        .select_from(Checkin)
        .where(Checkin.user_id == user_id, Checkin.deleted == 0)
    )
    return checkin_count or 0, drink_count or 0


def activity_grid(db: Session, user_id: str) -> list[list[dict | None]]:
    """Weekday rows of week cells, Monday-first, ending with the current
    week: seven rows (Mon-Sun), one column per week — the GitHub-style
    shape flows.md names, wide and short instead of a tall column. Each
    in-window cell is {"level": 0-3, "title": str | None}; days outside
    the window are None placeholders."""
    # The same clock the counts use: created_at is stored as UTC ISO
    # (design.md §4), so the window must be UTC too or a check-in logged
    # near midnight lands outside it.
    today = datetime.now(UTC).date()
    start = today - timedelta(days=GRID_WEEKS * 7 - 1)
    start -= timedelta(days=start.weekday())  # align to a Monday
    end = today + timedelta(days=6 - today.weekday())  # through Sunday

    counts = _checkin_counts(db, user_id, start, today)

    rows: list[list[dict | None]] = [[] for _ in range(7)]
    day = start
    while day <= end:
        if day < start or day > today:
            cell = None
        else:
            count = counts.get(day, 0)
            cell = {"level": _level(count), "title": _title(day, count)}
        rows[day.weekday()].append(cell)
        day += timedelta(days=1)
    return rows


def _checkin_counts(db: Session, user_id: str, start: date, end: date) -> dict[date, int]:
    """Check-ins per day. created_at is fixed-width ISO, so the date is
    always its first 10 characters — no SQL date-parsing quirks."""
    rows = db.execute(
        select(func.substr(Checkin.created_at, 1, 10), func.count())
        .where(
            Checkin.user_id == user_id,
            Checkin.deleted == 0,
            func.substr(Checkin.created_at, 1, 10) >= start.isoformat(),
            func.substr(Checkin.created_at, 1, 10) <= end.isoformat(),
        )
        .group_by(func.substr(Checkin.created_at, 1, 10))
    )
    return {date.fromisoformat(day): count for day, count in rows}


def _level(count: int) -> int:
    """Intensity buckets: 0 / 1-2 / 3-5 / 6+."""
    if count <= 0:
        return 0
    if count <= 2:
        return 1
    if count <= 5:
        return 2
    return 3


def _title(day: date, count: int) -> str | None:
    if not count:
        return None
    return f"{day.isoformat()}: {count} check-in{'s' if count != 1 else ''}"
