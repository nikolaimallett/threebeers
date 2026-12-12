import re

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.models import Base

TEST_SECRET = "test-secret-key-0123456789abcdef"


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    """Point the app at a throwaway database with a test secret."""
    monkeypatch.setenv("THREEBEERS_SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("THREEBEERS_DB_PATH", str(tmp_path / "threebeers.db"))
    get_settings.cache_clear()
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
