from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.main import create_app
from app.models import Base, Session, User
from app.security import issue_csrf_token, verify_password


def test_signup_form_renders(client, extract_csrf):
    response = client.get("/signup")
    assert response.status_code == 200
    assert 'name="username"' in response.text
    assert 'name="password"' in response.text
    assert 'name="display_name"' in response.text
    extract_csrf(response.text)  # hidden CSRF input is present and well-formed


def test_signup_happy_path(client, db, extract_csrf):
    html = client.get("/signup").text
    response = client.post(
        "/signup",
        data={
            "username": "  Tester  ",
            "password": "password123",
            "display_name": "  Tester  ",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    user = db.scalar(select(User))
    assert user is not None
    assert user.username == "tester"  # trimmed + lowercased
    assert user.display_name == "Tester"
    assert user.is_admin == 0  # the first signup is NOT an admin
    assert verify_password("password123", user.password_hash)

    session = db.scalar(select(Session))
    assert session is not None
    assert session.user_id == user.id

    set_cookie = "; ".join(response.headers.get_list("set-cookie")).lower()
    assert "threebeers_session=" in set_cookie
    assert "httponly" in set_cookie
    assert "samesite=lax" in set_cookie
    assert "max-age=2592000" in set_cookie

    # The session cookie works: home shows the signed-in stub.
    assert "Welcome, Tester." in client.get("/").text


def test_signup_username_taken(client, db, extract_csrf):
    html = client.get("/signup").text
    first = client.post(
        "/signup",
        data={
            "username": "tester",
            "password": "password123",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert first.status_code == 303

    # A different visitor tries the same username, in different case.
    other = TestClient(client.app)
    html = other.get("/signup").text
    response = other.post(
        "/signup",
        data={
            "username": "TESTER",
            "password": "password123",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert "that username is taken" in response.text.lower()
    assert 'value="TESTER"' in response.text  # form preserved
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_signup_invalid_username_preserves_form(client, db, extract_csrf):
    html = client.get("/signup").text
    response = client.post(
        "/signup",
        data={
            "username": "ab",
            "password": "password123",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "3-32 characters" in response.text
    assert 'value="ab"' in response.text
    assert db.scalar(select(func.count()).select_from(User)) == 0


def test_signup_missing_fields(client, db, extract_csrf):
    html = client.get("/signup").text
    response = client.post("/signup", data={"csrf_token": extract_csrf(html)})
    assert response.status_code == 200
    assert "Username is required." in response.text
    assert "Password is required." in response.text
    assert db.scalar(select(func.count()).select_from(User)) == 0


def test_signup_short_password_is_not_echoed_back(client, extract_csrf):
    html = client.get("/signup").text
    response = client.post(
        "/signup",
        data={
            "username": "tester",
            "password": "short1",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "at least 8 characters" in response.text
    assert "short1" not in response.text


def test_signup_csrf_failures(client):
    base = {"username": "tester", "password": "password123"}
    nonce = issue_csrf_token("").partition(".")[0]
    bad_tokens = [None, "", "garbage", f"{nonce}.{'0' * 64}"]
    for token in bad_tokens:
        data = dict(base)
        if token is not None:
            data["csrf_token"] = token
        response = client.post("/signup", data=data)
        assert response.status_code == 400


def test_signup_closed(monkeypatch):
    monkeypatch.setenv("THREEBEERS_ALLOW_SIGNUP", "false")
    get_settings.cache_clear()
    application = create_app()
    Base.metadata.create_all(application.state.engine)
    with TestClient(application) as closed_client:
        page = closed_client.get("/signup")
        assert page.status_code == 200
        assert "Signup is closed" in page.text

        response = closed_client.post(
            "/signup",
            data={
                "username": "closeduser",
                "password": "password123",
                "csrf_token": issue_csrf_token(""),
            },
        )
        assert response.status_code == 403
        assert "Signup is closed" in response.text

    with application.state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(User)) == 0


def test_signup_redirects_when_already_logged_in(signed_up_client):
    response = signed_up_client.get("/signup", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_signup_post_when_logged_in_creates_nothing(signed_up_client, db):
    response = signed_up_client.post(
        "/signup",
        data={
            "username": "another",
            "password": "password123",
            "csrf_token": issue_csrf_token(signed_up_client.cookies.get("threebeers_session")),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    assert db.scalar(select(func.count()).select_from(User)) == 1


def test_expired_session_is_ignored_and_cleaned_up(signed_up_client, db):
    session = db.scalar(select(Session))
    session.expires_at = "2000-01-01T00:00:00.000000+00:00"
    db.commit()

    response = signed_up_client.get("/")
    assert "Create an account" in response.text  # logged-out stub

    assert db.scalar(select(Session)) is None  # expired row was lazily deleted


def test_session_slides_on_activity(signed_up_client, db):
    before = db.scalar(select(Session)).expires_at
    response = signed_up_client.get("/")
    assert response.status_code == 200
    after = db.scalar(select(Session)).expires_at
    assert after > before
    set_cookie = "; ".join(response.headers.get_list("set-cookie")).lower()
    assert "threebeers_session" in set_cookie


def test_static_requests_do_not_slide_the_session(signed_up_client, db):
    before = db.scalar(select(Session)).expires_at
    response = signed_up_client.get("/static/css/app.css")
    assert response.status_code == 200
    # No refresh for static assets: no Set-Cookie, and the expiry is untouched.
    assert "set-cookie" not in response.headers
    db.expire_all()
    assert db.scalar(select(Session)).expires_at == before


def test_home_stub_when_logged_out(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Create an account" in response.text
