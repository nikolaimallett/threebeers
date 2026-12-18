"""Password hashing, server-side sessions, and CSRF (design.md §4, §7, §10)."""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

from argon2 import PasswordHasher, Type
from argon2.exceptions import Argon2Error
from fastapi import Request, Response
from sqlalchemy import delete
from sqlalchemy.orm import Session as DbSession

from app.config import get_settings
from app.models import Session, User
from app.util import new_id, to_iso, utcnow_iso

SESSION_COOKIE_NAME = "threebeers_session"
# The session middleware resolves the request's session once and stashes the
# logged-in user's id here, so get_current_user reuses it instead of looking
# the session up again — one sessions-table touch per request, not two.
SESSION_USER_STATE_KEY = "session_user_id"
SESSION_LIFETIME = timedelta(days=30)

_hasher = PasswordHasher(type=Type.ID)


# --- passwords ------------------------------------------------------------------


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (Argon2Error, ValueError):
        # Wrong password, or a hash we cannot parse — both mean "no".
        return False


# --- sessions -------------------------------------------------------------------


def create_session(db: DbSession, user_id: str) -> Session:
    """Add a session row for the user. Does *not* commit — the caller commits so
    that user creation and auto-login happen atomically."""
    now = datetime.now(UTC)
    session = Session(
        id=new_id(),
        user_id=user_id,
        created_at=utcnow_iso(),
        expires_at=to_iso(now + SESSION_LIFETIME),
    )
    db.add(session)
    return session


def destroy_session(db: DbSession, session_id: str) -> None:
    """Delete a session row if it exists (logout, expired cleanup, fixation
    protection). Commits."""
    session = db.get(Session, session_id)
    if session is not None:
        db.delete(session)
        db.commit()


def destroy_other_sessions(db: DbSession, user_id: str, *, keep_session_id: str | None) -> None:
    """Delete all of a user's sessions except `keep_session_id` — used on
    password change (flows.md: account settings). Does *not* commit; the
    caller commits so the password update and the deletions land in one
    transaction."""
    stmt = delete(Session).where(Session.user_id == user_id)
    if keep_session_id is not None:
        stmt = stmt.where(Session.id != keep_session_id)
    db.execute(stmt)


def get_session(db: DbSession, session_id: str) -> Session | None:
    """Look up a session and extend its expiry (30-day sliding window). Expired
    rows are deleted lazily when touched — no background task (flows.md)."""
    session = db.get(Session, session_id)
    if session is None:
        return None
    if session.expires_at <= utcnow_iso():
        destroy_session(db, session_id)
        return None
    session.expires_at = to_iso(datetime.now(UTC) + SESSION_LIFETIME)
    db.commit()
    return session


def get_current_user(request: Request, db: DbSession) -> User | None:
    """The logged-in user, or None. The session middleware resolves the
    request's session once and stashes the user id on request.state; this
    reuses it, so a request touches the sessions table once. A request the
    middleware did not cover (no session cookie) resolves here."""
    user_id = getattr(request.state, SESSION_USER_STATE_KEY, None)
    if user_id is not None:
        return db.get(User, user_id)
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if session_id is None:
        return None
    session = get_session(db, session_id)
    if session is None:
        return None
    return db.get(User, session.user_id)


def set_session_cookie(response: Response, session_id: str, *, secure: bool) -> None:
    response.set_cookie(
        SESSION_COOKIE_NAME,
        session_id,
        max_age=int(SESSION_LIFETIME.total_seconds()),
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )


# --- CSRF -----------------------------------------------------------------------
# Signed token: <nonce>.<hmac-sha256(secret, session_id + "." + nonce)>, rendered
# as a hidden form field. Bound to the session that asked for it ("" for an
# anonymous request — the login and signup forms): a token issued for one
# session does not verify on another, so one harvested under a login cannot
# ride a later one. Session ids are UUIDs and nonces hex, so the dot-joined
# signing input cannot be re-split between the two parts.


def _csrf_signature(nonce: str, session_id: str) -> str:
    secret = (get_settings().secret_key or "").encode()
    return hmac.new(secret, f"{session_id}.{nonce}".encode(), hashlib.sha256).hexdigest()


def issue_csrf_token(session_id: str) -> str:
    """A token bound to `session_id` — the request's session cookie value, or
    "" when the request carries no session."""
    nonce = secrets.token_hex(16)
    return f"{nonce}.{_csrf_signature(nonce, session_id)}"


def verify_csrf_token(token: str, session_id: str) -> bool:
    nonce, _, signature = token.partition(".")
    if not nonce or not signature:
        return False
    return hmac.compare_digest(signature, _csrf_signature(nonce, session_id))
