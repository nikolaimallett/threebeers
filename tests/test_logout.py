from sqlalchemy import select

from app.models import Session
from app.security import issue_csrf_token


def _set_cookie(response) -> str:
    return "; ".join(response.headers.get_list("set-cookie")).lower()


def test_logout_destroys_session_and_clears_cookie(signed_up_client, db, extract_csrf):
    assert db.scalar(select(Session)) is not None

    html = signed_up_client.get("/").text
    assert 'action="/logout"' in html  # nav shows the logout control when logged in

    response = signed_up_client.post(
        "/logout", data={"csrf_token": extract_csrf(html)}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    assert db.scalar(select(Session)) is None
    assert "max-age=0" in _set_cookie(response)  # cookie cleared

    # A follow-up request is logged out.
    assert "Create an account" in signed_up_client.get("/").text


def test_logout_clears_the_cookie_without_resurrecting_it(signed_up_client, db, extract_csrf):
    """The session middleware must not refresh the cookie on top of the
    logout's deletion: a refresh would re-issue a cookie for the session that
    was just destroyed."""
    html = signed_up_client.get("/").text
    response = signed_up_client.post(
        "/logout", data={"csrf_token": extract_csrf(html)}, follow_redirects=False
    )
    session_cookies = [
        cookie
        for cookie in response.headers.get_list("set-cookie")
        if cookie.lower().startswith("threebeers_session=")
    ]
    assert len(session_cookies) == 1  # the deletion, not a deletion plus a refresh
    assert "max-age=0" in session_cookies[0].lower()


def test_nav_offers_login_and_signup_when_logged_out(client):
    html = client.get("/").text
    assert 'href="/login"' in html
    assert 'href="/signup"' in html


def test_logout_csrf_failure(client):
    response = client.post("/logout", data={})
    assert response.status_code == 400


def test_logout_without_session_is_harmless(client):
    response = client.post(
        "/logout", data={"csrf_token": issue_csrf_token("")}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
