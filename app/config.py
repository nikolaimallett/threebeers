"""Configuration via environment variables (design.md §7)."""

import os
from dataclasses import dataclass
from functools import lru_cache

DEFAULT_DB_PATH = "./data/threebeers.db"

# Signup is open unless explicitly closed: THREEBEERS_ALLOW_SIGNUP exists only
# to close it (design.md §7), so any explicit falsy value closes signup.
_FALSY_VALUES = {"0", "false", "no", "off"}


class ConfigError(Exception):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    secret_key: str | None
    db_path: str
    base_url: str | None
    signup_open: bool
    admin_user: str | None

    @property
    def secure_cookies(self) -> bool:
        """Mark session cookies Secure only when the instance is https, so
        plain-http local development keeps working."""
        return self.base_url is not None and self.base_url.startswith("https://")


def _signup_open(raw: str | None) -> bool:
    if raw is None:
        return True
    return raw.strip().lower() not in _FALSY_VALUES


def _normalized(raw: str | None) -> str | None:
    """Usernames are stored lowercased (design.md §4): normalize before
    comparing."""
    value = (raw or "").strip().lower()
    return value or None


@lru_cache
def get_settings() -> Settings:
    return Settings(
        secret_key=os.environ.get("THREEBEERS_SECRET_KEY") or None,
        db_path=os.environ.get("THREEBEERS_DB_PATH", DEFAULT_DB_PATH),
        base_url=os.environ.get("THREEBEERS_BASE_URL") or None,
        signup_open=_signup_open(os.environ.get("THREEBEERS_ALLOW_SIGNUP")),
        admin_user=_normalized(os.environ.get("THREEBEERS_ADMIN_USER")),
    )
