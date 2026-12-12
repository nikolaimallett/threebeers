from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.catalog import (
    VINTAGE_MIN,
    find_duplicate_drink,
    find_duplicate_producer,
    normalize_name,
    validate_abv,
    validate_vintage,
)
from app.models import Drink, Producer, User
from app.util import new_id, utcnow_iso


@pytest.fixture
def create_producer(signed_up_client, db, extract_csrf):
    def _create(name="Test Brewery", kind="brewery"):
        html = signed_up_client.get("/producers/new").text
        response = signed_up_client.post(
            "/producers/new",
            data={
                "name": name,
                "kind": kind,
                "location": "",
                "notes": "",
                "return_to": "",
                "csrf_token": extract_csrf(html),
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        db.expire_all()
        return db.scalar(select(Producer).where(Producer.name == name.strip()))

    return _create


# --- name normalization -------------------------------------------------------


def test_normalize_name():
    assert normalize_name("O'Brew!") == "obrew"
    assert normalize_name("  Cascade  Brewing Co.  ") == "cascade brewing co"
    assert normalize_name("BÔP!") == "bôp"  # unicode letters survive


# --- producer creation --------------------------------------------------------


def test_producer_form_requires_login(client):
    response = client.get("/producers/new", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/producers/new"


def test_producer_form_renders(signed_up_client):
    response = signed_up_client.get("/producers/new")
    assert response.status_code == 200
    assert 'name="name"' in response.text
    assert 'name="kind"' in response.text
    for kind in ("brewery", "cidery", "winery", "meadery", "distillery", "popmaker", "other"):
        assert f'value="{kind}"' in response.text


def test_producer_create_happy(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/producers/new").text
    response = signed_up_client.post(
        "/producers/new",
        data={
            "name": "  O'Brew!  ",
            "kind": "brewery",
            "location": "  Portland, OR  ",
            "notes": "",
            "return_to": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    producer = db.scalar(select(Producer))
    assert producer is not None
    assert producer.name == "O'Brew!"
    assert producer.name_norm == "obrew"
    assert producer.kind == "brewery"
    assert producer.location == "Portland, OR"
    assert producer.notes is None
    assert producer.created_by == db.scalar(select(User)).id

    page = signed_up_client.get(response.headers["location"])
    assert page.status_code == 200
    assert "O&#39;Brew!" in page.text  # Jinja escapes the apostrophe


def test_producer_create_duplicate_prompt(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/producers/new").text
    signed_up_client.post(
        "/producers/new",
        data={"name": "Test Brewery", "kind": "brewery", "csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    # The same name in different case/punctuation is a duplicate:
    html = signed_up_client.get("/producers/new").text
    response = signed_up_client.post(
        "/producers/new",
        data={"name": "test BREWERY!", "kind": "brewery", "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "use it instead?" in response.text
    existing = db.scalar(select(Producer))
    assert f"/producers/{existing.id}" in response.text
    assert db.scalar(select(func.count()).select_from(Producer)) == 1


def test_producer_create_invalid(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/producers/new").text
    response = signed_up_client.post(
        "/producers/new",
        data={"name": "", "kind": "bakery", "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "Name is required." in response.text
    assert "Pick a kind." in response.text
    assert db.scalar(select(func.count()).select_from(Producer)) == 0


def test_producer_create_csrf_failure(signed_up_client):
    response = signed_up_client.post(
        "/producers/new", data={"name": "Test Brewery", "kind": "brewery"}
    )
    assert response.status_code == 400


def test_producer_detail_is_public(client, signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/producers/new").text
    signed_up_client.post(
        "/producers/new",
        data={"name": "Test Brewery", "kind": "brewery", "csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    producer = db.scalar(select(Producer))
    visitor = TestClient(client.app)  # logged out
    response = visitor.get(f"/producers/{producer.id}")
    assert response.status_code == 200
    assert "Test Brewery" in response.text


def test_producer_detail_404(signed_up_client):
    assert signed_up_client.get("/producers/nope").status_code == 404


def test_producer_detail_links_to_drink_form(signed_up_client, create_producer):
    producer = create_producer()
    page = signed_up_client.get(f"/producers/{producer.id}")
    assert f"/drinks/new?producer_id={producer.id}" in page.text


# --- drink creation -----------------------------------------------------------


def test_drink_form_requires_login(client):
    response = client.get("/drinks/new", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/drinks/new"


def test_drink_form_renders_producers(signed_up_client, create_producer):
    producer = create_producer()
    response = signed_up_client.get("/drinks/new")
    assert response.status_code == 200
    assert producer.name in response.text
    for category in ("beer", "cider", "wine", "mead", "spirits", "pop"):
        assert f'value="{category}"' in response.text
    assert "/producers/new?return_to=/drinks/new" in response.text
    # Nothing is preselected: the placeholder must come before the categories.
    assert "— pick a category —" in response.text


def test_drink_create_missing_category(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "Pick a category." in response.text
    assert db.scalar(select(func.count()).select_from(Drink)) == 0


def test_drink_create_happy(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "  Test Beer!  ",
            "producer_id": producer.id,
            "category": "beer",
            "style": "  Pale Ale  ",
            "abv": "5.5",
            "vintage": "",
            "notes": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303

    drink = db.scalar(select(Drink))
    assert drink is not None
    assert drink.name == "Test Beer!"
    assert drink.name_norm == "test beer"
    assert drink.producer_id == producer.id
    assert drink.category == "beer"
    assert drink.style == "Pale Ale"
    assert drink.abv == 5.5
    assert drink.vintage is None
    assert drink.active == 1
    assert drink.created_by == db.scalar(select(User)).id

    page = signed_up_client.get(response.headers["location"])
    assert page.status_code == 200
    assert "Test Beer!" in page.text
    assert producer.name in page.text  # producer link
    assert "5.5" in page.text


def test_drink_create_duplicate_prompt(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    html = signed_up_client.get("/drinks/new").text
    signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    # Same (producer, name) in different case/punctuation is a duplicate:
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "test BEER!",
            "producer_id": producer.id,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "use it instead?" in response.text
    existing = db.scalar(select(Drink))
    # The prompt jumps to the check-in form with the drink filled in
    # (flows.md: create drink — "jump straight to check-in").
    assert f"/checkins/new?drink_id={existing.id}" in response.text
    assert db.scalar(select(func.count()).select_from(Drink)) == 1


def test_drink_same_name_different_producer_allowed(
    signed_up_client, db, extract_csrf, create_producer
):
    first = create_producer(name="Brewery One")
    second = create_producer(name="Brewery Two")
    for producer in (first, second):
        html = signed_up_client.get("/drinks/new").text
        response = signed_up_client.post(
            "/drinks/new",
            data={
                "name": "Test Beer",
                "producer_id": producer.id,
                "category": "beer",
                "csrf_token": extract_csrf(html),
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
    assert db.scalar(select(func.count()).select_from(Drink)) == 2


def test_drink_create_missing_producer(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": "",
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "Pick a producer." in response.text
    assert db.scalar(select(func.count()).select_from(Drink)) == 0


def test_drink_create_unknown_producer(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": "bogus",
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "Pick a producer." in response.text


def test_drink_create_bad_values(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "whiskey",
            "style": "",
            "abv": "five",
            "vintage": "twenty",
            "notes": "",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "Pick a category." in response.text
    assert "ABV must be a number." in response.text
    assert "Vintage must be a whole number." in response.text
    assert 'value="five"' in response.text  # values preserved
    assert db.scalar(select(func.count()).select_from(Drink)) == 0


def test_drink_create_csrf_failure(signed_up_client, create_producer):
    producer = create_producer()
    response = signed_up_client.post(
        "/drinks/new",
        data={"name": "Test Beer", "producer_id": producer.id, "category": "beer"},
    )
    assert response.status_code == 400


# --- ABV / vintage bounds -------------------------------------------------------


def test_validate_abv_bounds():
    assert validate_abv(0.0) is None  # non-alcoholic is valid
    assert validate_abv(5.5) is None
    assert validate_abv(100.0) is None  # the cap is inclusive
    assert validate_abv(-0.1) is not None
    assert validate_abv(100.1) is not None
    assert validate_abv(float("nan")) is not None  # comparisons miss it; the check catches it
    assert validate_abv(float("inf")) is not None


def test_validate_vintage_bounds():
    year = datetime.now(UTC).year
    assert validate_vintage(VINTAGE_MIN) is None
    assert validate_vintage(year) is None
    assert validate_vintage(year + 1) is None  # wine futures
    assert validate_vintage(VINTAGE_MIN - 1) is not None
    assert validate_vintage(year + 2) is not None


def test_drink_create_abv_out_of_bounds(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "abv": "-5",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "ABV cannot be negative." in response.text
    assert 'value="-5"' in response.text  # form preserved
    assert db.scalar(select(func.count()).select_from(Drink)) == 0


def test_drink_create_vintage_out_of_bounds(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Wine",
            "producer_id": producer.id,
            "category": "wine",
            "vintage": "999",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "Vintage must be 1000 or later." in response.text
    assert db.scalar(select(func.count()).select_from(Drink)) == 0


def test_drink_create_zero_abv_and_next_year_vintage_ok(
    signed_up_client, db, extract_csrf, create_producer
):
    producer = create_producer()
    year = datetime.now(UTC).year
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "abv": "0",
            "vintage": str(year + 1),
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    drink = db.scalar(select(Drink))
    assert drink.abv == 0.0
    assert drink.vintage == year + 1


def test_drink_detail_404(signed_up_client):
    assert signed_up_client.get("/drinks/nope").status_code == 404


# --- return_to handoff --------------------------------------------------------


def test_producer_return_to_handoff(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/producers/new?return_to=/drinks/new").text
    assert 'name="return_to" value="/drinks/new"' in html
    response = signed_up_client.post(
        "/producers/new",
        data={
            "name": "Handoff Brewery",
            "kind": "brewery",
            "return_to": "/drinks/new",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    producer = db.scalar(select(Producer).where(Producer.name == "Handoff Brewery"))
    assert response.headers["location"] == f"/drinks/new?producer_id={producer.id}"

    # The drink form comes back with the producer preselected:
    page = signed_up_client.get(response.headers["location"])
    assert f'<option value="{producer.id}" selected>' in page.text


def test_producer_return_to_garbage_ignored(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/producers/new").text
    response = signed_up_client.post(
        "/producers/new",
        data={
            "name": "Handoff Brewery",
            "kind": "brewery",
            "return_to": "http://evil.example",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/producers/")


# --- the check-in handoff (check-in slice) ------------------------------------------


def test_drink_form_accepts_name_and_return_to(signed_up_client):
    response = signed_up_client.get(
        "/drinks/new", params={"name": "Handoff Beer", "return_to": "/checkins/new"}
    )
    assert response.status_code == 200
    assert 'value="Handoff Beer"' in response.text
    assert 'name="return_to" value="/checkins/new"' in response.text


def test_drink_form_return_to_garbage_ignored(signed_up_client):
    response = signed_up_client.get("/drinks/new", params={"return_to": "http://evil.example"})
    assert 'name="return_to"' not in response.text


def test_drink_create_return_to_checkin(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    html = signed_up_client.get("/drinks/new?return_to=/checkins/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Handoff Beer",
            "producer_id": producer.id,
            "category": "beer",
            "return_to": "/checkins/new",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    drink = db.scalar(select(Drink))
    assert response.headers["location"] == f"/checkins/new?drink_id={drink.id}"


def test_drink_detail_offers_log_a_drink(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    html = signed_up_client.get("/drinks/new").text
    signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    drink = db.scalar(select(Drink))
    page = signed_up_client.get(f"/drinks/{drink.id}")
    assert f"/checkins/new?drink_id={drink.id}" in page.text


# --- the centralized dedupe routine -------------------------------------------


def test_dedupe_routine_excludes_merged_drink(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    html = signed_up_client.get("/drinks/new").text
    signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    drink = db.scalar(select(Drink))
    drink.active = 0  # simulate a merge (the merge tool is M4)
    db.commit()
    db.expire_all()
    assert find_duplicate_drink(db, producer.id, "test beer") is None


def test_dedupe_routine_excludes_merged_producer(signed_up_client, db, create_producer):
    merged = create_producer(name="Test Brewery")
    survivor = create_producer(name="Survivor Brewery")
    merged.merged_into = survivor.id  # simulate a merge (the merge tool is M4)
    db.commit()
    db.expire_all()
    assert find_duplicate_producer(db, "test brewery") is None


# --- index pages (search slice) ---------------------------------------------------


def _make_producer(db, name="Test Brewery"):
    producer = Producer(
        id=new_id(),
        name=name,
        name_norm=normalize_name(name),
        kind="brewery",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(producer)
    db.commit()
    return producer


def _make_drink(db, producer, name="Test Beer", category="beer", style=None):
    drink = Drink(
        id=new_id(),
        name=name,
        name_norm=normalize_name(name),
        producer_id=producer.id,
        category=category,
        style=style,
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(drink)
    db.commit()
    return drink


def test_drinks_index_lists_live_drinks_sorted(client, db):
    producer = _make_producer(db)
    _make_drink(db, producer, "Zeta")
    _make_drink(db, producer, "Alpha", style="Pale Ale")
    merged = _make_drink(db, producer, "Merged One")
    merged.active = 0  # simulate a merge (the merge tool is M4)
    db.commit()

    response = client.get("/drinks")  # the index is public
    assert response.status_code == 200
    assert response.text.index("Alpha") < response.text.index("Zeta")
    assert "Merged One" not in response.text
    assert f"/producers/{producer.id}" in response.text


def test_drinks_index_empty(client):
    response = client.get("/drinks")
    assert response.status_code == 200
    assert "No drinks yet." in response.text


def test_producers_index_lists_live_sorted(client, db):
    _make_producer(db, "Zeta Brewery")
    _make_producer(db, "Alpha Brewery")
    merged = _make_producer(db, "Merged Brewery")
    survivor = _make_producer(db, "Survivor Brewery")
    merged.merged_into = survivor.id  # simulate a merge (the merge tool is M4)
    db.commit()

    response = client.get("/producers")
    assert response.status_code == 200
    assert response.text.index("Alpha Brewery") < response.text.index("Zeta Brewery")
    assert "Merged Brewery" not in response.text


def test_producers_index_empty(client):
    response = client.get("/producers")
    assert response.status_code == 200
    assert "No producers yet." in response.text


def test_producer_detail_lists_drinks(signed_up_client, db, create_producer):
    producer = create_producer()
    drink = _make_drink(db, producer, "Test Beer", style="Pale Ale")
    page = signed_up_client.get(f"/producers/{producer.id}")
    assert page.status_code == 200
    assert f"/drinks/{drink.id}" in page.text
    assert "Test Beer" in page.text
    assert "beer" in page.text
    assert "Pale Ale" in page.text
