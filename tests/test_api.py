"""The JSON API for the PWA's offline features (design.md §5): the snapshot
and its deltas, the idempotent write endpoints, and their guards (session
auth, CSRF, ownership)."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.models import Checkin, Drink, Producer, Tag
from app.routers import api as api_router
from app.routers.api import SNAPSHOT_FILENAME
from app.snapshot import SCHEMA_VERSION
from app.util import new_id, to_iso, utcnow_iso

# --- helpers ----------------------------------------------------------------------


@pytest.fixture
def authed(signed_up_client, extract_csrf):
    """A logged-in client plus a CSRF token read from the timeline (every
    authenticated page renders one)."""
    token = extract_csrf(signed_up_client.get("/").text)
    return signed_up_client, token


@pytest.fixture
def second_user(app, extract_csrf):
    """A second signed-up user on their own client — a distinct session from
    the signed_up_client's, so the two can own different rows."""
    with TestClient(app) as client:
        html = client.get("/signup").text
        response = client.post(
            "/signup",
            data={
                "username": "other",
                "password": "password123",
                "display_name": "",
                "csrf_token": extract_csrf(html),
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        token = extract_csrf(client.get("/").text)
        yield client, token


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


def test_api_write_rejects_a_token_from_another_session(authed, second_user, drink):
    """The header token is bound to a session like the form token is: one
    issued under another login does not verify (design.md §7)."""
    client, _ = authed
    _, other_token = second_user
    item = {"id": new_id(), "drink_id": drink.id}
    response = client.post(
        "/api/checkins",
        json={"checkins": [item]},
        headers={"X-CSRF-Token": other_token},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "CSRF token missing or invalid."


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

    # No created_at override: the drink's default (now) postdates the producer
    # fixture's timestamp, so the watermark moves — a future timestamp would
    # be refused by the bound (design.md §5), not stored.
    client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "Fresh Beer",
            "producer_id": producer.id,
            "category": "beer",
        },
        headers={"X-CSRF-Token": token},
    )
    assert client.get("/api/snapshot").headers["etag"] != etag_before


def test_snapshot_rebuilds_when_the_schema_version_is_old(app, authed, drink):
    # A snapshot cached by an earlier release carries an older schema version:
    # it is stale by definition, even when the watermark has not moved
    # (design.md §5, §7).
    client, _ = authed
    assert client.get("/api/snapshot").status_code == 200
    snapshot_path = app.state.snapshot_dir / SNAPSHOT_FILENAME
    connection = sqlite3.connect(snapshot_path)
    try:
        connection.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
        connection.commit()
    finally:
        connection.close()

    # The watermark alone would answer 304; the version forces a rebuild.
    assert client.get("/api/snapshot").status_code == 200
    connection = sqlite3.connect(snapshot_path)
    try:
        version = connection.execute(
            "SELECT value FROM meta WHERE key = 'schema_version'"
        ).fetchone()[0]
    finally:
        connection.close()
    assert version == SCHEMA_VERSION


def test_snapshot_an_old_schema_never_304s(app, authed):
    # The schema check outranks the ETag: with the watermark unmoved, a
    # rebuilt file carries the same ETag the client holds — a matching
    # If-None-Match must still answer 200, or the client would keep the
    # old-shape catalog forever (design.md §5).
    client, _ = authed
    etag = client.get("/api/snapshot").headers["etag"]
    snapshot_path = app.state.snapshot_dir / SNAPSHOT_FILENAME
    connection = sqlite3.connect(snapshot_path)
    try:
        connection.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
        connection.commit()
    finally:
        connection.close()
    response = client.get("/api/snapshot", headers={"If-None-Match": etag})
    assert response.status_code == 200


def test_snapshot_delta_flow_delivers_rows_after_a_move(authed, producer, drink):
    # The documented sync flow (design.md §6): the conditional GET 304s
    # against the unchanged snapshot file — its watermark trails the database
    # by design — and /api/changes carries the rows created since. Before the
    # ETag/watermark split, every catalog move rebuilt the file, answered 200,
    # and turned every delta into a full re-download.
    client, token = authed
    etag = client.get("/api/snapshot").headers["etag"]
    watermark = etag.strip('"')

    drink_id = new_id()
    created = client.post(
        "/api/drinks",
        json={
            "id": drink_id,
            "name": "Delta Beer",
            "producer_id": producer.id,
            "category": "beer",
        },
        headers={"X-CSRF-Token": token},
    )
    assert created.status_code == 200

    # The file has not moved: the conditional GET still 304s.
    assert client.get("/api/snapshot", headers={"If-None-Match": etag}).status_code == 304

    # The delta since the watermark carries the new row.
    body = client.get("/api/changes", params={"since": watermark}).json()
    assert drink_id in {entry["id"] for entry in body["drinks"]}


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


def test_changes_drinks_carry_tags(authed, producer):
    # Tags ride the drink upsert (design.md §5), so a tag edit propagates to
    # the local catalog: each tag is {id, name}.
    client, token = authed
    drink_id = new_id()
    client.post(
        "/api/drinks",
        json={
            "id": drink_id,
            "name": "Tagged Beer",
            "producer_id": producer.id,
            "category": "beer",
            "tags": ["Semisweet"],
        },
        headers={"X-CSRF-Token": token},
    )
    body = client.get(
        "/api/changes", params={"since": "2000-01-01T00:00:00.000000+00:00"}
    ).json()
    entry = next(entry for entry in body["drinks"] if entry["id"] == drink_id)
    assert [tag["name"] for tag in entry["tags"]] == ["Semisweet"]
    assert entry["tags"][0]["id"]


def test_changes_includes_an_edited_row(authed, producer, db):
    # An edit stamps updated_at with no row created; the delta surfaces it via
    # the updated_at path even when its created_at predates since (design.md §5).
    client, token = authed
    client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "Old Beer",
            "producer_id": producer.id,
            "category": "beer",
            "created_at": "2020-01-01T00:00:00.000000+00:00",
        },
        headers={"X-CSRF-Token": token},
    )
    db.rollback()
    row = db.scalar(select(Drink).where(Drink.name == "Old Beer"))
    row.updated_at = "2022-01-01T00:00:00.000000+00:00"
    db.commit()
    # since sits between the drink's created_at (2020) and updated_at (2022):
    # only the updated_at path can bring it back.
    body = client.get(
        "/api/changes", params={"since": "2021-01-01T00:00:00.000000+00:00"}
    ).json()
    assert any(entry["name"] == "Old Beer" for entry in body["drinks"])


