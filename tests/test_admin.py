import logging

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import get_settings
from app.main import create_app
from app.models import Base, Session, User
from app.security import create_session, hash_password, issue_csrf_token, verify_password
from app.util import new_id, utcnow_iso


def _user_by_name(db, username: str) -> User | None:
    return db.scalar(select(User).where(User.username == username))


# --- gates --------------------------------------------------------------------


def test_admin_page_requires_login(client):
    response = client.get("/admin", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/admin"


def test_admin_page_forbidden_for_non_admin(client, existing_user, log_in):
    log_in("tester", "password123")
    assert client.get("/admin").status_code == 403


def test_promote_by_non_admin_403(client, existing_user, log_in):
    log_in("tester", "password123")
    token = issue_csrf_token(client.cookies.get("threebeers_session"))
    response = client.post("/admin/users/whatever/promote", data={"csrf_token": token})
    assert response.status_code == 403


def test_delete_confirm_requires_admin(client, existing_user, log_in):
    log_in("tester", "password123")
    assert client.get("/admin/users/whatever/delete").status_code == 403


# --- user list ----------------------------------------------------------------


def test_admin_page_lists_users(admin_client, db, existing_user):
    response = admin_client.get("/admin")
    assert response.status_code == 200
    assert "root" in response.text
    assert "tester" in response.text
    assert _user_by_name(db, "tester").created_at[:10] in response.text
    assert response.text.count("Make admin") == 1  # only the non-admin row
    assert "(you)" in response.text  # own row has no delete link


# --- promote ------------------------------------------------------------------


def test_promote_user(admin_client, db, existing_user, extract_csrf):
    target = _user_by_name(db, "tester")
    html = admin_client.get("/admin").text
    response = admin_client.post(
        f"/admin/users/{target.id}/promote",
        data={"csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin?saved=promote"
    db.expire_all()  # the fixture session must not serve a stale identity-map object
    assert _user_by_name(db, "tester").is_admin == 1
    banner = admin_client.get("/admin?saved=promote")
    assert "User is now an admin." in banner.text


def test_promote_is_idempotent(admin_client, db, existing_user, extract_csrf):
    target = _user_by_name(db, "tester")
    for _ in range(2):
        html = admin_client.get("/admin").text
        response = admin_client.post(
            f"/admin/users/{target.id}/promote",
            data={"csrf_token": extract_csrf(html)},
            follow_redirects=False,
        )
        assert response.status_code == 303
    db.expire_all()
    assert _user_by_name(db, "tester").is_admin == 1


def test_promote_csrf_failure(admin_client):
    response = admin_client.post("/admin/users/whatever/promote", data={})
    assert response.status_code == 400


def test_promote_unknown_user_404(admin_client, extract_csrf):
    html = admin_client.get("/admin").text
    response = admin_client.post(
        "/admin/users/does-not-exist/promote",
        data={"csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 404


# --- password reset -----------------------------------------------------------


def test_reset_password(admin_client, db, existing_user, extract_csrf):
    target = _user_by_name(db, "tester")
    html = admin_client.get("/admin").text
    response = admin_client.post(
        f"/admin/users/{target.id}/password",
        data={"new_password": "newpassword456", "csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin?saved=password"

    db.expire_all()
    user = _user_by_name(db, "tester")
    assert user is not None  # the account is kept
    assert verify_password("newpassword456", user.password_hash)
    assert not verify_password("password123", user.password_hash)


def test_reset_password_kills_target_sessions(admin_client, db, existing_user, extract_csrf, app):
    target = _user_by_name(db, "tester")
    with app.state.session_factory() as other_db:
        create_session(other_db, target.id)
        other_db.commit()

    def target_session_count() -> int:
        db.expire_all()
        return db.scalar(
            select(func.count()).select_from(Session).where(Session.user_id == target.id)
        )

    assert target_session_count() == 1

    html = admin_client.get("/admin").text
    admin_client.post(
        f"/admin/users/{target.id}/password",
        data={"new_password": "newpassword456", "csrf_token": extract_csrf(html)},
    )
    assert target_session_count() == 0


def test_reset_password_too_short(admin_client, db, existing_user, extract_csrf):
    target = _user_by_name(db, "tester")
    html = admin_client.get("/admin").text
    response = admin_client.post(
        f"/admin/users/{target.id}/password",
        data={"new_password": "short", "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "at least 8 characters" in response.text
    assert verify_password("password123", _user_by_name(db, "tester").password_hash)


def test_reset_password_csrf_failure(admin_client):
    response = admin_client.post(
        "/admin/users/whatever/password", data={"new_password": "newpassword456"}
    )
    assert response.status_code == 400


def test_reset_password_unknown_user_404(admin_client, extract_csrf):
    html = admin_client.get("/admin").text
    response = admin_client.post(
        "/admin/users/does-not-exist/password",
        data={"new_password": "newpassword456", "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 404


# --- account deletion ---------------------------------------------------------


def test_delete_confirm_page(admin_client, db, existing_user):
    target = _user_by_name(db, "tester")
    response = admin_client.get(f"/admin/users/{target.id}/delete")
    assert response.status_code == 200
    assert "tester" in response.text
    assert f'action="/admin/users/{target.id}/delete"' in response.text


def test_delete_confirm_page_for_self_shows_blocked_note(admin_client, db):
    admin = _user_by_name(db, "root")
    response = admin_client.get(f"/admin/users/{admin.id}/delete")
    assert response.status_code == 200
    assert "You cannot delete your own account." in response.text


def test_delete_user(admin_client, db, existing_user, extract_csrf):
    target_id = _user_by_name(db, "tester").id
    html = admin_client.get("/admin").text
    response = admin_client.post(
        f"/admin/users/{target_id}/delete",
        data={"csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin?saved=delete"
    assert _user_by_name(db, "tester") is None
    banner = admin_client.get("/admin?saved=delete")
    assert "Account deleted." in banner.text


def test_delete_user_removes_their_sessions(admin_client, db, existing_user, extract_csrf, app):
    target_id = _user_by_name(db, "tester").id
    with app.state.session_factory() as other_db:
        create_session(other_db, target_id)
        other_db.commit()

    html = admin_client.get("/admin").text
    admin_client.post(f"/admin/users/{target_id}/delete", data={"csrf_token": extract_csrf(html)})

    db.expire_all()
    remaining = db.scalars(select(Session)).all()
    assert all(row.user_id != target_id for row in remaining)


def test_delete_self_blocked(admin_client, db, extract_csrf):
    admin_id = _user_by_name(db, "root").id
    html = admin_client.get("/admin").text
    response = admin_client.post(
        f"/admin/users/{admin_id}/delete", data={"csrf_token": extract_csrf(html)}
    )
    assert response.status_code == 400
    assert _user_by_name(db, "root") is not None  # account kept


def test_delete_csrf_failure(admin_client):
    response = admin_client.post("/admin/users/whatever/delete", data={})
    assert response.status_code == 400


def test_delete_unknown_user_404(admin_client, extract_csrf):
    html = admin_client.get("/admin").text
    response = admin_client.post(
        "/admin/users/does-not-exist/delete",
        data={"csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 404


# --- THREEBEERS_ADMIN_USER bootstrap ------------------------------------------


def test_bootstrap_makes_named_user_admin(monkeypatch):
    monkeypatch.setenv("THREEBEERS_ADMIN_USER", "Root")  # mixed case normalizes
    get_settings.cache_clear()
    application = create_app()
    Base.metadata.create_all(application.state.engine)
    with application.state.session_factory() as db:
        db.add(
            User(
                id=new_id(),
                username="root",
                password_hash=hash_password("password123"),
                is_admin=0,
                created_at=utcnow_iso(),
            )
        )
        db.commit()

    with TestClient(application):  # the startup sweep runs here
        pass
    with TestClient(application):  # ... and is idempotent on repeat startups
        pass

    with application.state.session_factory() as db:
        assert db.scalar(select(User)).is_admin == 1


def test_bootstrap_no_match_is_a_noop(monkeypatch):
    monkeypatch.setenv("THREEBEERS_ADMIN_USER", "nobody")
    get_settings.cache_clear()
    application = create_app()
    Base.metadata.create_all(application.state.engine)
    with application.state.session_factory() as db:
        db.add(
            User(
                id=new_id(),
                username="root",
                password_hash=hash_password("password123"),
                is_admin=0,
                created_at=utcnow_iso(),
            )
        )
        db.commit()

    with TestClient(application):
        pass

    with application.state.session_factory() as db:
        assert db.scalar(select(User)).is_admin == 0


def test_signup_with_admin_username_makes_admin(monkeypatch, extract_csrf):
    monkeypatch.setenv("THREEBEERS_ADMIN_USER", "root")
    get_settings.cache_clear()
    application = create_app()
    Base.metadata.create_all(application.state.engine)
    with TestClient(application) as hook_client:
        html = hook_client.get("/signup").text
        hook_client.post(
            "/signup",
            data={
                "username": "root",
                "password": "password123",
                "csrf_token": extract_csrf(html),
            },
        )
    with application.state.session_factory() as db:
        assert db.scalar(select(User)).is_admin == 1


def test_signup_other_username_stays_non_admin(monkeypatch, extract_csrf):
    monkeypatch.setenv("THREEBEERS_ADMIN_USER", "root")
    get_settings.cache_clear()
    application = create_app()
    Base.metadata.create_all(application.state.engine)
    with TestClient(application) as hook_client:
        html = hook_client.get("/signup").text
        hook_client.post(
            "/signup",
            data={
                "username": "someone",
                "password": "password123",
                "csrf_token": extract_csrf(html),
            },
        )
    with application.state.session_factory() as db:
        assert db.scalar(select(User)).is_admin == 0


def _admin_warnings(caplog) -> list[str]:
    """The startup warnings that mention the bootstrap name."""
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING and "THREEBEERS_ADMIN_USER" in record.getMessage()
    ]


def test_startup_warns_when_the_admin_name_is_unclaimed(monkeypatch, caplog):
    """The squatting window (design.md §7): the name is configured, nobody
    holds it yet, and signup is open — whoever signs up with it first becomes
    admin. The startup warns so the operator can claim it or close signup."""
    monkeypatch.setenv("THREEBEERS_ADMIN_USER", "root")
    get_settings.cache_clear()
    application = create_app()
    Base.metadata.create_all(application.state.engine)
    with caplog.at_level(logging.WARNING):
        with TestClient(application):  # the startup sweep runs here
            pass
    warnings = _admin_warnings(caplog)
    assert len(warnings) == 1
    assert "root" in warnings[0]


def test_startup_is_silent_when_the_admin_name_is_taken(monkeypatch, caplog):
    """Once the name is held, the window has closed — no warning (the sweep
    still promotes a non-admin holder, as before)."""
    monkeypatch.setenv("THREEBEERS_ADMIN_USER", "root")
    get_settings.cache_clear()
    application = create_app()
    Base.metadata.create_all(application.state.engine)
    with application.state.session_factory() as db:
        db.add(
            User(
                id=new_id(),
                username="root",
                password_hash=hash_password("password123"),
                is_admin=0,  # the sweep promotes it; the warning stays quiet
                created_at=utcnow_iso(),
            )
        )
        db.commit()
    with caplog.at_level(logging.WARNING):
        with TestClient(application):
            pass
    assert _admin_warnings(caplog) == []


def test_startup_is_silent_when_signup_is_closed(monkeypatch, caplog):
    """With signup closed nobody can take the name, so there is no window to
    warn about."""
    monkeypatch.setenv("THREEBEERS_ADMIN_USER", "root")
    monkeypatch.setenv("THREEBEERS_ALLOW_SIGNUP", "0")
    get_settings.cache_clear()
    application = create_app()
    Base.metadata.create_all(application.state.engine)
    with caplog.at_level(logging.WARNING):
        with TestClient(application):
            pass
    assert _admin_warnings(caplog) == []
