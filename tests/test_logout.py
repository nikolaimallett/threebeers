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


def test_nav_offers_login_and_signup_when_logged_out(client):
    html = client.get("/").text
    assert 'href="/login"' in html
    assert 'href="/signup"' in html


def test_logout_csrf_failure(client):
    response = client.post("/logout", data={})
    assert response.status_code == 400


def test_logout_without_session_is_harmless(client):
    response = client.post(
        "/logout", data={"csrf_token": issue_csrf_token()}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
