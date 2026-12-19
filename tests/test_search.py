"""Search (design.md §5): the page, the FTS5 engine, and the LIKE fallback.

The standard app fixture builds the schema with create_all, which has no FTS
objects — those tests exercise the LIKE fallback. The migrated-app fixture
runs the migrations, so its tests exercise the FTS5 engine.
"""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app.catalog import normalize_name
from app.config import get_settings
from app.main import create_app
from app.models import Drink, Producer, Tag
from app.search import RESULT_LIMIT
from app.util import new_id, utcnow_iso

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_SECRET = "test-secret-key-0123456789abcdef"


@pytest.fixture
def migrated_app(tmp_path, monkeypatch):
    """An app whose database has been migrated — the FTS5 indexes exist."""
    monkeypatch.setenv("THREEBEERS_SECRET_KEY", TEST_SECRET)
    monkeypatch.setenv("THREEBEERS_DB_PATH", str(tmp_path / "search.db"))
    get_settings.cache_clear()
    monkeypatch.chdir(REPO_ROOT)
    command.upgrade(Config("alembic.ini"), "head")
    application = create_app()
    yield application
    get_settings.cache_clear()


@pytest.fixture
def migrated_client(migrated_app):
    with TestClient(migrated_app) as client:
        yield client


def _seed_catalog(
    db,
    *,
    producer_name="Cascade Brewing",
    drink_name="Test Pale Ale",
    style=None,
    category="beer",
):
    """Insert a producer + drink straight through the ORM. The FTS triggers
    fire at the database level, so this feeds either search engine."""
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
        category=category,
        style=style,
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(drink)
    db.commit()
    return producer, drink


# --- the search page ------------------------------------------------------------


def test_search_page_renders(client):
    response = client.get("/search")
    assert response.status_code == 200
    assert '<form class="stack" method="get" action="/search">' in response.text
    assert 'name="q"' in response.text
    assert 'name="category"' in response.text
    # The plain form is the baseline; htmx layers partial updates on top.
    assert 'hx-get="/search"' in response.text


def test_search_empty_query_shows_prompt(client):
    response = client.get("/search")
    assert "Type a drink or producer name to search." in response.text
    # A punctuation-only query has nothing searchable either.
    response = client.get("/search", params={"q": "!!!"})
    assert "Type a drink or producer name to search." in response.text


def test_search_preserves_category_selection(client):
    response = client.get("/search", params={"category": "beer"})
    assert '<option value="beer" selected>' in response.text


def test_search_htmx_request_gets_the_partial(client):
    response = client.get("/search", params={"q": "x"}, headers={"HX-Request": "true"})
    assert response.status_code == 200
    assert "<!doctype" not in response.text
    assert "<html" not in response.text


def test_header_has_search_form(client):
    # flows.md: the search bar lives in the header on every page.
    response = client.get("/login")
    assert 'action="/search"' in response.text


# --- the LIKE fallback (create_all schema has no FTS objects) --------------------


def test_search_finds_drink_and_producer(signed_up_client, db):
    _seed_catalog(db)
    response = signed_up_client.get("/search", params={"q": "pale"})
    assert response.status_code == 200
    assert "Test Pale Ale" in response.text
    assert "<h2>Drinks</h2>" in response.text
    # The producer name is part of the drink match; the producer itself is
    # found by its own name.
    response = signed_up_client.get("/search", params={"q": "cascade"})
    assert "Cascade Brewing" in response.text
    assert "<h2>Producers</h2>" in response.text


def test_search_is_case_and_punctuation_insensitive(signed_up_client, db):
    _seed_catalog(db, producer_name="O'Brew!", drink_name="test BEER!")
    response = signed_up_client.get("/search", params={"q": "TEST"})
    assert "test BEER!" in response.text


def test_search_category_filter_applies_to_drinks_only(signed_up_client, db):
    _seed_catalog(db, drink_name="Test Beer", category="beer")
    _seed_catalog(db, producer_name="Cider Works", drink_name="Test Cider", category="cider")
    response = signed_up_client.get("/search", params={"q": "test", "category": "beer"})
    assert "Test Beer" in response.text
    assert "Test Cider" not in response.text
    # Producers have no category: the filter must not hide them.
    response = signed_up_client.get("/search", params={"q": "cascade", "category": "cider"})
    assert "<h2>Producers</h2>" in response.text
    assert "Cascade Brewing" in response.text


