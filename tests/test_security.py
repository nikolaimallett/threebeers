import uuid
from datetime import datetime

from app.security import (
    hash_password,
    issue_csrf_token,
    verify_csrf_token,
    verify_password,
)
from app.util import new_id, utcnow_iso


def test_password_hashing_roundtrip():
    password_hash = hash_password("password123")
    assert password_hash.startswith("$argon2id$")
    assert verify_password("password123", password_hash)
    assert not verify_password("wrong", password_hash)
    assert not verify_password("password123", "not-a-hash")


def test_csrf_roundtrip():
    assert verify_csrf_token(issue_csrf_token())


def test_csrf_rejects_tampered_and_malformed_tokens():
    token = issue_csrf_token()
    nonce, _, signature = token.partition(".")
    flipped = signature[:-1] + ("0" if signature[-1] != "0" else "1")
    assert not verify_csrf_token(f"{nonce}.{flipped}")  # tampered signature
    assert not verify_csrf_token(f"{nonce}x.{signature}")  # tampered nonce
    assert not verify_csrf_token("")
    assert not verify_csrf_token(nonce)  # no signature part
    assert not verify_csrf_token("nodotsatall")


def test_uuid7_shape():
    value = uuid.UUID(new_id())
    assert value.version == 7
    assert new_id() != new_id()


def test_utcnow_iso_is_parsable_utc():
    parsed = datetime.fromisoformat(utcnow_iso())
    assert parsed.tzinfo is not None
