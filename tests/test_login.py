import re

import pytest
from sqlalchemy import func, select

from app.models import Session, User
from app.security import LOGIN_MAX_FAILURES, issue_csrf_token


def _error_text(html: str) -> str | None:
    match = re.search(r'<p class="error"[^>]*>([^<]+)</p>', html)
    return match.group(1) if match else None


def test_login_form_renders(client):
    response = client.get("/login")
    assert response.status_code == 200
    assert 'name="username"' in response.text
    assert 'name="password"' in response.text
    assert 'name="next"' in response.text
    assert 'name="csrf_token"' in response.text
    assert 'href="/signup"' in response.text


def test_login_happy_path(client, db, existing_user, log_in):
    response = log_in("tester", "password123")
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    assert db.scalar(select(Session)) is not None
    set_cookie = "; ".join(response.headers.get_list("set-cookie")).lower()
    assert "threebeers_session=" in set_cookie
    assert "Welcome, tester." in client.get("/").text


def test_login_username_is_case_insensitive(client, db, existing_user, log_in):
    response = log_in("TESTER", "password123")
    assert response.status_code == 303
    assert db.scalar(select(Session)) is not None


def test_login_wrong_password(client, db, existing_user, log_in):
    response = log_in("tester", "wrongpass", next="/somewhere")
    assert response.status_code == 200
    assert "Invalid username or password." in response.text
    assert 'name="username" value="tester"' in response.text  # username preserved
    assert 'name="next" value="/somewhere"' in response.text
    assert "wrongpass" not in response.text  # password never echoed
    assert db.scalar(select(func.count()).select_from(Session)) == 0


def test_login_unknown_user_gets_identical_error(client, db, existing_user, log_in):
    wrong_password = log_in("tester", "wrongpass")
    unknown_user = log_in("nobody", "password123")
    assert wrong_password.status_code == 200
    assert unknown_user.status_code == 200
    # Never reveal which was wrong — identical messages.
    assert _error_text(wrong_password.text) == _error_text(unknown_user.text)
    assert _error_text(unknown_user.text) == "Invalid username or password."
    assert db.scalar(select(func.count()).select_from(Session)) == 0


def test_login_throttles_repeated_misses(client, db, existing_user, log_in):
    # The misses stack up to the limit, each still answered with the plain
    # invalid-credentials error.
    for _ in range(LOGIN_MAX_FAILURES):
        response = log_in("tester", "wrongpass")
        assert response.status_code == 200
        assert "Invalid username or password." in response.text
    # The username is blocked: the right password no longer answers it, and
    # no session is issued.
    response = log_in("tester", "password123")
    assert response.status_code == 200
    assert "Too many attempts. Try again later." in response.text
    assert db.scalar(select(func.count()).select_from(Session)) == 0


def test_login_throttle_does_not_reveal_which_usernames_exist(client, db, existing_user, log_in):
    # A blocked unknown username answers the same as a blocked real one: the
    # counters run for every username, existing or not.
    for _ in range(LOGIN_MAX_FAILURES):
        log_in("nobody", "wrongpass")
    blocked_unknown = log_in("nobody", "password123")
    for _ in range(LOGIN_MAX_FAILURES):
        log_in("tester", "wrongpass")
    blocked_known = log_in("tester", "password123")
    assert _error_text(blocked_unknown.text) == _error_text(blocked_known.text)
    assert _error_text(blocked_known.text) == "Too many attempts. Try again later."


def test_login_success_clears_the_counter(client, db, existing_user, log_in, extract_csrf):
    # A miss below the limit does not block; a success wipes the counter, so
    # the next miss starts a fresh window.
    for _ in range(LOGIN_MAX_FAILURES - 1):
        log_in("tester", "wrongpass")
    response = log_in("tester", "password123")
    assert response.status_code == 303

    # Log out, so the next submissions are misses again, not a logged-in
    # redirect.
    html = client.get("/").text
    client.post("/logout", data={"csrf_token": extract_csrf(html)}, follow_redirects=False)

    for _ in range(LOGIN_MAX_FAILURES - 1):
        log_in("tester", "wrongpass")
    response = log_in("tester", "password123")
    assert response.status_code == 303  # the success reset cleared the miss


def test_login_csrf_failures(client, existing_user):
    for token in (None, "", "garbage"):
        data = {"username": "tester", "password": "password123"}
        if token is not None:
            data["csrf_token"] = token
        response = client.post("/login", data=data)
        assert response.status_code == 400


def test_login_next_is_honored(client, db, existing_user, log_in):
    response = log_in("tester", "password123", next="/drinks")
    assert response.status_code == 303
    assert response.headers["location"] == "/drinks"


@pytest.mark.parametrize(
    "target",
    [
        "//evil.example",
        "http://evil.example",
        "/\\evil.example",
        "",
        # Browsers strip TAB/LF/CR from redirect URLs, so these would resolve
        # to protocol-relative hosts despite passing a prefix-only check.
        "/\t/evil.example",
        "/\n/evil.example",
        "/\r/evil.example",
        "/ evil.example",
    ],
)
def test_login_next_rejects_unsafe_targets(client, db, existing_user, log_in, target):
    response = log_in("tester", "password123", next=target)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_login_redirects_when_already_logged_in(signed_up_client):
    response = signed_up_client.get("/login", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_login_post_when_logged_in_creates_nothing(signed_up_client, db):
    response = signed_up_client.post(
        "/login",
        data={
            "username": "another",
            "password": "password123",
            "next": "",
            "csrf_token": issue_csrf_token(signed_up_client.cookies.get("threebeers_session")),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_login_issues_fresh_session_after_logout(client, db, extract_csrf):
    # Sign up (session A), log out, then log in again: the new id must differ.
    html = client.get("/signup").text
    client.post(
        "/signup",
        data={
            "username": "tester",
            "password": "password123",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    first_id = db.scalar(select(Session)).id

    html = client.get("/").text  # nav logout form
    client.post("/logout", data={"csrf_token": extract_csrf(html)}, follow_redirects=False)

    html = client.get("/login").text
    response = client.post(
        "/login",
        data={
            "username": "tester",
            "password": "password123",
            "next": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert db.scalar(select(func.count()).select_from(Session)) == 1
    assert db.scalar(select(Session)).id != first_id
