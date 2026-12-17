"""The JSON API for the PWA's offline features (design.md §5): the snapshot
and its deltas, the idempotent write endpoints, and their guards (session
auth, CSRF, ownership)."""

import io

import pytest
from PIL import Image
from sqlalchemy import func, select

from app.models import Checkin
from app.photos import MAX_PHOTO_BYTES
from app.util import new_id, utcnow_iso

# --- helpers ----------------------------------------------------------------------


def _jpeg_bytes(width=800, height=600):
    img = Image.new("RGB", (width, height), "red")
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _gif_bytes():
    buf = io.BytesIO()
    Image.new("P", (10, 10)).save(buf, format="GIF")
    return buf.getvalue()


@pytest.fixture
def authed(signed_up_client, extract_csrf):
    """A logged-in client plus a CSRF token read from the timeline (every
    authenticated page renders one)."""
    token = extract_csrf(signed_up_client.get("/").text)
    return signed_up_client, token


def _create_checkin(client, token, drink, **overrides):
    """POST one check-in through the batch endpoint; return its id."""
    item = {"id": new_id(), "drink_id": drink.id}
    item.update(overrides)
    response = client.post(
        "/api/checkins", json={"checkins": [item]}, headers={"X-CSRF-Token": token}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["rejected"] == []
    return item["id"]


# --- guards -----------------------------------------------------------------------


def test_api_requires_login(client):
    assert client.get("/api/snapshot").status_code == 401
    assert client.get("/api/changes?since=2000-01-01T00:00:00.000000+00:00").status_code == 401
    assert client.post("/api/checkins", json={"checkins": []}).status_code == 401
    assert client.post("/api/drinks", json={}).status_code == 401
    assert client.post("/api/producers", json={}).status_code == 401
    assert client.post("/api/photos", data={}).status_code == 401
    assert client.delete("/api/checkins/x").status_code == 401


def test_api_writes_require_csrf(authed, producer):
    client, _ = authed
    assert client.post("/api/checkins", json={"checkins": []}).status_code == 400
    assert (
        client.post(
            "/api/drinks",
            json={"id": new_id(), "name": "X", "producer_id": producer.id, "category": "beer"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/producers", json={"id": new_id(), "name": "X", "kind": "brewery"}
        ).status_code
        == 400
    )


# --- snapshot ---------------------------------------------------------------------


def test_snapshot_returns_a_sqlite_file(authed, drink):
    client, _ = authed
    response = client.get("/api/snapshot")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-sqlite3")
    assert response.content[:16] == b"SQLite format 3\x00"
    assert response.headers.get("etag")


def test_snapshot_honors_if_none_match(authed, drink):
    client, _ = authed
    etag = client.get("/api/snapshot").headers["etag"]
    assert client.get("/api/snapshot", headers={"If-None-Match": etag}).status_code == 304


def test_snapshot_rebuilds_when_the_catalog_moves(authed, producer):
    client, token = authed
    etag_before = client.get("/api/snapshot").headers["etag"]

    client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "Fresh Beer",
            "producer_id": producer.id,
            "category": "beer",
            "created_at": "2999-01-01T00:00:00.000000+00:00",
        },
        headers={"X-CSRF-Token": token},
    )
    assert client.get("/api/snapshot").headers["etag"] != etag_before


# --- changes ----------------------------------------------------------------------


def test_changes_requires_since(authed):
    client, _ = authed
    assert client.get("/api/changes").status_code == 400


def test_changes_rejects_a_bad_since(authed):
    client, _ = authed
    assert client.get("/api/changes?since=not-a-timestamp").status_code == 400


def test_changes_returns_new_rows_as_upserts(authed, drink, producer):
    client, _ = authed
    # The ISO offset's "+" must survive the query string; params= encodes it.
    body = client.get(
        "/api/changes", params={"since": "2000-01-01T00:00:00.000000+00:00"}
    ).json()

    assert any(entry["id"] == drink.id for entry in body["drinks"])
    assert any(entry["id"] == producer.id for entry in body["producers"])
    assert all(entry["op"] == "upsert" for entry in body["drinks"] + body["producers"])
    assert body["watermark"]