def test_search_tag_filter_applies_to_drinks_only(signed_up_client, db):
    # Mirrors the category filter's contract, for tags: drinks narrow,
    # producers do not.
    _, tagged = _seed_catalog(db, drink_name="Test Beer")
    _seed_catalog(db, producer_name="Cider Works", drink_name="Test Cider")
    tag = Tag(
        id=new_id(), name="Hoppy", name_norm="hoppy", created_by="seed", created_at=utcnow_iso()
    )
    db.add(tag)
    db.commit()
    tagged.tags = [tag]
    db.commit()
    response = signed_up_client.get("/search", params={"q": "test", "tag": "hoppy"})
    assert "Test Beer" in response.text
    assert "Test Cider" not in response.text
    # Producers have no tags: the filter must not hide them.
    response = signed_up_client.get("/search", params={"q": "cascade", "tag": "hoppy"})
    assert "<h2>Producers</h2>" in response.text
    assert "Cascade Brewing" in response.text


def test_search_tag_filter_unknown_name_narrows_to_nothing(signed_up_client, db):
    # An unknown category is ignored (an enum); a tag is typed text, and a
    # name that matches nothing narrows the drink results to nothing.
    _seed_catalog(db)
    response = signed_up_client.get("/search", params={"q": "pale", "tag": "zzznope"})
    assert "No results." in response.text
    # Producers still show: the filter applies to drinks only.
    response = signed_up_client.get("/search", params={"q": "cascade", "tag": "zzznope"})
    assert "Cascade Brewing" in response.text


def test_search_page_offers_a_tag_select(client, db):
    db.add(
        Tag(
            id=new_id(),
            name="Hoppy",
            name_norm="hoppy",
            created_by="seed",
            created_at=utcnow_iso(),
        )
    )
    db.commit()
    response = client.get("/search")
    assert 'name="tag"' in response.text
    assert '<option value="Hoppy">' in response.text
    # The selection survives the round trip through the normalized name.
    response = client.get("/search", params={"tag": "hoppy"})
    assert '<option value="Hoppy" selected>' in response.text


def test_search_no_results_shows_empty_state(signed_up_client, db):
    _seed_catalog(db)
    response = signed_up_client.get("/search", params={"q": "zzznope"})
    assert "No results." in response.text
    assert 'href="/drinks/new"' in response.text  # the "add a drink" CTA


def test_search_is_public(client, db):
    # The catalog is public (flows.md: privacy model); search needs no login.
    _seed_catalog(db)
    response = client.get("/search", params={"q": "pale"})
    assert response.status_code == 200
    assert "Test Pale Ale" in response.text


def test_search_excludes_merged_rows(signed_up_client, db):
    _, drink = _seed_catalog(db)
    drink.active = 0  # simulate a merge (the merge tool is M4)
    db.commit()
    db.expire_all()
    response = signed_up_client.get("/search", params={"q": "pale"})
    assert "No results." in response.text


def test_search_result_limit(signed_up_client, db):
    producer, _ = _seed_catalog(db)
    for index in range(RESULT_LIMIT + 5):
        db.add(
            Drink(
                id=new_id(),
                name=f"Bulk Beer {index:03d}",
                name_norm=f"bulk beer {index:03d}",
                producer_id=producer.id,
                category="beer",
                created_by="seed",
                created_at=utcnow_iso(),
            )
        )
    db.commit()
    response = signed_up_client.get("/search", params={"q": "bulk"})
    assert response.text.count("/drinks/") == RESULT_LIMIT
    assert f"Bulk Beer {RESULT_LIMIT + 4:03d}" not in response.text


# --- the FTS5 engine (migrated schema) -------------------------------------------


def test_fts_search_finds_drink_by_name_and_producer(migrated_app, migrated_client):
    with migrated_app.state.session_factory() as db:
        producer, drink = _seed_catalog(db)
    response = migrated_client.get("/search", params={"q": "pale"})
    assert "/drinks/test-pale-ale" in response.text
    assert "Test Pale Ale" in response.text
    # The drink matches through its producer's name too...
    response = migrated_client.get("/search", params={"q": "cascade"})
    assert "/drinks/test-pale-ale" in response.text
    # ...and the producer is found by its own name.
    assert "/producers/cascade-brewing" in response.text


def test_fts_search_matches_style(migrated_app, migrated_client):
    # A style-only match is the discriminator: the LIKE fallback matches
    # name_norm only, so this drink is unreachable without FTS.
    with migrated_app.state.session_factory() as db:
        _, drink = _seed_catalog(db, drink_name="Test Beer", style="Hazy IPA")
    response = migrated_client.get("/search", params={"q": "hazy"})
    assert "/drinks/test-beer" in response.text


