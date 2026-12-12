"""User input validation (flows.md: signup)."""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import User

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