def test_changes_since_normalizes_an_offset(authed, producer):
    client, token = authed
    client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "Offset Beer",
            "producer_id": producer.id,
            "category": "beer",
            "created_at": "2020-06-01T11:00:00.000000+00:00",
        },
        headers={"X-CSRF-Token": token},
    )
    # since is 12:00+02:00 == 10:00 UTC — before the drink's 11:00 UTC, so the
    # drink must come back. Compared raw, the offset form's "+02:00" suffix
    # would sort it after the stored "+00:00" rows and skip the drink.
    body = client.get("/api/changes", params={"since": "2020-06-01T12:00:00+02:00"}).json()
    assert any(entry["name"] == "Offset Beer" for entry in body["drinks"])


def test_changes_since_normalizes_a_z_suffix(authed, producer):
    client, token = authed
    client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "Zed Beer",
            "producer_id": producer.id,
            "category": "beer",
            "created_at": "2020-06-01T10:00:00.500000+00:00",
        },
        headers={"X-CSRF-Token": token},
    )
    # since is 10:00:00Z — the same wall clock as the drink, which carries a
    # fraction and a "+00:00" suffix. The drink is after since, so it must
    # come back; compared raw, the stored "." sorts before the "Z" and the
    # drink would be skipped.
    body = client.get("/api/changes", params={"since": "2020-06-01T10:00:00Z"}).json()
    assert any(entry["name"] == "Zed Beer" for entry in body["drinks"])


# --- check-in batch ---------------------------------------------------------------


