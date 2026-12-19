"""Check-in flow (flows.md: check-in / check-in detail): the form, drink
resolution, rating conversion, picker, and soft delete."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.checkins import format_rating, rating_to_stored, validate_rating
from app.models import Checkin, Drink, Producer, User
from app.security import hash_password
from app.util import new_id, utcnow_iso


def _log_in(client, username, password, extract_csrf):
    html = client.get("/login").text
    response = client.post(
        "/login",
        data={
            "username": username,
            "password": password,
            "next": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    return client


@pytest.fixture
def second_user(client, db, extract_csrf):
    """A second account, logged in with its own client."""
    db.add(
        User(
            id=new_id(),
            username="second",
            password_hash=hash_password("password123"),
            is_admin=0,
            created_at=utcnow_iso(),
        )
    )
    db.commit()
    return _log_in(TestClient(client.app), "second", "password123", extract_csrf)


def _log_a_drink(client, drink, extract_csrf, **extra):
    """POST a check-in through the form; returns nothing (assert 303)."""
    html = client.get("/checkins/new").text
    data = {"drink_id": drink.id, "csrf_token": extract_csrf(html)}
    data.update(extra)
    response = client.post("/checkins/new", data=data, follow_redirects=False)
    assert response.status_code == 303
    return response


# --- the form -------------------------------------------------------------------


def test_checkin_form_requires_login(client):
    response = client.get("/checkins/new", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/checkins/new"


def test_checkin_form_renders(signed_up_client):
    response = signed_up_client.get("/checkins/new")
    assert response.status_code == 200
    assert 'name="drink_name"' in response.text
    assert 'name="drink_id"' in response.text
    assert 'name="rating"' in response.text
    assert 'step="0.5"' in response.text
    assert 'name="note"' in response.text
    assert 'name="venue"' in response.text
    # The venue field carries its suggestion typeahead.
    assert 'id="venue-search"' in response.text
    assert '<script src="/static/js/venue_picker.js" defer></script>' in response.text


def test_checkin_form_rating_slider(signed_up_client):
    # The rating slider is an enhancement: it ships hidden — the number field
    # is the field that posts and is the whole story with JS disabled — and a
    # script reveals and syncs it.
    response = signed_up_client.get("/checkins/new")
    assert response.status_code == 200
    assert 'id="rating-input"' in response.text
    assert 'id="rating-slider"' in response.text
    assert 'type="range"' in response.text
    assert 'aria-label="Rating" hidden>' in response.text  # ships hidden
    assert '<script src="/static/js/rating_slider.js" defer></script>' in response.text


def test_checkin_form_prefills_drink(signed_up_client, drink):
    response = signed_up_client.get(f"/checkins/new?drink_id={drink.id}")
    assert response.status_code == 200
    assert f'value="{drink.id}"' in response.text  # the hidden drink_id
    assert 'value="Test Beer"' in response.text  # the box shows the drink


def test_checkin_form_ignores_stale_drink_id(signed_up_client, db, drink):
    drink.active = 0  # simulate a merge (the merge tool is M4)
    db.commit()
    response = signed_up_client.get(f"/checkins/new?drink_id={drink.id}")
    assert response.status_code == 200
    assert f'value="{drink.id}"' not in response.text


# --- creating check-ins ------------------------------------------------------------


def test_checkin_create_happy(signed_up_client, db, drink, extract_csrf):
    response = _log_a_drink(
        signed_up_client, drink, extract_csrf, rating="", note="  Tasty.  ", venue="  Home  "
    )
    assert response.headers["location"] == "/"  # flows.md: back to the timeline
    checkin = db.scalar(select(Checkin))
    assert checkin is not None
    assert checkin.drink_id == drink.id
    assert checkin.user_id == db.scalar(select(User)).id
    assert checkin.rating is None
    assert checkin.note == "Tasty."
    assert checkin.venue == "Home"
    assert checkin.created_at is not None
    assert checkin.logged_at is not None
    assert checkin.deleted == 0


def test_checkin_create_requires_login(client, extract_csrf):
    html = client.get("/login").text
    response = client.post(
        "/checkins/new",
        data={"drink_name": "Test Beer", "csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/checkins/new"


def test_checkin_create_csrf_failure(signed_up_client, drink):
    response = signed_up_client.post("/checkins/new", data={"drink_id": drink.id})
    assert response.status_code == 400


# --- rating: boundaries (design.md §4 half-steps) ----------------------------------


def test_validate_rating_bounds():
    assert validate_rating(0.0) is None  # the valid floor ("didn't like it")
    assert validate_rating(5.0) is None  # the cap is inclusive
    assert validate_rating(0.5) is None
    assert validate_rating(3.5) is None
    assert validate_rating(4.5) is None
    assert validate_rating(-0.5) is not None
    assert validate_rating(5.5) is not None
    assert validate_rating(2.3) is not None  # not a half-step
    assert validate_rating(float("nan")) is not None
    assert validate_rating(float("inf")) is not None


def test_rating_to_stored():
    assert rating_to_stored(0.0) == 0
    assert rating_to_stored(0.5) == 1
    assert rating_to_stored(3.5) == 7
    assert rating_to_stored(4.5) == 9
    assert rating_to_stored(5.0) == 10


def test_format_rating():
    assert format_rating(0) == "0"
    assert format_rating(1) == "0.5"
    assert format_rating(6) == "3"
    assert format_rating(7) == "3.5"
    assert format_rating(10) == "5"


@pytest.mark.parametrize(
    ("raw", "stored"),
    [("0", 0), ("5", 10), ("0.5", 1), ("3.5", 7), ("4.5", 9), ("", None)],
)
def test_checkin_rating_boundaries_over_http(
    signed_up_client, db, drink, extract_csrf, raw, stored
):
    response = _log_a_drink(signed_up_client, drink, extract_csrf, rating=raw)
    assert response.status_code == 303
    checkin = db.scalar(select(Checkin))
    assert checkin is not None
    assert checkin.rating == stored


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("abc", "Rating must be a number."),
        ("nan", "Rating must be a number."),
        ("-0.5", "Rating must be between 0 and 5."),
        ("inf", "Rating must be between 0 and 5."),
        ("5.5", "Rating must be between 0 and 5."),
        ("2.3", "Rating must be in 0.5 steps."),
    ],
)
def test_checkin_rating_invalid(signed_up_client, db, drink, extract_csrf, raw, expected):
    html = signed_up_client.get("/checkins/new").text
    response = signed_up_client.post(
        "/checkins/new",
        data={"drink_id": drink.id, "rating": raw, "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert expected in response.text
    assert f'value="{raw}"' in response.text  # the form is preserved
    assert db.scalar(select(func.count()).select_from(Checkin)) == 0


def test_checkin_create_errors_preserve_form(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/checkins/new").text
    response = signed_up_client.post(
        "/checkins/new",
        data={
            "drink_name": "Nope",
            "rating": "2.3",
            "note": "keep me",
            "venue": "keep me too",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "No drink matches that name." in response.text
    assert "Rating must be in 0.5 steps." in response.text
    assert 'value="Nope"' in response.text
    assert 'value="2.3"' in response.text
    assert "keep me" in response.text
    assert 'value="keep me too"' in response.text
    assert db.scalar(select(func.count()).select_from(Checkin)) == 0


# --- drink resolution (the no-JS path) ------------------------------------------------


def test_checkin_create_resolves_typed_drink_name(signed_up_client, db, drink, extract_csrf):
    html = signed_up_client.get("/checkins/new").text
    response = signed_up_client.post(
        "/checkins/new",
        data={"drink_name": "  TEST BEER!  ", "csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    checkin = db.scalar(select(Checkin))
    assert checkin is not None
    assert checkin.drink_id == drink.id


def test_checkin_create_drink_not_found(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/checkins/new").text
    response = signed_up_client.post(
        "/checkins/new",
        data={"drink_name": "Nope Beer", "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "No drink matches that name." in response.text
    # The inline "create this drink" handoff, name pre-filled (Jinja escapes
    # the & in the href).
    assert 'href="/drinks/new?name=Nope%20Beer&amp;return_to=/checkins/new"' in response.text
    assert db.scalar(select(func.count()).select_from(Checkin)) == 0


def test_checkin_create_drink_multiple_matches(signed_up_client, db, producer, extract_csrf):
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
    for row in (producer, other):
        db.add(
            Drink(
                id=new_id(),
                name="Test Beer",
                name_norm="test beer",
                producer_id=row.id,
                category="beer",
                created_by="seed",
                created_at=utcnow_iso(),
            )
        )
    db.commit()
    html = signed_up_client.get("/checkins/new").text
    response = signed_up_client.post(
        "/checkins/new",
        data={"drink_name": "Test Beer", "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "Multiple drinks match that name." in response.text
    assert db.scalar(select(func.count()).select_from(Checkin)) == 0


def test_checkin_create_missing_drink(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/checkins/new").text
    response = signed_up_client.post("/checkins/new", data={"csrf_token": extract_csrf(html)})
    assert response.status_code == 200
    assert "Drink is required." in response.text
    assert db.scalar(select(func.count()).select_from(Checkin)) == 0


def test_checkin_create_drink_id_wins(signed_up_client, db, drink, extract_csrf):
    # The picker sets both fields; drink_id is the truth.
    response = _log_a_drink(signed_up_client, drink, extract_csrf, drink_name="something else")
    assert response.status_code == 303
    checkin = db.scalar(select(Checkin))
    assert checkin is not None
    assert checkin.drink_id == drink.id


def test_checkin_create_merged_drink_id(signed_up_client, db, drink, extract_csrf):
    drink.active = 0  # simulate a merge (the merge tool is M4)
    db.commit()
    html = signed_up_client.get("/checkins/new").text
    response = signed_up_client.post(
        "/checkins/new",
        data={"drink_id": drink.id, "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "That drink doesn&#39;t exist." in response.text
    assert db.scalar(select(func.count()).select_from(Checkin)) == 0


# --- the drink picker -------------------------------------------------------------------


def test_checkin_pick_returns_drink_rows(client, drink):
    # Public: the picker serves catalog data, like /search. The rows answer
    # as JSON — the picker merges local and server rows itself.
    response = client.get("/checkins/pick", params={"q": "test"})
    assert response.status_code == 200
    assert response.json() == {
        "drinks": [
            {
                "id": drink.id,
                "name": "Test Beer",
                "producer_name": "Test Brewery",
                "category": "beer",
            }
        ],
        "create_url": None,
    }


def test_checkin_pick_no_matches_offers_create_handoff(client):
    response = client.get("/checkins/pick", params={"q": "zzz"})
    assert response.status_code == 200
    body = response.json()
    assert body["drinks"] == []
    assert body["create_url"] == "/drinks/new?name=zzz&return_to=/checkins/new"


def test_checkin_pick_empty_query(client):
    response = client.get("/checkins/pick")
    assert response.status_code == 200
    assert response.json() == {"drinks": [], "create_url": None}


def test_checkin_pick_capped(client, db, producer):
    for index in range(12):
        db.add(
            Drink(
                id=new_id(),
                name=f"Bulk Beer {index:02d}",
                name_norm=f"bulk beer {index:02d}",
                producer_id=producer.id,
                category="beer",
                created_by="seed",
                created_at=utcnow_iso(),
            )
        )
    db.commit()
    response = client.get("/checkins/pick", params={"q": "bulk"})
    assert len(response.json()["drinks"]) == 10


# --- venue suggestions --------------------------------------------------------------------


def _tester_id(db):
    return db.scalar(select(User).where(User.username == "tester")).id


def test_checkin_venues_suggest_own_venues(signed_up_client, db, drink, seed_checkin):
    # Most recently used first; a venue used twice is suggested once, under
    # its latest use.
    user_id = _tester_id(db)
    seed_checkin(drink, user_id=user_id, venue="Home Bar", created_at="2026-01-01T10:00:00Z")
    seed_checkin(drink, user_id=user_id, venue="Taphouse", created_at="2026-01-02T10:00:00Z")
    seed_checkin(drink, user_id=user_id, venue="Home Bar", created_at="2026-01-03T10:00:00Z")
    response = signed_up_client.get("/checkins/venues")
    assert response.status_code == 200
    assert response.json()["venues"] == ["Home Bar", "Taphouse"]


def test_checkin_venues_filter_by_query(signed_up_client, db, drink, seed_checkin):
    # A case-insensitive substring of the venue as stored.
    user_id = _tester_id(db)
    seed_checkin(drink, user_id=user_id, venue="Home Bar", created_at="2026-01-01T10:00:00Z")
    seed_checkin(drink, user_id=user_id, venue="Taphouse", created_at="2026-01-02T10:00:00Z")
    response = signed_up_client.get("/checkins/venues", params={"q": "HOM"})
    assert response.json()["venues"] == ["Home Bar"]


def test_checkin_venues_exclude_other_users(
    signed_up_client, second_user, db, drink, seed_checkin
):
    # Check-ins are self-only: another user's venue is never suggested.
    second_id = db.scalar(select(User).where(User.username == "second")).id
    seed_checkin(drink, user_id=second_id, venue="Second's Pub", created_at="2026-01-02T10:00:00Z")
    seed_checkin(drink, user_id=_tester_id(db), venue="Home Bar", created_at="2026-01-01T10:00:00Z")
    response = signed_up_client.get("/checkins/venues")
    assert response.json()["venues"] == ["Home Bar"]


def test_checkin_venues_exclude_deleted(signed_up_client, db, drink, seed_checkin):
    # A tombstoned check-in's venue is not a suggestion.
    user_id = _tester_id(db)
    seed_checkin(
        drink, user_id=user_id, venue="Home Bar",
        created_at="2026-01-01T10:00:00Z", deleted=1,
    )
    seed_checkin(drink, user_id=user_id, venue="Taphouse", created_at="2026-01-02T10:00:00Z")
    response = signed_up_client.get("/checkins/venues")
    assert response.json()["venues"] == ["Taphouse"]


def test_checkin_venues_require_login(client):
    response = client.get("/checkins/venues")
    assert response.status_code == 401
    # The endpoint answers JSON, so an anonymous caller gets a JSON error,
    # not the HTML error page.
    assert response.json()["detail"]


def test_checkin_venues_capped(signed_up_client, db, drink, seed_checkin):
    user_id = _tester_id(db)
    for index in range(25):
        seed_checkin(
            drink,
            user_id=user_id,
            venue=f"Venue {index:02d}",
            created_at=f"2026-01-{index + 1:02d}T10:00:00Z",
        )
    response = signed_up_client.get("/checkins/venues")
    assert len(response.json()["venues"]) == 20


# --- check-in detail ---------------------------------------------------------------------


def test_checkin_detail_requires_login(client, drink, seed_checkin):
    checkin = seed_checkin(drink)
    response = client.get(f"/checkins/{checkin.id}", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/login?next=/checkins/{checkin.id}"


def test_checkin_detail_renders(signed_up_client, db, drink, extract_csrf):
    _log_a_drink(signed_up_client, drink, extract_csrf, rating="3.5", note="Tasty.", venue="Home")
    checkin = db.scalar(select(Checkin))
    response = signed_up_client.get(f"/checkins/{checkin.id}")
    assert response.status_code == 200
    assert "/drinks/test-beer" in response.text  # the drink link, by slug
    assert "/u/tester" in response.text  # the user link
    assert "Rating: 3.5" in response.text
    assert "Venue: Home" in response.text
    assert "Tasty." in response.text
    assert "Delete" in response.text  # the owner action


def test_checkin_detail_other_user_has_no_delete(
    signed_up_client, db, drink, second_user, extract_csrf
):
    _log_a_drink(signed_up_client, drink, extract_csrf)
    checkin = db.scalar(select(Checkin))
    response = second_user.get(f"/checkins/{checkin.id}")
    assert response.status_code == 200
    assert "Delete" not in response.text


def test_checkin_detail_deleted_user_placeholder(signed_up_client, drink, seed_checkin):
    # Account deletion keeps check-ins; the id dangles (design.md §4/§5).
    checkin = seed_checkin(drink)
    response = signed_up_client.get(f"/checkins/{checkin.id}")
    assert response.status_code == 200
    assert "deleted user" in response.text
    assert "/u/" not in response.text


def test_checkin_detail_404(signed_up_client):
    assert signed_up_client.get("/checkins/nope").status_code == 404


def test_checkin_detail_malformed_id_is_404(client):
    # A malformed id is rejected with a 404 rather than bounced to login: an
    # id carrying a `#` or `&` would corrupt the post-login redirect target.
    response = client.get("/checkins/abc%23def", follow_redirects=False)
    assert response.status_code == 404


def test_checkin_detail_tombstone(signed_up_client, drink, seed_checkin):
    checkin = seed_checkin(drink, deleted=1)
    response = signed_up_client.get(f"/checkins/{checkin.id}")
    assert response.status_code == 200
    assert "This check-in was deleted." in response.text
    assert "Delete" not in response.text  # no action on a tombstone


# --- soft delete ----------------------------------------------------------------------------


def test_checkin_delete_owner(signed_up_client, db, drink, extract_csrf):
    _log_a_drink(signed_up_client, drink, extract_csrf)
    checkin = db.scalar(select(Checkin))
    html = signed_up_client.get(f"/checkins/{checkin.id}").text
    response = signed_up_client.post(
        f"/checkins/{checkin.id}/delete",
        data={"csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/checkins/{checkin.id}"
    db.expire_all()
    assert db.get(Checkin, checkin.id).deleted == 1  # tombstoned, never removed
    page = signed_up_client.get(f"/checkins/{checkin.id}")
    assert "This check-in was deleted." in page.text


def test_checkin_delete_other_user_denied(signed_up_client, db, drink, second_user, extract_csrf):
    _log_a_drink(signed_up_client, drink, extract_csrf)
    checkin = db.scalar(select(Checkin))
    # The token is stateless: any valid one works, even from a page without
    # the (hidden-from-non-owners) delete form.
    html = second_user.get("/checkins/new").text
    response = second_user.post(
        f"/checkins/{checkin.id}/delete",
        data={"csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 403
    db.expire_all()
    assert db.get(Checkin, checkin.id).deleted == 0


def test_checkin_delete_requires_login(client, drink, extract_csrf, seed_checkin):
    checkin = seed_checkin(drink)
    html = client.get("/login").text
    response = client.post(
        f"/checkins/{checkin.id}/delete",
        data={"csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/login?next=/checkins/{checkin.id}"


def test_checkin_delete_csrf_failure(signed_up_client, db, drink, extract_csrf):
    _log_a_drink(signed_up_client, drink, extract_csrf)
    checkin = db.scalar(select(Checkin))
    response = signed_up_client.post(f"/checkins/{checkin.id}/delete", data={})
    assert response.status_code == 400


def test_checkin_delete_404(signed_up_client, extract_csrf):
    html = signed_up_client.get("/checkins/new").text
    response = signed_up_client.post(
        "/checkins/nope/delete", data={"csrf_token": extract_csrf(html)}
    )
    assert response.status_code == 404


def test_checkin_delete_malformed_id_is_404(client, extract_csrf):
    # The delete route bounces to login when the session is gone; a malformed
    # id is rejected first, since a `#` or `&` in one would corrupt that
    # bounce-back's redirect target.
    html = client.get("/login").text
    response = client.post(
        "/checkins/abc%23def/delete",
        data={"csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 404
