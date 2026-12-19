"""Password hashing, server-side sessions, CSRF, and login throttling
(design.md §4, §7, §10)."""

import hashlib
import hmac
import secrets
import time
from collections.abc import Callable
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
# Signed token: <nonce>.<hmac-sha256(secret, binding + "." + nonce)>, rendered
# as a hidden form field. The binding is the session that asked for it, or —
# for the anonymous login and signup forms — a per-visitor random cookie: a
# token issued for one session or visitor does not verify on another, so one
# harvested under a login cannot ride a later one, and one harvested from an
# anonymous form cannot force a login or signup on another visitor. Binding
# values are UUIDs, hex nonces, or hex cookie values — none carries a dot — so
# the dot-joined signing input cannot be re-split between the two parts.


def _csrf_signature(nonce: str, binding: str) -> str:
    secret = (get_settings().secret_key or "").encode()
    return hmac.new(secret, f"{binding}.{nonce}".encode(), hashlib.sha256).hexdigest()


def issue_csrf_token(binding: str) -> str:
    """A token bound to `binding` — the caller's session cookie, its anonymous
    cookie, or "" when the caller carries neither."""
    nonce = secrets.token_hex(16)
    return f"{nonce}.{_csrf_signature(nonce, binding)}"


def verify_csrf_token(token: str, binding: str) -> bool:
    nonce, _, signature = token.partition(".")
    if not nonce or not signature:
        return False
    return hmac.compare_digest(signature, _csrf_signature(nonce, binding))


CSRF_ANON_COOKIE_NAME = "threebeers_csrf"
# The request.state key carrying a generated binding from the form page's
# route logic to the template render: at render time the cookie does not yet
# exist on the request, and the render and the response cookie must agree.
CSRF_ANON_STATE_KEY = "csrf_anon_binding"
# The anonymous binding cookie outlives any realistic form-dwell time; a day
# bounds how long a harvested binding counts without a session to fall back
# on. It is read server-side only, so it is HttpOnly like the session cookie.
CSRF_ANON_MAX_AGE = timedelta(days=1)


def csrf_binding(request: Request) -> str:
    """The string a CSRF token is bound to: the request's session cookie when
    it carries one, otherwise a binding its form page generated (carried on
    request.state), otherwise its anonymous cookie, "" when it carries none of
    those (a caller that never rendered a form)."""
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if session_id is not None:
        return session_id
    generated = getattr(request.state, CSRF_ANON_STATE_KEY, None)
    if generated is not None:
        return generated
    anon = request.cookies.get(CSRF_ANON_COOKIE_NAME)
    if anon is not None:
        return anon
    return ""


def anonymous_csrf_binding(request: Request) -> tuple[str, bool]:
    """The binding the anonymous form pages render their token against, and
    whether the page must hand it to the visitor as a cookie. A caller that
    already carries a session or an anonymous cookie keeps it; an anonymous
    one gets a freshly generated value, stashed on request.state so the
    render — which runs before the response exists — and the response cookie
    agree."""
    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    anon = request.cookies.get(CSRF_ANON_COOKIE_NAME)
    if session_id is not None or anon is not None:
        return csrf_binding(request), False
    fresh = secrets.token_hex(32)
    setattr(request.state, CSRF_ANON_STATE_KEY, fresh)
    return fresh, True


def set_anonymous_csrf_cookie(response: Response, binding: str, *, secure: bool) -> None:
    """Hand the visitor the anonymous binding cookie — the form pages call it
    only when they generated the binding (an existing cookie needs no set)."""
    response.set_cookie(
        CSRF_ANON_COOKIE_NAME,
        binding,
        max_age=int(CSRF_ANON_MAX_AGE.total_seconds()),
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )


# --- login throttling ---------------------------------------------------------------
# Failed-login counters per username, in-process (design.md §7: one container, no
# background tasks): a username that misses too many times inside the window waits
# out the rest of it. The counters live in memory — a restart clears them, which
# only loosens the throttle, never locks anyone out.
#
# There is no per-IP counter on purpose: the documented deployment reaches the app
# through a reverse proxy (design.md §7, README), so the direct peer is the proxy
# for every request — a per-IP limit would lock out the whole instance and hand
# anyone on the internet a lockout DoS. With a handful of accounts, the per-
# username limit stops spraying too: every username misses or not, the counters
# answer alike, so nothing reveals which ones exist.


LOGIN_MAX_FAILURES = 5
LOGIN_FAILURE_WINDOW = timedelta(minutes=15)

# A spray of unknown usernames must not grow the counters without bound; the
# expired ones are dropped once the tracked keys pile up past this.
_LOGIN_TRACKED_LIMIT = 512


def _window_seconds() -> float:
    """The window in seconds, read at call time so the constants stay the one
    source of truth."""
    return LOGIN_FAILURE_WINDOW.total_seconds()


class LoginThrottle:
    """Failed-login counters per normalized username.

    A username that misses `LOGIN_MAX_FAILURES` times inside the window is
    blocked until the window that started at its first miss rolls past; a
    success resets its counter. The window never extends while it is live —
    a blocked username cannot be kept blocked by poking it, so the lockout is
    bounded. The clock is injectable so tests can roll the window."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        # username -> (window start, misses inside the window)
        self._failures: dict[str, tuple[float, int]] = {}

    def blocked(self, username: str) -> bool:
        """True while the username has missed too many times inside the
        window."""
        entry = self._failures.get(username)
        if entry is None:
            return False
        start, misses = entry
        if self._clock() - start >= _window_seconds():
            # The window rolled past: the counter is gone.
            self._failures.pop(username, None)
            return False
        return misses >= LOGIN_MAX_FAILURES

    def record_failure(self, username: str) -> None:
        """Count a miss. A miss inside the live window stacks; the first miss
        (or the first after the window rolled) starts a new one."""
        now = self._clock()
        window = _window_seconds()
        entry = self._failures.get(username)
        if entry is not None and now - entry[0] < window:
            self._failures[username] = (entry[0], entry[1] + 1)
        else:
            self._failures[username] = (now, 1)
        if len(self._failures) > _LOGIN_TRACKED_LIMIT:
            self._forget_expired(now, window)

    def reset(self, username: str) -> None:
        """A success clears the username's counter."""
        self._failures.pop(username, None)

    def reset_all(self) -> None:
        """Clear every counter (the test suite; nothing else needs it)."""
        self._failures.clear()

    def _forget_expired(self, now: float, window: float) -> None:
        self._failures = {
            username: entry
            for username, entry in self._failures.items()
            if now - entry[0] < window
        }


login_throttle = LoginThrottle()