def test_changes_keep_merged_and_hidden_rows_out(authed, producer, drink, db):
    # The delta carries live rows only — the same rule the snapshot carries.
    # A merged or hidden row that postdates the watermark must not resurrect
    # in the client's local catalog (design.md §5).
    client, _ = authed
    hidden = Drink(
        id=new_id(),
        name="Hidden Beer",
        name_norm="hidden beer",
        producer_id=producer.id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
        active=0,
    )
    merged = Drink(
        id=new_id(),
        name="Merged Beer",
        name_norm="merged beer",
        producer_id=producer.id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
        merged_into=drink.id,
        active=0,
    )
    merged_producer = Producer(
        id=new_id(),
        name="Merged Brewery",
        name_norm="merged brewery",
        kind="brewery",
        created_by="seed",
        created_at=utcnow_iso(),
        merged_into=producer.id,
    )
    db.add_all([hidden, merged, merged_producer])
    db.commit()

    body = client.get(
        "/api/changes", params={"since": "2000-01-01T00:00:00.000000+00:00"}
    ).json()
    drink_ids = {entry["id"] for entry in body["drinks"]}
    producer_ids = {entry["id"] for entry in body["producers"]}
    assert hidden.id not in drink_ids
    assert merged.id not in drink_ids
    assert merged_producer.id not in producer_ids
    # Live rows still ride the delta.
    assert drink.id in drink_ids
    assert producer.id in producer_ids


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


def test_checkins_refuse_an_id_owned_by_another_user(authed, second_user, drink, db):
    # Re-posting under an id that belongs to someone else used to be accepted
    # as a no-op, settling the poster's outbox record as sent while nothing of
    # theirs was stored (design.md §5). It is refused instead.
    client_a, token_a = authed
    client_b, token_b = second_user
    checkin_id = _create_checkin(client_a, token_a, drink)

    body = client_b.post(
        "/api/checkins",
        json={"checkins": [{"id": checkin_id, "drink_id": drink.id}]},
        headers={"X-CSRF-Token": token_b},
    ).json()
    assert body["accepted"] == []
    assert len(body["rejected"]) == 1

    db.rollback()
    assert db.get(Checkin, checkin_id) is not None  # A's row survives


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


