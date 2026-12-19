import uuid
from datetime import datetime

from fastapi.testclient import TestClient

from app.security import (
    LOGIN_FAILURE_WINDOW,
    LOGIN_MAX_FAILURES,
    LoginThrottle,
    hash_password,
    issue_csrf_token,
    verify_csrf_token,
    verify_password,
)
from app.util import new_id, utcnow_iso


def test_password_hashing_roundtrip():
    password_hash = hash_password("password123")
    assert password_hash.startswith("$argon2id$")
    assert verify_password("password123", password_hash)
    assert not verify_password("wrong", password_hash)
    assert not verify_password("password123", "not-a-hash")


def test_csrf_roundtrip():
    assert verify_csrf_token(issue_csrf_token("session-a"), "session-a")


def test_csrf_rejects_tampered_and_malformed_tokens():
    token = issue_csrf_token("session-a")
    nonce, _, signature = token.partition(".")
    flipped = signature[:-1] + ("0" if signature[-1] != "0" else "1")
    assert not verify_csrf_token(f"{nonce}.{flipped}", "session-a")  # tampered signature
    assert not verify_csrf_token(f"{nonce}x.{signature}", "session-a")  # tampered nonce
    assert not verify_csrf_token("", "session-a")
    assert not verify_csrf_token(nonce, "session-a")  # no signature part
    assert not verify_csrf_token("nodotsatall", "session-a")


def test_csrf_token_is_bound_to_its_session():
    token = issue_csrf_token("session-a")
    assert verify_csrf_token(token, "session-a")
    assert not verify_csrf_token(token, "session-b")  # another session
    assert not verify_csrf_token(token, "")  # an anonymous request
    anonymous = issue_csrf_token("")
    assert verify_csrf_token(anonymous, "")
    assert not verify_csrf_token(anonymous, "session-a")  # anonymous token, logged in


def test_uuid7_shape():
    value = uuid.UUID(new_id())
    assert value.version == 7
    assert new_id() != new_id()


def test_utcnow_iso_is_parsable_utc():
    parsed = datetime.fromisoformat(utcnow_iso())
    assert parsed.tzinfo is not None


# --- CSRF binding, end to end (design.md §7) -------------------------------------


def _sign_up(app, extract_csrf, username):
    """A fresh client that completed signup — its own session."""
    client = TestClient(app)
    html = client.get("/signup").text
    response = client.post(
        "/signup",
        data={
            "username": username,
            "password": "password123",
            "display_name": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    return client


def test_a_sign_in_cannot_replay_another_sessions_token(app, extract_csrf):
    """The attack the binding closes: a token harvested under one login does
    not verify on a later one."""
    first = _sign_up(app, extract_csrf, "alpha")
    second = _sign_up(app, extract_csrf, "beta")
    harvested = extract_csrf(first.get("/settings").text)
    response = second.post(
        "/settings/profile",
        data={"display_name": "Hijacked", "csrf_token": harvested},
        follow_redirects=False,
    )
    assert response.status_code == 400
    # The second user's own token still works.
    own = extract_csrf(second.get("/settings").text)
    response = second.post(
        "/settings/profile",
        data={"display_name": "Beta", "csrf_token": own},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_anonymous_token_does_not_verify_once_logged_in(app, signed_up_client, extract_csrf):
    """The anonymous login/signup token stops verifying the moment the browser
    holds a session: signing in does not keep an old form's token alive."""
    anon = TestClient(app)
    anonymous = extract_csrf(anon.get("/login").text)
    response = signed_up_client.post(
        "/logout", data={"csrf_token": anonymous}, follow_redirects=False
    )
    assert response.status_code == 400


def test_the_form_pages_set_an_anonymous_binding_cookie(app):
    """The anonymous forms hand the visitor a binding cookie of their own, so
    their token is bound to a value only their browser holds (design.md §7)."""
    client = TestClient(app)
    assert "threebeers_csrf" in client.get("/login").cookies
    client = TestClient(app)
    assert "threebeers_csrf" in client.get("/signup").cookies


def test_anonymous_csrf_tokens_are_per_visitor(app, extract_csrf):
    """The login-CSRF attack the binding closes: a token harvested from one
    anonymous visitor's form does not verify on another's — an auto-submitting
    third-party form cannot log a victim into the attacker's account."""
    first = TestClient(app)
    second = TestClient(app)
    first_token = extract_csrf(first.get("/login").text)
    second.get("/login")
    response = second.post(
        "/login",
        data={
            "username": "whoever",
            "password": "whatever",
            "next": "",
            "csrf_token": first_token,
        },
        follow_redirects=False,
    )
    assert response.status_code == 400
    # The second visitor's own token does verify: invalid credentials re-render
    # the form (200) rather than answer 400, which is the token's answer.
    own = extract_csrf(second.get("/login").text)
    response = second.post(
        "/login",
        data={
            "username": "whoever",
            "password": "whatever",
            "next": "",
            "csrf_token": own,
        },
        follow_redirects=False,
    )
    assert response.status_code == 200


# --- login throttling --------------------------------------------------------------------


class _FakeClock:
    """A monotonic clock the test rolls by hand."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_throttle_blocks_after_the_limit():
    throttle = LoginThrottle(clock=_FakeClock())
    for _ in range(LOGIN_MAX_FAILURES):
        throttle.record_failure("tester")
    assert throttle.blocked("tester")


def test_throttle_does_not_block_below_the_limit():
    throttle = LoginThrottle(clock=_FakeClock())
    for _ in range(LOGIN_MAX_FAILURES - 1):
        throttle.record_failure("tester")
    assert not throttle.blocked("tester")


def test_throttle_unblocks_when_the_window_rolls_past():
    clock = _FakeClock()
    throttle = LoginThrottle(clock=clock)
    for _ in range(LOGIN_MAX_FAILURES):
        throttle.record_failure("tester")
    assert throttle.blocked("tester")
    clock.now = LOGIN_FAILURE_WINDOW.total_seconds() + 1
    assert not throttle.blocked("tester")


def test_throttle_window_starts_at_the_first_miss():
    # The block is bounded: the window is the one that started at the first
    # miss, and poking a blocked username does not extend it.
    clock = _FakeClock()
    throttle = LoginThrottle(clock=clock)
    for _ in range(LOGIN_MAX_FAILURES):
        throttle.record_failure("tester")  # all at t=0: the window starts here
    assert throttle.blocked("tester")
    clock.now = 10 * 60
    throttle.record_failure("tester")  # a poke inside the live window stacks
    assert throttle.blocked("tester")
    clock.now = LOGIN_FAILURE_WINDOW.total_seconds() + 1
    assert not throttle.blocked("tester")  # first miss + window: lifted


def test_throttle_reset_clears_the_counter():
    throttle = LoginThrottle(clock=_FakeClock())
    for _ in range(LOGIN_MAX_FAILURES):
        throttle.record_failure("tester")
    throttle.reset("tester")
    assert not throttle.blocked("tester")


def test_throttle_counters_are_per_username():
    throttle = LoginThrottle(clock=_FakeClock())
    for _ in range(LOGIN_MAX_FAILURES):
        throttle.record_failure("tester")
    assert throttle.blocked("tester")
    assert not throttle.blocked("other")
