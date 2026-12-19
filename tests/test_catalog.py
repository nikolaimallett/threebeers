from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.catalog import (
    VINTAGE_MIN,
    find_duplicate_drink,
    find_duplicate_producer,
    normalize_name,
    resolve_tags,
    validate_abv,
    validate_vintage,
)
from app.models import Drink, Producer, Tag, User
from app.routers import catalog as catalog_router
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
    assert "/producers/test-brewery" in response.text  # the use-it-instead link, by slug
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


# --- producer stats -------------------------------------------------------------------


def test_producer_detail_average_pooled_over_drinks(
    signed_up_client, db, producer, drink, seed_checkin
):
    # The average pools over the producer's drinks: (3.5 + 4.5) / 2 = 4.
    other = Drink(
        id=new_id(),
        name="Test Lager",
        name_norm="test lager",
        producer_id=producer.id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(other)
    db.commit()
    seed_checkin(drink, rating=7)  # 3.5
    seed_checkin(other, rating=9)  # 4.5
    seed_checkin(other)  # unrated: counts nowhere
    response = signed_up_client.get(f"/producers/{producer.id}")
    assert "4 average from 2 check-ins" in response.text


def test_producer_detail_average_excludes_deleted_and_other_producers(
    signed_up_client, db, producer, drink, seed_checkin, create_producer
):
    seed_checkin(drink, rating=7)
    seed_checkin(drink, rating=9, deleted=1)  # deleted: counts nowhere
    other_producer = create_producer(name="Other Brewery")
    other_drink = Drink(
        id=new_id(),
        name="Test Beer",
        name_norm="test beer",
        producer_id=other_producer.id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(other_drink)
    db.commit()
    seed_checkin(other_drink, rating=1)  # another producer: counts nowhere
    response = signed_up_client.get(f"/producers/{producer.id}")
    assert "3.5 average from 1 check-in" in response.text


def test_producer_detail_average_excludes_inactive_drinks(
    signed_up_client, db, producer, drink, seed_checkin
):
    seed_checkin(drink, rating=7)
    drink.active = 0  # simulate a merge (the merge tool is M4)
    db.commit()
    response = signed_up_client.get(f"/producers/{producer.id}")
    assert "average" not in response.text


def test_producer_detail_no_stats_line_when_unrated(
    signed_up_client, db, producer, drink, seed_checkin
):
    seed_checkin(drink)  # unrated
    response = signed_up_client.get(f"/producers/{producer.id}")
    assert "average" not in response.text


# --- drink creation -----------------------------------------------------------


def test_drink_form_requires_login(client):
    response = client.get("/drinks/new", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/drinks/new"


def test_drink_form_renders(signed_up_client):
    response = signed_up_client.get("/drinks/new")
    assert response.status_code == 200
    # The producer field is a search picker: a hidden id plus the typed-name
    # input the server resolves without JS (flows.md: create drink).
    assert 'name="producer_id"' in response.text
    assert 'name="producer_name"' in response.text
    for category in ("beer", "cider", "wine", "mead", "spirits", "pop"):
        assert f'value="{category}"' in response.text
    assert "/producers/new?return_to=/drinks/new" in response.text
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


# --- dedupe races ------------------------------------------------------------------
#
# The dedupe checks are check-then-insert: two concurrent creates can both
# pass the check and both insert. The unique indexes (design.md §4, migration
# 0008) are the last line of defense — the loser of the race gets an integrity
# error, and each write site turns it into its ordinary duplicate response.
# The races are faked here by reporting "no duplicate" from the check that
# runs before the insert: the index refuses the insert for real, and the
# site's handler re-checks for real and answers the duplicate.


def test_producer_create_race_lands_the_duplicate_prompt(
    signed_up_client, db, extract_csrf, create_producer, monkeypatch
):
    create_producer()  # the first create lands (the real check finds nothing)

    real_check = catalog_router.find_duplicate_producer
    state = {"raced": True}

    def racing_check(db_, name_norm):
        if state["raced"]:
            state["raced"] = False
            return None
        return real_check(db_, name_norm)

    monkeypatch.setattr(catalog_router, "find_duplicate_producer", racing_check)
    html = signed_up_client.get("/producers/new").text
    response = signed_up_client.post(
        "/producers/new",
        data={"name": "Test Brewery", "kind": "brewery", "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "use it instead?" in response.text
    assert db.scalar(select(func.count()).select_from(Producer)) == 1


def test_producer_rename_race_lands_the_collision(signed_up_client, db, extract_csrf, monkeypatch):
    for name in ("Old Name", "Test Brewery"):
        db.add(
            Producer(
                id=new_id(),
                name=name,
                name_norm=normalize_name(name),
                kind="brewery",
                created_by="seed",
                created_at=utcnow_iso(),
                updated_at=utcnow_iso(),
            )
        )
    db.commit()
    old = db.scalar(select(Producer).where(Producer.name == "Old Name"))

    html = signed_up_client.get(f"/producers/{old.id}/edit").text
    real_check = catalog_router.find_duplicate_producer
    state = {"raced": True}

    def racing_check(db_, name_norm):
        if state["raced"]:
            state["raced"] = False
            return None
        return real_check(db_, name_norm)

    monkeypatch.setattr(catalog_router, "find_duplicate_producer", racing_check)
    response = signed_up_client.post(
        f"/producers/{old.id}/edit",
        data={"name": "Test Brewery", "kind": "brewery", "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "A producer with this name already exists." in response.text
    # The row kept its old name.
    db.expire_all()
    assert db.get(Producer, old.id).name == "Old Name"


def test_drink_create_race_lands_the_duplicate_prompt(
    signed_up_client, db, extract_csrf, create_producer, monkeypatch
):
    producer = create_producer()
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

    real_check = catalog_router.find_duplicate_drink
    state = {"raced": True}

    def racing_check(db_, producer_id, name_norm):
        if state["raced"]:
            state["raced"] = False
            return None
        return real_check(db_, producer_id, name_norm)

    monkeypatch.setattr(catalog_router, "find_duplicate_drink", racing_check)
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "use it instead?" in response.text
    assert db.scalar(select(func.count()).select_from(Drink)) == 1


def test_drink_rename_race_lands_the_collision(
    signed_up_client, db, extract_csrf, producer, monkeypatch
):
    for name in ("Old Beer", "Test Beer"):
        db.add(
            Drink(
                id=new_id(),
                name=name,
                name_norm=normalize_name(name),
                producer_id=producer.id,
                category="beer",
                created_by="seed",
                created_at=utcnow_iso(),
                updated_at=utcnow_iso(),
            )
        )
    db.commit()
    old = db.scalar(select(Drink).where(Drink.name == "Old Beer"))

    html = signed_up_client.get(f"/drinks/{old.id}/edit").text
    real_check = catalog_router.find_duplicate_drink
    state = {"raced": True}

    def racing_check(db_, producer_id, name_norm):
        if state["raced"]:
            state["raced"] = False
            return None
        return real_check(db_, producer_id, name_norm)

    monkeypatch.setattr(catalog_router, "find_duplicate_drink", racing_check)
    response = signed_up_client.post(
        f"/drinks/{old.id}/edit",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "A drink with this name already exists for this producer." in response.text
    # The row kept its old name.
    db.expire_all()
    assert db.get(Drink, old.id).name == "Old Beer"


def test_resolve_tags_retries_a_raced_tag_name(app, monkeypatch):
    """A tag name another create committed between our lookup and our flush:
    the flush fails, and one retry — its lookup now finding the winner —
    settles it (design.md §4)."""
    with app.state.session_factory() as raced:
        # The concurrent creator commits the tag name from a second session.
        with app.state.session_factory() as winner:
            winner_tag = Tag(
                id=new_id(),
                name="IPA",
                name_norm="ipa",
                created_by="other",
                created_at=utcnow_iso(),
            )
            winner.add(winner_tag)
            winner.commit()

        # Fake the lookup as having run before the winner committed: it
        # misses, the pending insert collides, and the retry finds the row.
        real_scalar = raced.scalar
        state = {"raced": True}

        def scalar_before_the_winner(*args, **kwargs):
            if state["raced"]:
                state["raced"] = False
                return None
            return real_scalar(*args, **kwargs)

        monkeypatch.setattr(raced, "scalar", scalar_before_the_winner)
        tags = resolve_tags(raced, ["IPA"], "tester")

        assert [tag.id for tag in tags] == [winner_tag.id]
    # Exactly one row carries the name.
    with app.state.session_factory() as db:
        assert db.scalar(select(func.count()).select_from(Tag)) == 1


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
    assert "Producer is required." in response.text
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
    assert "That producer doesn&#39;t exist." in response.text


def test_drink_create_by_name(signed_up_client, db, extract_csrf, create_producer):
    # The no-JS path: the form posts a typed producer name, and the server
    # resolves it — producer names are deduped, so at most one matches.
    producer = create_producer()
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_name": producer.name,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    drink = db.scalar(select(Drink))
    assert drink is not None
    assert drink.producer_id == producer.id


def test_drink_create_unmatched_name(signed_up_client, db, extract_csrf):
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_name": "No Such Brewery",
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "No producer matches that name." in response.text
    assert db.scalar(select(func.count()).select_from(Drink)) == 0


# --- tags ---------------------------------------------------------------------


def _create_drink_with_tags(client, extract_csrf, producer, tags):
    html = client.get("/drinks/new").text
    response = client.post(
        "/drinks/new",
        data={
            "name": "Test Beer",
            "producer_id": producer.id,
            "category": "beer",
            "tags": tags,
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    return response


def test_drink_create_with_tags(signed_up_client, db, extract_csrf, create_producer):
    # The tags field: comma-separated names; each becomes a tag on the drink.
    producer = create_producer()
    response = _create_drink_with_tags(
        signed_up_client, extract_csrf, producer, "Semisweet, hoppy"
    )
    assert response.status_code == 303
    db.expire_all()
    drink = db.scalar(select(Drink))
    assert drink is not None
    assert sorted(tag.name for tag in drink.tags) == ["Semisweet", "hoppy"]
    assert db.scalar(select(func.count()).select_from(Tag)) == 2


def test_drink_create_tags_deduped_within_and_across_drinks(
    signed_up_client, db, extract_csrf, create_producer
):
    # One tag per normalized name: a repeat within one submission and the
    # same name cased differently on another drink reuse the row.
    producer = create_producer()
    response = _create_drink_with_tags(
        signed_up_client, extract_csrf, producer, "Semisweet, semisweet"
    )
    assert response.status_code == 303
    html = signed_up_client.get("/drinks/new").text
    response = signed_up_client.post(
        "/drinks/new",
        data={
            "name": "Test Cider",
            "producer_id": producer.id,
            "category": "cider",
            "tags": "SEMISWEET",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Tag)) == 1
    assert db.scalar(select(func.count()).select_from(Drink)) == 2


def test_drink_create_without_tags(signed_up_client, db, extract_csrf, create_producer):
    # Tags are optional: no names, no tag rows.
    producer = create_producer()
    response = _create_drink_with_tags(signed_up_client, extract_csrf, producer, "")
    assert response.status_code == 303
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Tag)) == 0


def test_tags_pick(signed_up_client, db):
    db.add(
        Tag(
            id=new_id(),
            name="Semisweet",
            name_norm="semisweet",
            created_by="seed",
            created_at=utcnow_iso(),
        )
    )
    db.commit()
    response = signed_up_client.get("/tags/pick", params={"q": "semis"})
    assert response.status_code == 200
    tags = response.json()["tags"]
    assert len(tags) == 1
    assert tags[0]["name"] == "Semisweet"


def test_tags_pick_no_matches(signed_up_client):
    response = signed_up_client.get("/tags/pick", params={"q": "zzzz-nope"})
    assert response.status_code == 200
    assert response.json()["tags"] == []


def test_drink_detail_shows_tags(signed_up_client, db, extract_csrf, create_producer):
    producer = create_producer()
    response = _create_drink_with_tags(signed_up_client, extract_csrf, producer, "Semisweet")
    assert response.status_code == 303
    db.expire_all()
    drink = db.scalar(select(Drink))
    page = signed_up_client.get(f"/drinks/{drink.id}")
    assert "Semisweet" in page.text


def test_drink_detail_tags_link_to_filtered_catalog(
    signed_up_client, db, extract_csrf, create_producer
):
    # Each tag on the drink page links to the tag-filtered drinks index.
    producer = create_producer()
    response = _create_drink_with_tags(signed_up_client, extract_csrf, producer, "Semisweet")
    assert response.status_code == 303
    db.expire_all()
    drink = db.scalar(select(Drink))
    page = signed_up_client.get(f"/drinks/{drink.id}")
    assert 'href="/drinks?tag=Semisweet"' in page.text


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

    # The drink form comes back with the producer filled in:
    page = signed_up_client.get(response.headers["location"])
    assert f'value="{producer.name}"' in page.text
    assert f'value="{producer.id}"' in page.text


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


def test_drink_form_ignores_stale_producer_id(signed_up_client, db, create_producer):
    survivor = create_producer(name="Survivor Brewery")
    producer = create_producer()
    producer.merged_into = survivor.id  # simulate a merge (the merge tool is M4)
    db.commit()
    response = signed_up_client.get(f"/drinks/new?producer_id={producer.id}")
    assert response.status_code == 200
    assert f'value="{producer.id}"' not in response.text


def test_producers_pick(signed_up_client, create_producer):
    producer = create_producer(name="Pickme Brewery")
    response = signed_up_client.get("/producers/pick", params={"q": "pickme"})
    assert response.status_code == 200
    producers = response.json()["producers"]
    assert len(producers) == 1
    assert producers[0]["id"] == producer.id
    assert producers[0]["name"] == "Pickme Brewery"


def test_producers_pick_no_matches(signed_up_client):
    response = signed_up_client.get("/producers/pick", params={"q": "zzzz-nope"})
    assert response.status_code == 200
    assert response.json()["producers"] == []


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


def test_drink_detail_stats_and_list(signed_up_client, db, drink, seed_checkin):
    user = db.scalar(select(User))
    seed_checkin(drink, user_id=user.id, rating=7, note="Tasty.", venue="Home")
    seed_checkin(drink, user_id=user.id)
    response = signed_up_client.get(f"/drinks/{drink.id}")
    assert response.status_code == 200
    assert "2 check-ins" in response.text
    assert "3.5 average" in response.text
    assert "Tasty." in response.text
    assert "/u/tester" in response.text
    # The entries omit the drink link on the drink's own page.
    assert "/drinks/test-beer" not in response.text


def test_drink_detail_logged_out_sees_stats_and_login_note(client, drink, seed_checkin):
    # flows.md: logged-out visitors see header + stats and a "log in to
    # see check-ins" note (the privacy matrix gates the list). The check-in
    # needs no account row: user_id dangles by design (design.md §4).
    seed_checkin(drink, rating=7)
    response = client.get(f"/drinks/{drink.id}")
    assert response.status_code == 200
    assert "1 check-in" in response.text
    assert "3.5 average" in response.text
    assert 'href="/login?next=/drinks/test-beer"' in response.text
    assert "to see check-ins" in response.text
    assert "/u/" not in response.text  # no entries


def test_drink_detail_average_ignores_unrated_and_deleted(
    signed_up_client, db, drink, seed_checkin
):
    user = db.scalar(select(User))
    seed_checkin(drink, user_id=user.id, rating=9)  # 4.5
    seed_checkin(drink, user_id=user.id, rating=7)  # 3.5
    seed_checkin(drink, user_id=user.id)  # counted, not averaged
    seed_checkin(drink, user_id=user.id, rating=5, deleted=1)  # nowhere
    response = signed_up_client.get(f"/drinks/{drink.id}")
    assert "3 check-ins" in response.text
    assert "4 average" in response.text  # (4.5 + 3.5) / 2


def test_drink_detail_no_checkins_empty_state(signed_up_client, drink):
    response = signed_up_client.get(f"/drinks/{drink.id}")
    assert response.status_code == 200
    assert "No check-ins yet." in response.text
    assert "0 check-ins" not in response.text  # no stats line


def test_drink_detail_load_more(signed_up_client, db, drink, seed_checkin):
    user = db.scalar(select(User))
    for index in range(25):
        seed_checkin(
            drink,
            user_id=user.id,
            created_at=f"2026-12-{index + 1:02d}T10:00:00.000000+00:00",
            note=f"note {index:02d}",
        )
    response = signed_up_client.get(f"/drinks/{drink.id}")
    assert "note 24" in response.text
    assert "note 04" not in response.text
    assert "?page=2" in response.text

    response = signed_up_client.get(f"/drinks/{drink.id}", params={"page": "2"})
    assert "note 04" in response.text
    assert "?page=3" not in response.text


# --- slug URLs -------------------------------------------------------------------------


def _seed_producer_and_drink(db, producer_name: str, drink_name: str):
    """A producer + drink row straight through the ORM (the create forms do
    the same; the slug tests only need the rows)."""
    producer = Producer(
        id=new_id(),
        name=producer_name,
        name_norm=normalize_name(producer_name),
        kind="brewery",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(producer)
    db.commit()
    drink = Drink(
        id=new_id(),
        name=drink_name,
        name_norm=normalize_name(drink_name),
        producer_id=producer.id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(drink)
    db.commit()
    return producer, drink


def test_drink_detail_by_slug(signed_up_client, drink):
    response = signed_up_client.get("/drinks/test-beer")
    assert response.status_code == 200
    assert "Test Beer" in response.text


def test_drink_detail_by_slug_is_case_insensitive(signed_up_client, drink):
    response = signed_up_client.get("/drinks/Test-Beer")
    assert response.status_code == 200


def test_drink_detail_by_slug_normalizes_punctuation(signed_up_client, db):
    # Punctuation is stripped without leaving a word behind: "Test Beer!"
    # normalizes to "test beer", so its slug is "test-beer".
    _seed_producer_and_drink(db, "Cascade Brewing Co.", "Test Beer!")
    response = signed_up_client.get("/drinks/test-beer")
    assert response.status_code == 200
    assert "Test Beer!" in response.text


def test_drink_detail_unknown_slug_404(signed_up_client):
    assert signed_up_client.get("/drinks/no-such-beer").status_code == 404


def test_drink_detail_ambiguous_slug_redirects_to_search(signed_up_client, db):
    # Two producers, one drink name: the slug can't pick a page, and the
    # search surface is where the user resolves it.
    _seed_producer_and_drink(db, "Miller Brewing", "Miller High Life")
    _seed_producer_and_drink(db, "Other Brewing", "Miller High Life")
    response = signed_up_client.get("/drinks/miller-high-life", follow_redirects=False)
    assert response.status_code == 302
    # The slug goes back to search apart: hyphens were the name's spaces.
    assert response.headers["location"] == "/search?q=miller%20high%20life"
    page = signed_up_client.get(response.headers["location"])
    assert "Miller High Life" in page.text


def test_producer_detail_by_slug(signed_up_client, producer):
    response = signed_up_client.get("/producers/test-brewery")
    assert response.status_code == 200
    assert "Test Brewery" in response.text


def test_producer_detail_unknown_slug_404(signed_up_client):
    assert signed_up_client.get("/producers/no-such-brewery").status_code == 404


def test_nested_producer_drink_page(signed_up_client, db):
    _seed_producer_and_drink(db, "Miller Brewing", "Miller High Life")
    response = signed_up_client.get("/producers/miller-brewing/miller-high-life")
    assert response.status_code == 200
    assert "Miller High Life" in response.text


def test_nested_producer_drink_wrong_producer_404(signed_up_client, db):
    _seed_producer_and_drink(db, "Miller Brewing", "Miller High Life")
    _seed_producer_and_drink(db, "Other Brewing", "Test Beer")
    response = signed_up_client.get("/producers/other-brewing/miller-high-life")
    assert response.status_code == 404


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
    assert "/producers/test-brewery" in response.text  # the producer link, by slug


def test_drinks_index_empty(client):
    response = client.get("/drinks")
    assert response.status_code == 200
    assert "No drinks yet." in response.text
    assert '<a href="/drinks/new">Add a drink</a>' in response.text


def test_drinks_index_offers_creation_when_not_empty(client, db):
    # The creation affordance is always present, not just in the empty state.
    producer = _make_producer(db)
    _make_drink(db, producer, "Test Beer")
    response = client.get("/drinks")
    assert response.status_code == 200
    assert "Test Beer" in response.text  # the list rendered
    assert '<a href="/drinks/new">Add a drink</a>' in response.text


def test_drinks_index_filters_by_tag(client, db):
    producer = _make_producer(db)
    tagged = _make_drink(db, producer, "Hoppy Beer")
    _make_drink(db, producer, "Plain Beer")
    tag = Tag(
        id=new_id(), name="Hoppy", name_norm="hoppy", created_by="seed", created_at=utcnow_iso()
    )
    db.add(tag)
    db.commit()
    tagged.tags = [tag]
    db.commit()

    response = client.get("/drinks", params={"tag": "Hoppy"})
    assert response.status_code == 200
    assert "Hoppy Beer" in response.text
    assert "Plain Beer" not in response.text
    # The page names the active tag and offers the way out.
    assert "Tag: Hoppy" in response.text
    assert '<a href="/drinks">Clear</a>' in response.text


def test_drinks_index_tag_filter_unknown_name(client, db):
    producer = _make_producer(db)
    _make_drink(db, producer)
    # The filter is honest: a name that matches no tag shows the empty list,
    # not the full one.
    response = client.get("/drinks", params={"tag": "zzznope"})
    assert response.status_code == 200
    assert "No drinks tagged zzznope." in response.text
    assert "Test Beer" not in response.text


def test_tags_page_lists_tags_with_usage_counts(client, db):
    # The page: every tag with its count of live drinks, most-used first.
    producer = _make_producer(db)
    first = _make_drink(db, producer, "Hoppy Beer")
    second = _make_drink(db, producer, "Second Beer")
    hoppy = Tag(
        id=new_id(), name="Hoppy", name_norm="hoppy", created_by="seed", created_at=utcnow_iso()
    )
    dry = Tag(id=new_id(), name="Dry", name_norm="dry", created_by="seed", created_at=utcnow_iso())
    db.add_all([hoppy, dry])
    db.commit()
    first.tags = [hoppy, dry]
    second.tags = [hoppy]
    db.commit()

    response = client.get("/tags")  # the page is public
    assert response.status_code == 200
    assert "2 drinks" in response.text  # Hoppy: two live drinks
    assert "1 drink" in response.text  # Dry: one
    assert response.text.index("Hoppy") < response.text.index("Dry")  # most-used first
    # Each tag links to the tag-filtered drinks index.
    assert 'href="/drinks?tag=Hoppy"' in response.text


def test_tags_page_excludes_merged_drinks_from_counts(client, db):
    producer = _make_producer(db)
    live = _make_drink(db, producer, "Live Beer")
    merged = _make_drink(db, producer, "Merged Beer")
    merged.active = 0  # simulate a merge (the merge tool is M4)
    db.commit()
    tag = Tag(
        id=new_id(), name="Hoppy", name_norm="hoppy", created_by="seed", created_at=utcnow_iso()
    )
    db.add(tag)
    db.commit()
    live.tags = [tag]
    merged.tags = [tag]
    db.commit()
    response = client.get("/tags")
    assert "1 drink" in response.text  # the merged drink counts nowhere


def test_tags_page_empty(client):
    response = client.get("/tags")
    assert response.status_code == 200
    assert "No tags yet." in response.text
    # The nav carries the page (flows.md: tags page).
    assert '<a href="/tags">Tags</a>' in response.text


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
    assert '<a href="/producers/new">Add a producer</a>' in response.text


def test_producers_index_offers_creation_when_not_empty(client, db):
    # The creation affordance is always present, not just in the empty state.
    _make_producer(db, "Test Brewery")
    response = client.get("/producers")
    assert response.status_code == 200
    assert "Test Brewery" in response.text  # the list rendered
    assert '<a href="/producers/new">Add a producer</a>' in response.text


def test_producer_detail_lists_drinks(signed_up_client, db, create_producer):
    producer = create_producer()
    _make_drink(db, producer, "Test Beer", style="Pale Ale")
    page = signed_up_client.get(f"/producers/{producer.id}")
    assert page.status_code == 200
    assert "/drinks/test-beer" in page.text  # the drink link, by slug
    assert "Test Beer" in page.text
    assert "beer" in page.text
    assert "Pale Ale" in page.text


# --- editing ----------------------------------------------------------------------


def test_producer_edit_form_requires_login(client, producer):
    response = client.get(f"/producers/{producer.id}/edit", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/login?next=/producers/{producer.id}/edit"


def test_producer_edit_form_malformed_id_is_404(client):
    # A malformed id is rejected with a 404 rather than bounced to login: an
    # id carrying a `#` or `&` would corrupt the post-login redirect target.
    response = client.get("/producers/abc%23def/edit", follow_redirects=False)
    assert response.status_code == 404


def test_producer_edit_form_renders_prefilled(signed_up_client, producer):
    response = signed_up_client.get(f"/producers/{producer.id}/edit")
    assert response.status_code == 200
    assert f'value="{producer.name}"' in response.text
    assert f'action="/producers/{producer.id}/edit"' in response.text
    assert "Save changes" in response.text
    assert 'value="brewery" selected' in response.text  # the kind pre-picked


def test_producer_edit_happy(signed_up_client, db, producer, extract_csrf):
    html = signed_up_client.get(f"/producers/{producer.id}/edit").text
    response = signed_up_client.post(
        f"/producers/{producer.id}/edit",
        data={
            "name": "  Renamed Brewery!  ",
            "kind": "winery",
            "location": "  Portland, OR  ",
            "notes": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/producers/{producer.id}"
    db.expire_all()
    row = db.get(Producer, producer.id)
    assert row.name == "Renamed Brewery!"
    assert row.name_norm == "renamed brewery"
    assert row.kind == "winery"
    assert row.location == "Portland, OR"
    assert row.updated_at is not None  # the edit is stamped


def test_producer_edit_rename_to_own_name_is_not_a_collision(
    signed_up_client, db, producer, extract_csrf
):
    # A rename to a different case/punctuation of its OWN name is not a
    # collision with itself: the dedupe re-check excludes the row being edited.
    html = signed_up_client.get(f"/producers/{producer.id}/edit").text
    response = signed_up_client.post(
        f"/producers/{producer.id}/edit",
        data={"name": "test BREWERY!", "kind": "brewery", "csrf_token": extract_csrf(html)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.expire_all()
    row = db.get(Producer, producer.id)
    assert row.name == "test BREWERY!"
    assert row.name_norm == "test brewery"


def test_producer_edit_rename_collision(
    signed_up_client, db, producer, create_producer, extract_csrf
):
    create_producer(name="Other Brewery")
    html = signed_up_client.get(f"/producers/{producer.id}/edit").text
    response = signed_up_client.post(
        f"/producers/{producer.id}/edit",
        data={"name": "Other Brewery", "kind": "brewery", "csrf_token": extract_csrf(html)},
    )
    assert response.status_code == 200
    assert "A producer with this name already exists." in response.text
    db.expire_all()
    assert db.get(Producer, producer.id).name == "Test Brewery"  # unchanged


def test_producer_edit_refuses_merged(
    signed_up_client, db, producer, create_producer, extract_csrf
):
    survivor = create_producer(name="Survivor Brewery")
    producer.merged_into = survivor.id
    db.commit()
    assert signed_up_client.get(f"/producers/{producer.id}/edit").status_code == 409
    token = extract_csrf(signed_up_client.get("/producers/new").text)
    response = signed_up_client.post(
        f"/producers/{producer.id}/edit",
        data={"name": "X", "kind": "brewery", "csrf_token": token},
    )
    assert response.status_code == 409


def test_producer_edit_csrf_failure(signed_up_client, producer):
    response = signed_up_client.post(
        f"/producers/{producer.id}/edit", data={"name": "X", "kind": "brewery"}
    )
    assert response.status_code == 400


def test_producer_edit_404(signed_up_client):
    assert signed_up_client.get("/producers/no-such-id/edit").status_code == 404


def test_producer_detail_offers_edit_when_logged_in(signed_up_client, producer):
    page = signed_up_client.get(f"/producers/{producer.id}")
    assert f"/producers/{producer.id}/edit" in page.text


def test_drink_edit_form_requires_login(client, drink):
    response = client.get(f"/drinks/{drink.id}/edit", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/login?next=/drinks/{drink.id}/edit"


def test_drink_edit_form_malformed_id_is_404(client):
    # A malformed id is rejected with a 404 rather than bounced to login: an
    # id carrying a `#` or `&` would corrupt the post-login redirect target.
    response = client.get("/drinks/abc%23def/edit", follow_redirects=False)
    assert response.status_code == 404


def test_drink_edit_form_renders_prefilled(signed_up_client, drink):
    response = signed_up_client.get(f"/drinks/{drink.id}/edit")
    assert response.status_code == 200
    assert f'value="{drink.name}"' in response.text
    assert f'action="/drinks/{drink.id}/edit"' in response.text
    assert "Save changes" in response.text
    # The producer is editable: the same picker the creation form runs,
    # pre-filled with the row's producer.
    assert f'name="producer_id" id="producer-id" value="{drink.producer_id}"' in response.text
    assert 'id="producer-search"' in response.text
    assert 'value="Test Brewery"' in response.text
    # The "create a new producer" hand-off is a creation-form convenience;
    # the edit form does not offer it.
    assert "/producers/new?return_to=" not in response.text
    assert drink.name in response.text and "Test Brewery" in response.text


def test_drink_edit_happy(signed_up_client, db, drink, extract_csrf):
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "  Renamed Beer!  ",
            "producer_id": drink.producer_id,
            "producer_name": "Test Brewery",
            "category": "cider",
            "style": "  Dry  ",
            "abv": "4.5",
            "vintage": "",
            "notes": "",
            "tags": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/drinks/{drink.id}"
    db.expire_all()
    row = db.get(Drink, drink.id)
    assert row.name == "Renamed Beer!"
    assert row.name_norm == "renamed beer"
    assert row.category == "cider"
    assert row.style == "Dry"
    assert row.abv == 4.5
    assert row.producer_id == drink.producer_id  # untouched: no move
    assert row.updated_at is not None  # the edit is stamped


def test_drink_edit_rename_to_own_name_is_not_a_collision(
    signed_up_client, db, drink, extract_csrf
):
    # A rename to a different case/punctuation of its OWN name is not a
    # collision with itself: the dedupe re-check excludes the row being edited.
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "test BEER!",
            "producer_id": drink.producer_id,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.expire_all()
    row = db.get(Drink, drink.id)
    assert row.name == "test BEER!"
    assert row.name_norm == "test beer"


def test_drink_edit_rename_collision(signed_up_client, db, drink, extract_csrf):
    # A second drink under the same producer is the collision target.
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
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "Test Lager",
            "producer_id": drink.producer_id,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "A drink with this name already exists for this producer." in response.text
    db.expire_all()
    assert db.get(Drink, drink.id).name == "Test Beer"  # unchanged


def test_drink_edit_refuses_merged(signed_up_client, db, drink, extract_csrf):
    survivor = Drink(
        id=new_id(),
        name="Survivor Beer",
        name_norm="survivor beer",
        producer_id=drink.producer_id,
        category="beer",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(survivor)
    db.commit()
    drink.merged_into = survivor.id
    db.commit()
    assert signed_up_client.get(f"/drinks/{drink.id}/edit").status_code == 409
    token = extract_csrf(signed_up_client.get("/drinks/new").text)
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={"name": "X", "category": "beer", "csrf_token": token},
    )
    assert response.status_code == 409


def test_drink_edit_updates_tags(signed_up_client, db, drink, extract_csrf):
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "Test Beer",
            "producer_id": drink.producer_id,
            "category": "beer",
            "tags": "Semisweet, hoppy",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.expire_all()
    row = db.get(Drink, drink.id)
    assert sorted(tag.name for tag in row.tags) == ["Semisweet", "hoppy"]


def test_drink_edit_csrf_failure(signed_up_client, drink):
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit", data={"name": "X", "category": "beer"}
    )
    assert response.status_code == 400


def test_drink_edit_404(signed_up_client):
    assert signed_up_client.get("/drinks/no-such-id/edit").status_code == 404


# --- changing a drink's producer ---------------------------------------------------


def test_drink_edit_moves_to_another_producer(
    signed_up_client, db, drink, extract_csrf, create_producer
):
    # The producer is editable: the move lands, and the dedupe check runs
    # against the target producer (one active drink per producer + name).
    second = create_producer(name="Second Brewery")
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "Test Beer",
            "producer_id": second.id,
            "producer_name": "Second Brewery",
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.expire_all()
    assert db.get(Drink, drink.id).producer_id == second.id


def test_drink_edit_move_collision(
    signed_up_client, db, drink, extract_csrf, create_producer
):
    # Moving onto a producer that already has a drink with this name is a
    # collision: the dedupe check runs against the target producer.
    second = create_producer(name="Second Brewery")
    db.add(
        Drink(
            id=new_id(),
            name="Test Beer",
            name_norm="test beer",
            producer_id=second.id,
            category="beer",
            created_by="seed",
            created_at=utcnow_iso(),
        )
    )
    db.commit()
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "Test Beer",
            "producer_id": second.id,
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "A drink with this name already exists for this producer." in response.text
    db.expire_all()
    assert db.get(Drink, drink.id).producer_id == drink.producer_id  # unchanged


def test_drink_edit_move_resolves_a_typed_name(
    signed_up_client, db, drink, extract_csrf, create_producer
):
    # The no-JS path: the typed producer name resolves (producer names are
    # deduped, so it matches at most one producer).
    second = create_producer(name="Second Brewery")
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "Test Beer",
            "producer_name": "Second Brewery",
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    db.expire_all()
    assert db.get(Drink, drink.id).producer_id == second.id


def test_drink_edit_move_unknown_producer_name(signed_up_client, db, drink, extract_csrf):
    # A typed producer name that matches nothing is an error, not a silent
    # fallback to the row's current producer.
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "Test Beer",
            "producer_name": "No Such Brewery",
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "No producer matches that name." in response.text
    db.expire_all()
    assert db.get(Drink, drink.id).producer_id == drink.producer_id  # unchanged


def test_drink_edit_move_missing_producer_id(signed_up_client, db, drink, extract_csrf):
    # A producer id that does not resolve is an error, not a silent fallback.
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "Test Beer",
            "producer_id": new_id(),
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "That producer doesn&#39;t exist." in response.text
    db.expire_all()
    assert db.get(Drink, drink.id).producer_id == drink.producer_id  # unchanged


def test_drink_edit_move_requires_a_producer(signed_up_client, db, drink, extract_csrf):
    # An empty producer field is an error, the same the creation form answers.
    html = signed_up_client.get(f"/drinks/{drink.id}/edit").text
    response = signed_up_client.post(
        f"/drinks/{drink.id}/edit",
        data={
            "name": "Test Beer",
            "producer_id": "",
            "producer_name": "",
            "category": "beer",
            "csrf_token": extract_csrf(html),
        },
    )
    assert response.status_code == 200
    assert "Producer is required." in response.text
    db.expire_all()
    assert db.get(Drink, drink.id).producer_id == drink.producer_id  # unchanged


def test_drink_detail_offers_edit_when_logged_in(signed_up_client, drink):
    page = signed_up_client.get(f"/drinks/{drink.id}")
    assert f"/drinks/{drink.id}/edit" in page.text


def test_drink_detail_hides_edit_when_logged_out(client, drink):
    page = client.get(f"/drinks/{drink.id}")
    assert "/edit" not in page.text
