import pytest

from app.users import (
    normalize_username,
    validate_display_name,
    validate_password,
    validate_username,
)


def test_normalize_username_lowercases_and_trims():
    assert normalize_username("  Bob_92 ") == "bob_92"


@pytest.mark.parametrize("name", ["abc", "a_b_c9", "z" * 32, "Bob", "bob92"])
def test_valid_usernames(name):
    assert validate_username(name) is None


@pytest.mark.parametrize("name", ["", "   ", "ab", "z" * 33, "bo b", "bo-b", "bób"])
def test_invalid_usernames(name):
    assert validate_username(name) is not None


def test_password_bounds():
    assert validate_password("") == "Password is required."
    assert validate_password("1234567") is not None  # 7 chars
    assert validate_password("12345678") is None  # 8 chars
    assert validate_password("x" * 128) is None
    assert validate_password("x" * 129) is not None


def test_display_name_optional_and_capped():
    assert validate_display_name("") is None
    assert validate_display_name("  Ada  ") is None
    assert validate_display_name("x" * 64) is None
    assert validate_display_name("x" * 65) is not None