def test_checkins_batch_creates(authed, drink):
    client, token = authed
    checkin_id = new_id()
    response = client.post(
        "/api/checkins",
        json={"checkins": [{"id": checkin_id, "drink_id": drink.id, "rating": 4.0}]},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert response.json() == {"accepted": [checkin_id], "rejected": []}


def test_checkins_batch_is_idempotent(authed, drink, db):
    client, token = authed
    item = {"id": new_id(), "drink_id": drink.id}
    headers = {"X-CSRF-Token": token}

    first = client.post("/api/checkins", json={"checkins": [item]}, headers=headers)
    second = client.post("/api/checkins", json={"checkins": [item]}, headers=headers)

    assert first.json()["accepted"] == [item["id"]]
    assert second.json()["accepted"] == [item["id"]]
    db.rollback()
    count = db.scalar(
        select(func.count()).select_from(Checkin).where(Checkin.id == item["id"])
    )
    assert count == 1


@pytest.mark.parametrize("rating", [0, 0.5, 3.5, 5])
def test_checkins_accepts_valid_ratings(authed, drink, rating):
    client, token = authed
    body = client.post(
        "/api/checkins",
        json={"checkins": [{"id": new_id(), "drink_id": drink.id, "rating": rating}]},
        headers={"X-CSRF-Token": token},
    ).json()
    assert body["rejected"] == []
    assert len(body["accepted"]) == 1


@pytest.mark.parametrize("rating", [-0.5, 3.3, 5.5, 10])
def test_checkins_rejects_invalid_ratings(authed, drink, rating):
    client, token = authed
    body = client.post(
        "/api/checkins",
        json={"checkins": [{"id": new_id(), "drink_id": drink.id, "rating": rating}]},
        headers={"X-CSRF-Token": token},
    ).json()
    assert body["accepted"] == []
    assert len(body["rejected"]) == 1
    assert body["rejected"][0]["error"]


def test_checkins_rejects_an_unknown_drink(authed):
    client, token = authed
    body = client.post(
        "/api/checkins",
        json={"checkins": [{"id": new_id(), "drink_id": "no-such-drink"}]},
        headers={"X-CSRF-Token": token},
    ).json()
    assert body["accepted"] == []
    assert body["rejected"][0]["error"]


def test_checkins_rejects_a_merged_drink(authed, drink, db):
    client, token = authed
    drink.merged_into = drink.id
    db.commit()
    body = client.post(
        "/api/checkins",
        json={"checkins": [{"id": new_id(), "drink_id": drink.id}]},
        headers={"X-CSRF-Token": token},
    ).json()
    assert body["accepted"] == []


def test_checkins_keeps_a_client_created_at(authed, drink, db):
    client, token = authed
    created_at = "2020-06-01T12:00:00.000000+00:00"
    checkin_id = _create_checkin(client, token, drink, created_at=created_at)
    db.rollback()
    row = db.get(Checkin, checkin_id)
    assert row.created_at == created_at


def test_checkins_treats_a_naive_created_at_as_utc(authed, drink, db):
    client, token = authed
    checkin_id = _create_checkin(client, token, drink, created_at="2020-06-01T12:00:00")
    db.rollback()
    row = db.get(Checkin, checkin_id)
    # A naive timestamp is read as UTC — not shifted onto the server's local
    # clock, which would store a different instant on a non-UTC host.
    assert row.created_at == "2020-06-01T12:00:00.000000+00:00"


def test_checkins_rejects_a_malformed_envelope(authed):
    client, token = authed
    assert (
        client.post(
            "/api/checkins", json={"checkins": "not-a-list"}, headers={"X-CSRF-Token": token}
        ).status_code
        == 400
    )


def test_checkins_reports_partial_success(authed, drink):
    client, token = authed
    good_id = new_id()
    body = client.post(
        "/api/checkins",
        json={
            "checkins": [
                {"id": good_id, "drink_id": drink.id},
                {"id": new_id(), "drink_id": "no-such-drink"},
            ]
        },
        headers={"X-CSRF-Token": token},
    ).json()
    assert body["accepted"] == [good_id]
    assert len(body["rejected"]) == 1


def test_checkins_reject_a_traversal_id(authed, drink):
    # An id that is not a UUID is refused at the door: it would otherwise ride
    # into the photos directory name on a later upload.
    client, token = authed
    body = client.post(
        "/api/checkins",
        json={"checkins": [{"id": "../../evil", "drink_id": drink.id}]},
        headers={"X-CSRF-Token": token},
    ).json()
    assert body["accepted"] == []
    assert len(body["rejected"]) == 1


# --- photo uploads ----------------------------------------------------------------


def test_photos_upload(authed, drink):
    client, token = authed
    checkin_id = _create_checkin(client, token, drink)
    response = client.post(
        "/api/photos",
        data={"checkin_id": checkin_id, "photo_id": new_id()},
        files={"file": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert response.json()["created"] is True


def test_photos_upload_is_idempotent(authed, drink):
    client, token = authed
    checkin_id = _create_checkin(client, token, drink)
    data = {"checkin_id": checkin_id, "photo_id": new_id()}
    files = {"file": ("photo.jpg", _jpeg_bytes(), "image/jpeg")}
    headers = {"X-CSRF-Token": token}

    first = client.post("/api/photos", data=data, files=files, headers=headers)
    second = client.post("/api/photos", data=data, files=files, headers=headers)
    assert first.json()["created"] is True
    assert second.json()["created"] is False


def test_photos_reject_an_unknown_checkin(authed):
    client, token = authed
    response = client.post(
        "/api/photos",
        data={"checkin_id": "no-such-checkin", "photo_id": new_id()},
        files={"file": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 404


def test_photos_reject_someone_elses_checkin(authed, drink, db):
    client, token = authed
    other = Checkin(
        id=new_id(),
        user_id="someone-else",
        drink_id=drink.id,
        rating=None,
        note=None,
        venue=None,
        created_at=utcnow_iso(),
        logged_at=utcnow_iso(),
        deleted=0,
    )
    db.add(other)
    db.commit()
    response = client.post(
        "/api/photos",
        data={"checkin_id": other.id, "photo_id": new_id()},
        files={"file": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 403


def test_photos_reject_a_bad_format(authed, drink):
    client, token = authed
    checkin_id = _create_checkin(client, token, drink)
    response = client.post(
        "/api/photos",
        data={"checkin_id": checkin_id, "photo_id": new_id()},
        files={"file": ("photo.gif", _gif_bytes(), "image/gif")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_photos_reject_a_traversal_photo_id(authed, drink):
    # The photo id names the file on the volume; a traversal-shaped id is
    # refused before a byte is written, so nothing lands outside photos/.
    client, token = authed
    checkin_id = _create_checkin(client, token, drink)
    response = client.post(
        "/api/photos",
        data={"checkin_id": checkin_id, "photo_id": "../../evil"},
        files={"file": ("photo.jpg", _jpeg_bytes(), "image/jpeg")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_photos_reject_an_oversized_upload(authed, drink):
    # The cap is enforced while reading: an oversized upload is refused before
    # it is buffered whole.
    client, token = authed
    checkin_id = _create_checkin(client, token, drink)
    response = client.post(
        "/api/photos",
        data={"checkin_id": checkin_id, "photo_id": new_id()},
        files={"file": ("photo.jpg", b"\x00" * (MAX_PHOTO_BYTES + 1), "image/jpeg")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


# --- drinks -----------------------------------------------------------------------


def test_drinks_create(authed, producer):
    client, token = authed
    drink_id = new_id()
    response = client.post(
        "/api/drinks",
        json={
            "id": drink_id,
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert response.json() == {"id": drink_id, "created": True}


def test_drinks_create_is_idempotent(authed, producer):
    client, token = authed
    payload = {
        "id": new_id(),
        "name": "Test Beer",
        "producer_id": producer.id,
        "category": "beer",
    }
    headers = {"X-CSRF-Token": token}
    assert client.post("/api/drinks", json=payload, headers=headers).json()["created"] is True
    assert client.post("/api/drinks", json=payload, headers=headers).json()["created"] is False


def test_drinks_reject_a_duplicate_name(authed, producer, drink):
    # The drink fixture is (producer, "test beer"); a fresh id with the same
    # producer + name is a genuine duplicate.
    client, token = authed
    response = client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_drinks_reject_a_bad_category(authed, producer):
    client, token = authed
    response = client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "X",
            "producer_id": producer.id,
            "category": "not-a-category",
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_drinks_reject_a_traversal_id(authed, producer):
    client, token = authed
    response = client.post(
        "/api/drinks",
        json={
            "id": "../../evil",
            "name": "X",
            "producer_id": producer.id,
            "category": "beer",
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


# --- producers --------------------------------------------------------------------


def test_producers_create(authed):
    client, token = authed
    producer_id = new_id()
    response = client.post(
        "/api/producers",
        json={"id": producer_id, "name": "New Brewery", "kind": "brewery"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert response.json() == {"id": producer_id, "created": True}


def test_producers_create_is_idempotent(authed):
    client, token = authed
    payload = {"id": new_id(), "name": "New Brewery", "kind": "brewery"}
    headers = {"X-CSRF-Token": token}
    assert client.post("/api/producers", json=payload, headers=headers).json()["created"] is True
    assert client.post("/api/producers", json=payload, headers=headers).json()["created"] is False


def test_producers_reject_a_duplicate_name(authed, producer):
    client, token = authed
    response = client.post(
        "/api/producers",
        json={"id": new_id(), "name": "Test Brewery", "kind": "brewery"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_producers_reject_a_bad_kind(authed):
    client, token = authed
    response = client.post(
        "/api/producers",
        json={"id": new_id(), "name": "X", "kind": "not-a-kind"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_producers_reject_a_traversal_id(authed):
    client, token = authed
    response = client.post(
        "/api/producers",
        json={"id": "../../evil", "name": "X", "kind": "brewery"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


# --- check-in delete --------------------------------------------------------------


def test_checkin_delete_requires_ownership(authed, drink, db):
    client, token = authed
    other = Checkin(
        id=new_id(),
        user_id="someone-else",
        drink_id=drink.id,
        rating=None,
        note=None,
        venue=None,
        created_at=utcnow_iso(),
        logged_at=utcnow_iso(),
        deleted=0,
    )
    db.add(other)
    db.commit()
    response = client.delete(f"/api/checkins/{other.id}", headers={"X-CSRF-Token": token})
    assert response.status_code == 403


def test_checkin_delete_is_missing_safe(authed):
    client, token = authed
    response = client.delete("/api/checkins/no-such-checkin", headers={"X-CSRF-Token": token})
    assert response.status_code == 404


def test_checkin_delete_tombstones(authed, drink, db):
    client, token = authed
    checkin_id = _create_checkin(client, token, drink)
    response = client.delete(f"/api/checkins/{checkin_id}", headers={"X-CSRF-Token": token})
    assert response.status_code == 200
    assert response.json() == {"id": checkin_id, "deleted": True}

    db.rollback()
    row = db.get(Checkin, checkin_id)
    assert row.deleted == 1


def test_checkin_delete_is_idempotent(authed, drink):
    client, token = authed
    checkin_id = _create_checkin(client, token, drink)
    headers = {"X-CSRF-Token": token}
    client.delete(f"/api/checkins/{checkin_id}", headers=headers)
    second = client.delete(f"/api/checkins/{checkin_id}", headers=headers)
    assert second.status_code == 200
    assert second.json()["deleted"] is True