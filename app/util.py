"""ID and timestamp helpers (design.md §4: TEXT ids using the UUIDv7 scheme;
UTC ISO 8601 timestamps)."""

import secrets
import time
import uuid
from datetime import UTC, datetime


def new_id() -> str:
    """UUIDv7 (time-ordered, 62 random bits) rendered as TEXT."""
    timestamp_ms = int(time.time() * 1000)
    rand_a = secrets.randbits(12)
    rand_b = secrets.randbits(62)
    value = (timestamp_ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76  # version 7
    value |= rand_a << 64
    value |= 0b10 << 62  # RFC 9562 variant
    value |= rand_b
    return str(uuid.UUID(int=value))


def to_iso(moment: datetime) -> str:
    """UTC ISO 8601 with fixed width, so TEXT timestamps sort
    lexicographically == chronologically."""
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def utcnow_iso() -> str:
    return to_iso(datetime.now(UTC))


def format_timestamp(iso: str) -> str:
    """Render a stored UTC timestamp for display: '2026-12-12 12:53 UTC'."""
    return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M UTC")


def parse_page(raw: str) -> int:
    """1-based page number from a query string; garbage falls back to 1."""
    try:
        return max(1, int(raw))
    except ValueError:
        return 1
