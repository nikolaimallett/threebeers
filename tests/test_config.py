import pytest

from app.config import DEFAULT_DB_PATH, ConfigError, get_settings
from app.main import create_app


def test_defaults(monkeypatch):
    monkeypatch.delenv("THREEBEERS_DB_PATH", raising=False)
    monkeypatch.delenv("THREEBEERS_BASE_URL", raising=False)
    monkeypatch.delenv("THREEBEERS_ALLOW_SIGNUP", raising=False)
    monkeypatch.delenv("THREEBEERS_ADMIN_USER", raising=False)
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.signup_open is True
    assert settings.db_path == DEFAULT_DB_PATH
    assert settings.secure_cookies is False
    assert settings.admin_user is None


def test_admin_user_is_normalized(monkeypatch):
    monkeypatch.setenv("THREEBEERS_ADMIN_USER", "  Root  ")
    get_settings.cache_clear()
    assert get_settings().admin_user == "root"


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "no", "off"])
def test_signup_closed_by_explicit_falsy_values(monkeypatch, value):
    monkeypatch.setenv("THREEBEERS_ALLOW_SIGNUP", value)
    get_settings.cache_clear()
    assert get_settings().signup_open is False


def test_signup_open_when_unset_or_true(monkeypatch):
    monkeypatch.delenv("THREEBEERS_ALLOW_SIGNUP", raising=False)
    get_settings.cache_clear()
    assert get_settings().signup_open is True
    monkeypatch.setenv("THREEBEERS_ALLOW_SIGNUP", "true")
    get_settings.cache_clear()
    assert get_settings().signup_open is True


def test_secure_cookies_only_over_https(monkeypatch):
    monkeypatch.setenv("THREEBEERS_BASE_URL", "https://beers.example")
    get_settings.cache_clear()
    assert get_settings().secure_cookies is True
    monkeypatch.setenv("THREEBEERS_BASE_URL", "http://localhost:8000")
    get_settings.cache_clear()
    assert get_settings().secure_cookies is False


def test_create_app_requires_secret_key(monkeypatch):
    monkeypatch.delenv("THREEBEERS_SECRET_KEY", raising=False)
    get_settings.cache_clear()
    with pytest.raises(ConfigError):
        create_app()
