"""Profile (flows.md: profile): identity, stats, activity grid, and
check-in history."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.models import User


@pytest.fixture
def tester(db):
    """The signed-up user row."""
    return db.scalar(select(User))


# --- access ------------------------------------------------------------------------


def test_profile_requires_login(client):
    response = client.get("/u/tester", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/u/tester"


def test_profile_404_unknown(signed_up_client):
    assert signed_up_client.get("/u/nope").status_code == 404


def test_profile_case_insensitive(signed_up_client):
    # Usernames are stored lowercased; lookups are case-insensitive like
    # login (flows.md: login).
    response = signed_up_client.get("/u/TESTER")
    assert response.status_code == 200


# --- identity and stats ---------------------------------------------------------------


def test_profile_renders_empty(signed_up_client):
    response = signed_up_client.get("/u/tester")
    assert response.status_code == 200
    assert "tester" in response.text
    assert "joined" in response.text
    assert "0 check-ins" in response.text
    assert "0 unique drinks" in response.text
    assert "No check-ins yet." in response.text
    assert 'class="activity"' in response.text  # the grid is always there


def test_profile_displays_name(signed_up_client, db, tester):
    tester.display_name = "Tester"
    db.commit()
    response = signed_up_client.get("/u/tester")
    assert "<h1>Tester</h1>" in response.text


def test_profile_stats_count_live_checkins(signed_up_client, db, tester, drink, seed_checkin):
    # Two live check-ins on the same drink + one deleted: the stats count
    # the live two and one unique drink (deleted rows count nowhere).
    seed_checkin(drink, user_id=tester.id)
    seed_checkin(drink, user_id=tester.id)
    seed_checkin(drink, user_id=tester.id, deleted=1)
    response = signed_up_client.get("/u/tester")
    assert "2 check-ins" in response.text
    assert "1 unique drink" in response.text


# --- history -------------------------------------------------------------------------


def test_profile_entry_fields(signed_up_client, db, tester, drink, seed_checkin):
    seed_checkin(drink, user_id=tester.id, rating=7, note="Tasty.", venue="Home")
    response = signed_up_client.get("/u/tester")
    assert "/drinks/test-beer" in response.text  # the drink link, by slug
    assert "/u/tester" in response.text  # the user link
    assert "3.5" in response.text  # the rating, number-only
    assert "Tasty." in response.text
    assert "Home" in response.text


def test_profile_entry_links_checkin_detail(signed_up_client, db, tester, drink, seed_checkin):
    # The shared entry partial links the timestamp on every list (flows.md:
    # timeline — tap an entry -> check-in detail).
    checkin = seed_checkin(drink, user_id=tester.id)
    response = signed_up_client.get("/u/tester")
    assert f'href="/checkins/{checkin.id}"' in response.text


def test_profile_history_newest_first(signed_up_client, db, tester, drink, seed_checkin):
    # Markers are suffixes: "older" alone collides with the word
    # "placeholder" in the header search input.
    seed_checkin(
        drink,
        user_id=tester.id,
        created_at="2026-12-01T10:00:00.000000+00:00",
        note="older-note",
    )
    seed_checkin(
        drink,
        user_id=tester.id,
        created_at="2026-12-10T10:00:00.000000+00:00",
        note="newer-note",
    )
    response = signed_up_client.get("/u/tester")
    assert response.text.index("newer-note") < response.text.index("older-note")


def test_profile_hides_deleted_from_history(signed_up_client, db, tester, drink, seed_checkin):
    seed_checkin(drink, user_id=tester.id, note="live")
    seed_checkin(drink, user_id=tester.id, note="gone", deleted=1)
    response = signed_up_client.get("/u/tester")
    assert "live" in response.text
    assert "gone" not in response.text


def test_profile_load_more(signed_up_client, db, tester, drink, seed_checkin):
    for index in range(25):
        seed_checkin(
            drink,
            user_id=tester.id,
            created_at=f"2026-12-{index + 1:02d}T10:00:00.000000+00:00",
            note=f"note {index:02d}",
        )
    response = signed_up_client.get("/u/tester")
    assert "note 24" in response.text  # newest
    assert "note 05" in response.text  # the 20th
    assert "note 04" not in response.text
    assert "?page=2" in response.text

    response = signed_up_client.get("/u/tester", params={"page": "2"})
    assert "note 04" in response.text
    assert "note 00" in response.text
    assert "?page=3" not in response.text  # no further pages


def test_profile_page_garbage_falls_back_to_first(
    signed_up_client, db, tester, drink, seed_checkin
):
    seed_checkin(drink, user_id=tester.id, note="the one")
    for page in ("abc", "0", "-2"):
        response = signed_up_client.get("/u/tester", params={"page": page})
        assert response.status_code == 200
        assert "the one" in response.text


# --- the activity grid ------------------------------------------------------------------


def test_profile_grid_is_weekday_rows(signed_up_client):
    # GitHub-style (flows.md: profile): seven weekday rows, one column per
    # week — the grid stays wide and short instead of a tall column.
    response = signed_up_client.get("/u/tester")
    assert response.text.count("<tr>") == 7


def test_profile_grid_levels(signed_up_client, db, tester, drink, seed_checkin):
    seed_checkin(drink, user_id=tester.id)  # one check-in today -> level 1
    response = signed_up_client.get("/u/tester")
    assert 'class="l1"' in response.text
    today = datetime.now(UTC).date().isoformat()
    assert f'title="{today}: 1 check-in"' in response.text


def test_profile_grid_buckets(signed_up_client, db, tester, drink, seed_checkin):
    for _ in range(6):  # six check-ins today -> level 3 (6+)
        seed_checkin(drink, user_id=tester.id)
    response = signed_up_client.get("/u/tester")
    assert 'class="l3"' in response.text