@pytest.mark.parametrize("rating", [True, False, "3.5", "abc"])
def test_checkins_reject_a_non_number_rating(authed, drink, rating):
    # JSON's true/false and numeric strings are not numbers: the rating field
    # takes an int or a float, nothing else (design.md §5). A bool used to
    # ride through float() as 1.0 and store a rating nobody asked for.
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


def test_checkins_store_a_blank_note_and_venue_as_null(authed, drink, db):
    # The HTML forms store a blank optional field as NULL; the API used to
    # store an empty string, so the same input landed as two different values
    # depending on the path (design.md §5).
    client, token = authed
    checkin_id = _create_checkin(client, token, drink, note="", venue="   ")
    db.rollback()
    row = db.get(Checkin, checkin_id)
    assert row.note is None
    assert row.venue is None


def test_checkins_reject_a_future_created_at(authed, drink):
    # created_at is the device's clock at logging time — always in the past.
    # A wrong-year clock must not pin a check-in at the top of the timeline
    # forever (design.md §5).
    client, token = authed
    future = (datetime.now(UTC) + timedelta(minutes=6)).isoformat()
    body = client.post(
        "/api/checkins",
        json={"checkins": [{"id": new_id(), "drink_id": drink.id, "created_at": future}]},
        headers={"X-CSRF-Token": token},
    ).json()
    assert body["accepted"] == []
    assert len(body["rejected"]) == 1
    assert body["rejected"][0]["error"]


def test_checkins_keep_a_timestamp_within_the_skew_tolerance(authed, drink, db):
    # A device a few minutes fast keeps working: the bound sits above any
    # realistic clock skew, not at "now" exactly.
    client, token = authed
    near = (datetime.now(UTC) + timedelta(minutes=4)).isoformat()
    checkin_id = _create_checkin(client, token, drink, created_at=near)
    db.rollback()
    row = db.get(Checkin, checkin_id)
    assert row.created_at == to_iso(datetime.fromisoformat(near))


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


