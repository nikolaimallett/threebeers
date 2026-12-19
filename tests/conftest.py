import re

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.models import Base, Checkin, Drink, Producer, User
from app.security import hash_password, login_throttle
from app.util import new_id, utcnow_iso

TEST_SECRET = "test-secret-key-0123456789abcdef"


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    """Point the app at a throwaway database with a test secret."""
    monkeypatch.setenv("THREEBEERS_SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("THREEBEERS_DB_PATH", str(tmp_path / "threebeers.db"))
    get_settings.cache_clear()
    # The login counters are in-process state: clear them so one test's
    # misses never block another test's logins.
    login_throttle.reset_all()
    yield
    get_settings.cache_clear()


@pytest.fixture
def app():
    application = create_app()
    Base.metadata.create_all(application.state.engine)
    return application


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db(app):
    with app.state.session_factory() as session:
        yield session


@pytest.fixture
def extract_csrf():
    def _extract(html: str) -> str:
        match = re.search(r'name="csrf_token" value="([^"]+)"', html)
        assert match, "no csrf_token hidden input found"
        return match.group(1)

    return _extract


@pytest.fixture
def signed_up_client(client, extract_csrf):
    """A client that completed signup and is logged in."""
    html = client.get("/signup").text
    response = client.post(
        "/signup",
        data={
            "username": "tester",
            "password": "password123",
            "display_name": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    return client


@pytest.fixture
def existing_user(db):
    """A user that exists but has never logged in (no session)."""
    user = User(
        id=new_id(),
        username="tester",
        password_hash=hash_password("password123"),
        is_admin=0,
        created_at=utcnow_iso(),
    )
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def admin_client(client, db, extract_csrf):
    """An admin user ('root'), signed in."""
    db.add(
        User(
            id=new_id(),
            username="root",
            password_hash=hash_password("password123"),
            is_admin=1,
            created_at=utcnow_iso(),
        )
    )
    db.commit()
    html = client.get("/login").text
    response = client.post(
        "/login",
        data={
            "username": "root",
            "password": "password123",
            "next": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    return client


@pytest.fixture
def log_in(client, extract_csrf):
    def _log_in(username: str, password: str, *, next: str = ""):
        html = client.get("/login").text
        return client.post(
            "/login",
            data={
                "username": username,
                "password": password,
                "next": next,
                "csrf_token": extract_csrf(html),
            },
            follow_redirects=False,
        )

    return _log_in


@pytest.fixture
def producer(db):
    """A producer row that exists (created through the ORM)."""
    row = Producer(
        id=new_id(),
        name="Test Brewery",
        name_norm="test brewery",
        kind="brewery",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def drink(db, producer):
    """A drink row that exists."""
    row = Drink(
        id=new_id(),
        name="Test Beer",
        name_norm="test beer",
        producer_id=producer.id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def seed_checkin(db):
    """Factory: seed a check-in row. The default user_id dangles, so the row
    renders as the "deleted user" placeholder (design.md §4/§5)."""

    def _seed(
        drink,
        *,
        user_id="dangling-user",
        created_at=None,
        rating=None,
        note=None,
        venue=None,
        deleted=0,
    ):
        row = Checkin(
            id=new_id(),
            user_id=user_id,
            drink_id=drink.id,
            rating=rating,
            note=note,
            venue=venue,
            created_at=created_at or utcnow_iso(),
            logged_at=utcnow_iso(),
            deleted=deleted,
        )
        db.add(row)
        db.commit()
        return row

    return _seed
