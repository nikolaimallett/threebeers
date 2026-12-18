"""Timeline (flows.md: timeline): the M1 self-only feed."""

from sqlalchemy import select

from app.checkins import PAGE_SIZE
from app.models import Drink, Tag, User
from app.util import new_id, utcnow_iso


def test_timeline_requires_login(client):
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login?next=/"


def test_timeline_empty_state(signed_up_client):
    response = signed_up_client.get("/")
    assert response.status_code == 200
    assert "Welcome," in response.text
    # flows.md first-run: welcome + the primary CTA.
    assert "Log your first drink." in response.text
    assert 'href="/checkins/new"' in response.text


def test_timeline_shows_entries(signed_up_client, db, drink, seed_checkin):
    user = db.scalar(select(User))
    seed_checkin(
        drink,
        user_id=user.id,
        rating=7,
        note="Tasty.",
        venue="Home",
        created_at="2026-12-10T10:00:00.000000+00:00",
    )
    seed_checkin(
        drink,
        user_id=user.id,
        created_at="2026-12-01T10:00:00.000000+00:00",
        note="older-note",
    )
    response = signed_up_client.get("/")
    assert "/drinks/test-beer" in response.text  # the drink link, by slug
    assert "/u/tester" in response.text  # the user link
    assert "3.5" in response.text  # the rating, number-only
    assert "Tasty." in response.text
    assert "Home" in response.text
    # Newest first.
    assert response.text.index("Tasty.") < response.text.index("older-note")


def test_timeline_entry_links_checkin_detail(signed_up_client, db, drink, seed_checkin):
    # flows.md: tap an entry -> check-in detail; the timestamp is the link.
    user = db.scalar(select(User))
    checkin = seed_checkin(drink, user_id=user.id)
    response = signed_up_client.get("/")
    assert f'href="/checkins/{checkin.id}"' in response.text


def test_timeline_hides_deleted(signed_up_client, db, drink, seed_checkin):
    user = db.scalar(select(User))
    seed_checkin(drink, user_id=user.id, note="live")
    seed_checkin(drink, user_id=user.id, note="gone", deleted=1)
    response = signed_up_client.get("/")
    assert "live" in response.text
    assert "gone" not in response.text


def test_timeline_load_more(signed_up_client, db, drink, seed_checkin):
    user = db.scalar(select(User))
    for index in range(PAGE_SIZE + 5):
        seed_checkin(
            drink,
            user_id=user.id,
            created_at=f"2026-12-{index + 1:02d}T10:00:00.000000+00:00",
            note=f"note {index:02d}",
        )
    response = signed_up_client.get("/")
    assert f"note {PAGE_SIZE + 4:02d}" in response.text  # newest
    assert "note 04" not in response.text
    assert "?page=2" in response.text

    response = signed_up_client.get("/", params={"page": "2"})
    assert "note 04" in response.text
    assert "?page=3" not in response.text  # no further pages


def test_timeline_page_garbage_falls_back_to_first(signed_up_client, db, drink, seed_checkin):
    user = db.scalar(select(User))
    seed_checkin(drink, user_id=user.id, note="the one")
    for page in ("abc", "0", "-2"):
        response = signed_up_client.get("/", params={"page": page})
        assert response.status_code == 200
        assert "the one" in response.text


def test_timeline_filters_by_tag(signed_up_client, db, drink, seed_checkin):
    user = db.scalar(select(User))
    tag = Tag(
        id=new_id(), name="Hoppy", name_norm="hoppy", created_by="seed", created_at=utcnow_iso()
    )
    db.add(tag)
    db.commit()
    drink.tags = [tag]
    db.commit()
    seed_checkin(drink, user_id=user.id, note="tagged-hit")
    other = Drink(
        id=new_id(),
        name="Test Cider",
        name_norm="test cider",
        producer_id=drink.producer_id,
        category="cider",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(other)
    db.commit()
    seed_checkin(other, user_id=user.id, note="untagged-miss")
    response = signed_up_client.get("/", params={"tag": "Hoppy"})
    assert response.status_code == 200
    assert "tagged-hit" in response.text
    assert "untagged-miss" not in response.text
    # The page names the active tag and offers the way out.
    assert "Tag: Hoppy" in response.text
    assert '<a href="/">Clear</a>' in response.text


def test_timeline_tag_filter_unknown_name(signed_up_client, db, drink, seed_checkin):
    user = db.scalar(select(User))
    seed_checkin(drink, user_id=user.id, note="the-hidden-one")
    # The filter is honest: a name that matches no tag shows the empty feed,
    # not the full one.
    response = signed_up_client.get("/", params={"tag": "zzznope"})
    assert response.status_code == 200
    assert "No check-ins tagged zzznope." in response.text
    assert "the-hidden-one" not in response.text


def test_timeline_load_more_carries_the_tag(signed_up_client, db, drink, seed_checkin):
    user = db.scalar(select(User))
    tag = Tag(
        id=new_id(), name="Hoppy", name_norm="hoppy", created_by="seed", created_at=utcnow_iso()
    )
    db.add(tag)
    db.commit()
    drink.tags = [tag]
    db.commit()
    for index in range(PAGE_SIZE + 5):
        seed_checkin(
            drink,
            user_id=user.id,
            created_at=f"2026-12-{index + 1:02d}T10:00:00.000000+00:00",
            note=f"note {index:02d}",
        )
    response = signed_up_client.get("/", params={"tag": "Hoppy"})
    # The filter rides the pagination link.
    assert "?page=2&amp;tag=Hoppy" in response.text
    response = signed_up_client.get("/", params={"tag": "Hoppy", "page": "2"})
    assert "note 04" in response.text
    assert "note 24" not in response.text


def test_timeline_after_checkin(signed_up_client, drink, extract_csrf):
    # End to end: log a drink, and it shows on the timeline.
    html = signed_up_client.get("/checkins/new").text
    response = signed_up_client.post(
        "/checkins/new",
        data={
            "drink_id": drink.id,
            "drink_name": "",
            "rating": "",
            "note": "Fresh.",
            "venue": "",
            "csrf_token": extract_csrf(html),
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    page = signed_up_client.get("/")
    assert "Fresh." in page.text