def test_checkins_survive_a_huge_integer_rating(authed, drink):
    # A JSON integer too large for a float (10**400) raised an uncaught
    # OverflowError that 500'd the whole batch and jammed the offline outbox
    # (design.md §5: a bad item never blocks a good one). It is rejected
    # per-item instead, and the good item in the same batch still lands.
    client, token = authed
    good_id = new_id()
    response = client.post(
        "/api/checkins",
        json={
            "checkins": [
                {"id": good_id, "drink_id": drink.id},
                {"id": new_id(), "drink_id": drink.id, "rating": 10**400},
            ]
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["accepted"] == [good_id]
    assert len(body["rejected"]) == 1
    assert body["rejected"][0]["error"]


def test_checkins_reject_a_traversal_id(authed, drink):
    # An id that is not a UUID is refused at the door: every catalog id is a
    # client-generated UUIDv7 (design.md §4), and anything else would drift
    # through every re-post.
    client, token = authed
    body = client.post(
        "/api/checkins",
        json={"checkins": [{"id": "../../evil", "drink_id": drink.id}]},
        headers={"X-CSRF-Token": token},
    ).json()
    assert body["accepted"] == []
    assert len(body["rejected"]) == 1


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


def test_drinks_refuse_an_id_owned_by_another_user(authed, second_user, producer):
    # An id owned by someone else is refused (409) rather than settled as a
    # no-op, which would mark the poster's record sent with nothing stored.
    client_a, token_a = authed
    client_b, token_b = second_user
    drink_id = new_id()
    created = client_a.post(
        "/api/drinks",
        json={"id": drink_id, "name": "A Beer", "producer_id": producer.id, "category": "beer"},
        headers={"X-CSRF-Token": token_a},
    )
    assert created.status_code == 200
    assert created.json() == {"id": drink_id, "created": True}

    response = client_b.post(
        "/api/drinks",
        json={"id": drink_id, "name": "B Beer", "producer_id": producer.id, "category": "beer"},
        headers={"X-CSRF-Token": token_b},
    )
    assert response.status_code == 409


def test_drinks_carry_tags(authed, producer, db):
    # The drink op carries tags (design.md §6): the names ride the creation
    # record and resolve to rows on flush — new names become tags.
    client, token = authed
    drink_id = new_id()
    response = client.post(
        "/api/drinks",
        json={
            "id": drink_id,
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "tags": ["Semisweet", "hoppy"],
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert response.json() == {"id": drink_id, "created": True}
    db.expire_all()
    drink = db.get(Drink, drink_id)
    assert drink is not None
    assert sorted(tag.name for tag in drink.tags) == ["Semisweet", "hoppy"]


def test_drinks_tags_are_deduped_case_insensitively(authed, producer, db):
    # Two drinks sharing a tag name: one tag row, however it is cased.
    client, token = authed
    headers = {"X-CSRF-Token": token}
    for name, tags in (("Test Beer", ["Semisweet"]), ("Test Lager", ["semisweet"])):
        response = client.post(
            "/api/drinks",
            json={
                "id": new_id(),
                "name": name,
                "producer_id": producer.id,
                "category": "beer",
                "tags": tags,
            },
            headers=headers,
        )
        assert response.status_code == 200
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Tag)) == 1


def test_drinks_reject_malformed_tags(authed, producer):
    # Tags are a list of names; anything else is refused at the door, and
    # the item goes stuck with the server's own error (design.md §5).
    client, token = authed
    response = client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "tags": "semisweet",
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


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


def test_drinks_reject_an_overflowing_abv(authed, producer):
    # float() of a JSON integer too large for a float (10**400) raised an
    # uncaught OverflowError -> 500. It is rejected with a 422 instead.
    client, token = authed
    response = client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "X",
            "producer_id": producer.id,
            "category": "beer",
            "abv": 10**400,
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_drinks_reject_an_infinite_vintage(authed, producer):
    # JSON 1e400 parses to float inf; int(inf) raises OverflowError, which
    # used to escape as a 500. Sent as raw JSON so the body carries 1e400.
    client, token = authed
    payload = (
        f'{{"id": "{new_id()}", "name": "X", "producer_id": "{producer.id}",'
        f' "category": "beer", "vintage": 1e400}}'
    )
    response = client.post(
        "/api/drinks",
        content=payload.encode(),
        headers={"Content-Type": "application/json", "X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_drinks_create_accepts_a_number_abv_and_whole_vintage(authed, producer, db):
    client, token = authed
    drink_id = new_id()
    response = client.post(
        "/api/drinks",
        json={
            "id": drink_id,
            "name": "X",
            "producer_id": producer.id,
            "category": "beer",
            "abv": 5.5,
            "vintage": 2020,
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    db.rollback()
    row = db.get(Drink, drink_id)
    assert row.abv == 5.5
    assert row.vintage == 2020


@pytest.mark.parametrize("abv", [True, "5.5"])
def test_drinks_reject_a_non_number_abv(authed, producer, abv):
    # JSON's true/false and numeric strings are not numbers (design.md §5).
    client, token = authed
    response = client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "X",
            "producer_id": producer.id,
            "category": "beer",
            "abv": abv,
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


@pytest.mark.parametrize("vintage", [2020.7, 2020.0, "2020", True])
def test_drinks_reject_a_non_whole_vintage(authed, producer, vintage):
    # A float truncates silently on the quiet (2020.7 stored 2020) and a
    # bool is not a number at all; the field takes an int, full stop — the
    # same refusal the HTML form's int() gives a non-whole value.
    client, token = authed
    response = client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "X",
            "producer_id": producer.id,
            "category": "beer",
            "vintage": vintage,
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


def test_drinks_reject_a_future_created_at(authed, producer):
    # The same future bound as check-ins: an offline drink's created_at is the
    # device's clock at creation, and a wrong-year clock is refused (422).
    client, token = authed
    future = (datetime.now(UTC) + timedelta(minutes=6)).isoformat()
    response = client.post(
        "/api/drinks",
        json={
            "id": new_id(),
            "name": "X",
            "producer_id": producer.id,
            "category": "beer",
            "created_at": future,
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


def test_producers_refuse_an_id_owned_by_another_user(authed, second_user):
    # An id owned by someone else is refused (409) rather than settled as a
    # no-op, which would mark the poster's record sent with nothing stored.
    client_a, token_a = authed
    client_b, token_b = second_user
    producer_id = new_id()
    created = client_a.post(
        "/api/producers",
        json={"id": producer_id, "name": "A Brewery", "kind": "brewery"},
        headers={"X-CSRF-Token": token_a},
    )
    assert created.status_code == 200
    assert created.json() == {"id": producer_id, "created": True}

    response = client_b.post(
        "/api/producers",
        json={"id": producer_id, "name": "B Brewery", "kind": "brewery"},
        headers={"X-CSRF-Token": token_b},
    )
    assert response.status_code == 409


def test_producers_reject_a_duplicate_name(authed, producer):
    client, token = authed
    response = client.post(
        "/api/producers",
        json={"id": new_id(), "name": "Test Brewery", "kind": "brewery"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


# --- dedupe races ------------------------------------------------------------------
#
# The writes are check-then-insert: two concurrent creates can both pass the
# check and both insert. The unique indexes (design.md §4, migration 0008)
# are the last line of defense — the loser of the race gets the same refusal
# the check would have produced, not a 500. The races are faked by reporting
# "no duplicate" from the check that runs before the insert.


def test_api_drink_create_race_lands_the_refusal(authed, producer, monkeypatch):
    client, token = authed
    body = {
        "id": new_id(),
        "name": "Test Beer",
        "producer_id": producer.id,
        "category": "beer",
    }
    response = client.post("/api/drinks", json=body, headers={"X-CSRF-Token": token})
    assert response.status_code == 200

    # A second create with a fresh id races the check: the fake reports no
    # duplicate, the index refuses the insert, and the endpoint answers the
    # same refusal the check would have produced.
    real_check = api_router.find_duplicate_drink
    state = {"raced": True}

    def racing_check(db_, producer_id, name_norm):
        if state["raced"]:
            state["raced"] = False
            return None
        return real_check(db_, producer_id, name_norm)

    monkeypatch.setattr(api_router, "find_duplicate_drink", racing_check)
    body["id"] = new_id()  # the race is two creates, not a re-post of one id
    response = client.post("/api/drinks", json=body, headers={"X-CSRF-Token": token})
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "A drink with this name already exists for this producer."
    )


def test_api_producer_create_race_lands_the_refusal(authed, monkeypatch):
    client, token = authed
    body = {"id": new_id(), "name": "Test Brewery", "kind": "brewery"}
    response = client.post("/api/producers", json=body, headers={"X-CSRF-Token": token})
    assert response.status_code == 200

    real_check = api_router.find_duplicate_producer
    state = {"raced": True}

    def racing_check(db_, name_norm):
        if state["raced"]:
            state["raced"] = False
            return None
        return real_check(db_, name_norm)

    monkeypatch.setattr(api_router, "find_duplicate_producer", racing_check)
    body["id"] = new_id()
    response = client.post("/api/producers", json=body, headers={"X-CSRF-Token": token})
    assert response.status_code == 422
    assert response.json()["detail"] == "A producer with this name already exists."


def test_api_update_drink_race_lands_the_refusal(authed, producer, db, monkeypatch):
    # The row being edited, and the race winner: the name the edit is
    # heading for, committed by a concurrent create.
    edited = Drink(
        id=new_id(),
        name="Old Beer",
        name_norm="old beer",
        producer_id=producer.id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
        updated_at=utcnow_iso(),
    )
    winner = Drink(
        id=new_id(),
        name="Test Beer",
        name_norm="test beer",
        producer_id=producer.id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
        updated_at=utcnow_iso(),
    )
    db.add_all([edited, winner])
    db.commit()

    client, token = authed
    real_check = api_router.find_duplicate_drink
    state = {"raced": True}

    def racing_check(db_, producer_id, name_norm):
        if state["raced"]:
            state["raced"] = False
            return None
        return real_check(db_, producer_id, name_norm)

    monkeypatch.setattr(api_router, "find_duplicate_drink", racing_check)
    response = client.post(
        f"/api/drinks/{edited.id}",
        json={"name": "Test Beer", "category": "beer"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "A drink with this name already exists for this producer."
    )


def test_api_update_producer_race_lands_the_refusal(authed, db, monkeypatch):
    edited = Producer(
        id=new_id(),
        name="Old Brewery",
        name_norm="old brewery",
        kind="brewery",
        created_by="seed",
        created_at=utcnow_iso(),
        updated_at=utcnow_iso(),
    )
    winner = Producer(
        id=new_id(),
        name="Test Brewery",
        name_norm="test brewery",
        kind="brewery",
        created_by="seed",
        created_at=utcnow_iso(),
        updated_at=utcnow_iso(),
    )
    db.add_all([edited, winner])
    db.commit()

    client, token = authed
    real_check = api_router.find_duplicate_producer
    state = {"raced": True}

    def racing_check(db_, name_norm):
        if state["raced"]:
            state["raced"] = False
            return None
        return real_check(db_, name_norm)

    monkeypatch.setattr(api_router, "find_duplicate_producer", racing_check)
    response = client.post(
        f"/api/producers/{edited.id}",
        json={"name": "Test Brewery", "kind": "brewery"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "A producer with this name already exists."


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


def test_producers_reject_a_future_created_at(authed):
    # The same future bound as check-ins: a wrong-year device clock is
    # refused rather than stored (design.md §5).
    client, token = authed
    future = (datetime.now(UTC) + timedelta(minutes=6)).isoformat()
    response = client.post(
        "/api/producers",
        json={"id": new_id(), "name": "X", "kind": "brewery", "created_at": future},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


# --- catalog edits ------------------------------------------------------------------


def test_drink_update_requires_login(client, drink):
    assert client.post(f"/api/drinks/{drink.id}", json={}).status_code == 401


def test_drink_update_requires_csrf(authed, drink):
    client, _ = authed
    response = client.post(f"/api/drinks/{drink.id}", json={"name": "X", "category": "beer"})
    assert response.status_code == 400


def test_drink_update_applies(authed, drink, db):
    client, token = authed
    response = client.post(
        f"/api/drinks/{drink.id}",
        json={"name": "Renamed Beer", "category": "cider", "tags": ["Semisweet"], "abv": 4.5},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert response.json() == {"id": drink.id, "updated": True}
    db.expire_all()
    row = db.get(Drink, drink.id)
    assert row.name == "Renamed Beer"
    assert row.name_norm == "renamed beer"
    assert row.category == "cider"
    assert row.abv == 4.5
    assert [tag.name for tag in row.tags] == ["Semisweet"]
    assert row.updated_at is not None  # the edit is stamped


def test_drink_update_is_idempotent(authed, drink):
    # Re-posting the same edit lands the same row: the rename's dedupe check
    # excludes the row itself, so the retry is not a collision with itself.
    client, token = authed
    payload = {"name": "Renamed Beer", "category": "beer"}
    headers = {"X-CSRF-Token": token}
    first = client.post(f"/api/drinks/{drink.id}", json=payload, headers=headers)
    second = client.post(f"/api/drinks/{drink.id}", json=payload, headers=headers)
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["updated"] is True


def test_drink_update_rename_to_own_name_is_not_a_collision(authed, drink):
    client, token = authed
    response = client.post(
        f"/api/drinks/{drink.id}",
        json={"name": "test BEER!", "category": "beer"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200


def test_drink_update_rename_collision(authed, drink, db):
    client, token = authed
    other = Drink(
        id=new_id(),
        name="Test Lager",
        name_norm="test lager",
        producer_id=drink.producer_id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(other)
    db.commit()
    response = client.post(
        f"/api/drinks/{drink.id}",
        json={"name": "Test Lager", "category": "beer"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422
    db.expire_all()
    assert db.get(Drink, drink.id).name == "Test Beer"  # unchanged


def test_drink_update_refuses_merged(authed, drink, db):
    client, token = authed
    drink.merged_into = drink.id
    db.commit()
    response = client.post(
        f"/api/drinks/{drink.id}",
        json={"name": "X", "category": "beer"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 409


def test_drink_update_missing_row(authed):
    client, token = authed
    response = client.post(
        f"/api/drinks/{new_id()}",
        json={"name": "X", "category": "beer"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 404


def test_drink_update_rejects_an_overflowing_abv(authed, drink):
    # The edit path coerces the same numbers as create; float(10**400) used
    # to raise an uncaught OverflowError -> 500. It is rejected with a 422.
    client, token = authed
    response = client.post(
        f"/api/drinks/{drink.id}",
        json={"name": "Test Beer", "category": "beer", "abv": 10**400},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_drink_update_rejects_an_infinite_vintage(authed, drink):
    # int(inf) (from JSON 1e400) raised OverflowError on the edit path too.
    client, token = authed
    payload = '{"name": "Test Beer", "category": "beer", "vintage": 1e400}'
    response = client.post(
        f"/api/drinks/{drink.id}",
        content=payload.encode(),
        headers={"Content-Type": "application/json", "X-CSRF-Token": token},
    )
    assert response.status_code == 422


def test_drink_update_moves_producer(authed, drink, db):
    # The payload carries the producer: the move lands, and the dedupe check
    # runs against the target producer (one active drink per producer + name).
    client, token = authed
    second = Producer(
        id=new_id(),
        name="Second Brewery",
        name_norm="second brewery",
        kind="brewery",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(second)
    db.commit()
    response = client.post(
        f"/api/drinks/{drink.id}",
        json={"name": "Test Beer", "category": "beer", "producer_id": second.id},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    db.expire_all()
    assert db.get(Drink, drink.id).producer_id == second.id


def test_drink_update_move_collision(authed, drink, db):
    # Moving onto a producer that already has a drink with this name is a
    # collision: the dedupe check runs against the target producer.
    client, token = authed
    original_producer = drink.producer_id
    second = Producer(
        id=new_id(),
        name="Second Brewery",
        name_norm="second brewery",
        kind="brewery",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    clash = Drink(
        id=new_id(),
        name="Test Beer",
        name_norm="test beer",
        producer_id=second.id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add_all([second, clash])
    db.commit()
    response = client.post(
        f"/api/drinks/{drink.id}",
        json={"name": "Test Beer", "category": "beer", "producer_id": second.id},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "A drink with this name already exists for this producer."
    )
    db.expire_all()
    assert db.get(Drink, drink.id).producer_id == original_producer  # unchanged


def test_drink_update_move_rejects_an_unknown_producer(authed, drink):
    # A producer id that does not resolve is refused, not silently ignored.
    client, token = authed
    response = client.post(
        f"/api/drinks/{drink.id}",
        json={"name": "Test Beer", "category": "beer", "producer_id": new_id()},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "That producer doesn't exist."


def test_drink_update_without_a_producer_leaves_it(authed, drink, db):
    # A payload with no producer_id leaves the row where it is: the producer
    # is optional, and re-posting an older edit still lands.
    client, token = authed
    original_producer = drink.producer_id
    response = client.post(
        f"/api/drinks/{drink.id}",
        json={"name": "Renamed Beer", "category": "beer"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    db.expire_all()
    row = db.get(Drink, drink.id)
    assert row.name == "Renamed Beer"
    assert row.producer_id == original_producer  # unchanged


def test_producer_update_requires_login(client, producer):
    assert client.post(f"/api/producers/{producer.id}", json={}).status_code == 401


def test_producer_update_requires_csrf(authed, producer):
    client, _ = authed
    response = client.post(f"/api/producers/{producer.id}", json={"name": "X", "kind": "brewery"})
    assert response.status_code == 400


def test_producer_update_applies(authed, producer, db):
    client, token = authed
    response = client.post(
        f"/api/producers/{producer.id}",
        json={"name": "Renamed Brewery", "kind": "winery", "location": "Portland"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert response.json() == {"id": producer.id, "updated": True}
    db.expire_all()
    row = db.get(Producer, producer.id)
    assert row.name == "Renamed Brewery"
    assert row.name_norm == "renamed brewery"
    assert row.kind == "winery"
    assert row.location == "Portland"
    assert row.updated_at is not None  # the edit is stamped


def test_producer_update_is_idempotent(authed, producer):
    client, token = authed
    payload = {"name": "Renamed Brewery", "kind": "brewery"}
    headers = {"X-CSRF-Token": token}
    first = client.post(f"/api/producers/{producer.id}", json=payload, headers=headers)
    second = client.post(f"/api/producers/{producer.id}", json=payload, headers=headers)
    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["updated"] is True


def test_producer_update_rename_collision(authed, producer, db):
    client, token = authed
    other = Producer(
        id=new_id(),
        name="Other Brewery",
        name_norm="other brewery",
        kind="brewery",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(other)
    db.commit()
    response = client.post(
        f"/api/producers/{producer.id}",
        json={"name": "Other Brewery", "kind": "brewery"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 422
    db.expire_all()
    assert db.get(Producer, producer.id).name == "Test Brewery"  # unchanged


def test_producer_update_refuses_merged(authed, producer, db):
    client, token = authed
    producer.merged_into = producer.id
    db.commit()
    response = client.post(
        f"/api/producers/{producer.id}",
        json={"name": "X", "kind": "brewery"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 409


def test_producer_update_missing_row(authed):
    client, token = authed
    response = client.post(
        f"/api/producers/{new_id()}",
        json={"name": "X", "kind": "brewery"},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 404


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