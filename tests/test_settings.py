from sqlalchemy import func, select

from app.models import Session, User
from app.security import create_session, issue_csrf_token, verify_password


def test_settings_page_requires_login(client):
    response = client.get("/settings", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/settings"


def test_profile_post_requires_login(client, db):
    response = client.post(
        "/settings/profile",
        data={"display_name": "Hacker", "csrf_token": issue_csrf_token("")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/settings"
    assert db.scalar(select(func.count()).select_from(User)) == 0


def test_password_post_requires_login(client):
    response = client.post(
        "/settings/password",
        data={
            "current_password": "password123",
            "new_password": "newpassword456",
            "csrf_token": issue_csrf_token(""),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/settings"


def test_settings_page_renders(signed_up_client):
    response = signed_up_client.get("/settings")
    assert response.status_code == 200
    assert 'action="/settings/profile"' in response.text
    assert 'action="/settings/password"' in response.text
    assert 'name="csrf_token"' in response.text
    assert "tester" in response.text  # read-only username


def test_update_display_name(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/settings").text
    response = signed_up_client.post(
        "/settings/profile",
        data={"display_name": "  Test User  ", "csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings?saved=profile"
    assert db.scalar(select(User)).display_name == "Test User"

    # The confirmation banner shows on the follow-up GET.
    page = signed_up_client.get("/settings?saved=profile")
    assert "Display name updated." in page.text


def test_clear_display_name(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/settings").text
    signed_up_client.post(
        "/settings/profile",
        data={"display_name": "Test User", "csrf_token": extract_csrf(html)},
    )
    html = signed_up_client.get("/settings").text
    signed_up_client.post(
        "/settings/profile",
        data={"display_name": "", "csrf_token": extract_csrf(html)},
    )
    assert db.scalar(select(User)).display_name is None


def test_display_name_too_long_renders_error(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/settings").text
    response = signed_up_client.post(
        "/settings/profile",
        data={"display_name": "x" * 65, "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "at most 64 characters" in response.text
    assert 'value="' + "x" * 65 + '"' in response.text  # form preserved
    assert db.scalar(select(User)).display_name is None  # unchanged


def test_profile_csrf_failure(signed_up_client):
    response = signed_up_client.post("/settings/profile", data={"display_name": "X"})
    assert response.status_code == 400


def test_change_password(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/settings").text
    response = signed_up_client.post(
        "/settings/password",
        data={
            "current_password": "password123",
            "new_password": "newpassword456",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/settings?saved=password"

    user = db.scalar(select(User))
    assert verify_password("newpassword456", user.password_hash)
    assert not verify_password("password123", user.password_hash)

    # The current session survives the change.
    assert signed_up_client.get("/").status_code == 200


def test_change_password_kills_other_sessions(signed_up_client, db, extract_csrf, app):
    user = db.scalar(select(User))
    current_id = signed_up_client.cookies.get("threebeers_session")

    # Another device signs in (or signed in earlier): a second session row.
    with app.state.session_factory() as other_db:
        other = create_session(other_db, user.id)
        other_db.commit()
    assert other.id != current_id

    html = signed_up_client.get("/settings").text
    signed_up_client.post(
        "/settings/password",
        data={
            "current_password": "password123",
            "new_password": "newpassword456",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )

    db.expire_all()
    assert [row.id for row in db.scalars(select(Session))] == [current_id]


def test_change_password_wrong_current(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/settings").text
    response = signed_up_client.post(
        "/settings/password",
        data={
            "current_password": "wrongpass",
            "new_password": "newpassword456",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "Current password is incorrect." in response.text
    assert verify_password("password123", db.scalar(select(User)).password_hash)


def test_change_password_new_too_short(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/settings").text
    response = signed_up_client.post(
        "/settings/password",
        data={
            "current_password": "password123",
            "new_password": "short",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "at least 8 characters" in response.text
    assert verify_password("password123", db.scalar(select(User)).password_hash)


def test_change_password_csrf_failure(signed_up_client):
    response = signed_up_client.post(
        "/settings/password",
        data={"current_password": "password123", "new_password": "newpassword456"},
    )
    assert response.status_code == 400


def test_saved_banner_is_allowlisted(signed_up_client):
    assert "Display name updated." in signed_up_client.get("/settings?saved=profile").text
    assert "Password changed." in signed_up_client.get("/settings?saved=password").text
    assert "Display name updated." not in signed_up_client.get("/settings?saved=garbage").text
    assert "Password changed." not in signed_up_client.get("/settings").text