def test_fts_search_tag_filter(migrated_app, migrated_client):
    with migrated_app.state.session_factory() as db:
        _, drink = _seed_catalog(db)
        tag = Tag(
            id=new_id(),
            name="Hoppy",
            name_norm="hoppy",
            created_by="seed",
            created_at=utcnow_iso(),
        )
        db.add(tag)
        db.commit()
        drink.tags = [tag]
        db.commit()
    response = migrated_client.get("/search", params={"q": "pale", "tag": "hoppy"})
    assert "/drinks/test-pale-ale" in response.text
    # A name that matches no tag narrows the drink results to nothing.
    response = migrated_client.get("/search", params={"q": "pale", "tag": "zzznope"})
    assert "No results." in response.text


def test_fts_search_excludes_merged_drink(migrated_app, migrated_client):
    with migrated_app.state.session_factory() as db:
        _, drink = _seed_catalog(db)
        drink.active = 0  # simulate a merge (the merge tool is M4)
        db.commit()
    response = migrated_client.get("/search", params={"q": "pale"})
    assert "No results." in response.text


def test_fts_search_follows_producer_rename(migrated_app, migrated_client):
    with migrated_app.state.session_factory() as db:
        producer, drink = _seed_catalog(db)
        producer.name = "Renamed Brewing"
        db.commit()
    response = migrated_client.get("/search", params={"q": "renamed"})
    assert "/drinks/test-pale-ale" in response.text
    assert "Renamed Brewing" in response.text


def test_fts_search_excludes_merged_producer(migrated_app, migrated_client):
    # Merging a producer hides it from producer search, but its drinks stay
    # searchable (the drink is still live; M4 resolves producer references).
    with migrated_app.state.session_factory() as db:
        merged, _ = _seed_catalog(db, producer_name="Merged Brewery", drink_name="Test Beer")
        survivor = Producer(
            id=new_id(),
            name="Survivor Brewery",
            name_norm="survivor brewery",
            kind="brewery",
            created_by="seed",
            created_at=utcnow_iso(),
        )
        db.add(survivor)
        db.commit()
        merged.merged_into = survivor.id
        db.commit()
    response = migrated_client.get("/search", params={"q": "merged"})
    assert "<h2>Producers</h2>" not in response.text
    response = migrated_client.get("/search", params={"q": "test"})
    assert "Test Beer" in response.text


def test_fts_search_is_public(migrated_client):
    response = migrated_client.get("/search", params={"q": "pale"})
    assert response.status_code == 200


def test_fts_search_matches_partial_tokens(migrated_app, migrated_client):
    # Each typed token is a prefix query: "mill" finds "Miller Lite". The
    # check-in picker leans on this so a partial name never sends the user
    # to create a drink that already exists.
    with migrated_app.state.session_factory() as db:
        _, drink = _seed_catalog(db, producer_name="Miller Brewing", drink_name="Miller Lite")
    response = migrated_client.get("/search", params={"q": "mill"})
    assert "/drinks/miller-lite" in response.text
    # Multiple tokens AND together, each as a prefix.
    response = migrated_client.get("/search", params={"q": "mill lit"})
    assert "/drinks/miller-lite" in response.text


def test_fts_search_prefix_keeps_punctuation_safe(migrated_app, migrated_client):
    # The apostrophe stays inside the quoted phrase; the star sits outside
    # it. (Punctuation-only queries never reach the engine: normalize_name
    # empties them first, and the search page prompts instead of searching.)
    with migrated_app.state.session_factory() as db:
        _, drink = _seed_catalog(db, producer_name="O'Brew!", drink_name="O'Brut")
    response = migrated_client.get("/search", params={"q": "o'b"})
    assert "/drinks/obrut" in response.text


def test_checkin_pick_finds_partial_name(migrated_app, migrated_client):
    # The user-facing shape of the fix: a partial name in the picker finds
    # the drink instead of offering to create a duplicate.
    with migrated_app.state.session_factory() as db:
        _seed_catalog(db, producer_name="Miller Brewing", drink_name="Miller Lite")
    response = migrated_client.get("/checkins/pick", params={"q": "mill"})
    body = response.json()
    names = [drink["name"] for drink in body["drinks"]]
    assert "Miller Lite" in names
    assert body["create_url"] is None
