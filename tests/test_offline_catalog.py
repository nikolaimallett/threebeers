"""The offline catalog flow (design.md §6), verified against real SQLite.

The client (app/static/js/offline/catalog.worker.js, run in a Web Worker)
speaks a specific SQL dialect
through SQLite-WASM: delta upserts that maintain the FTS indexes, and an FTS5
prefix search with a substring LIKE fallback. This test proves the snapshot
schema and those queries are sound — without a browser — by running the same
SQL against a built snapshot with Python's sqlite3.
"""

import sqlite3

import pytest

from app.models import Tag
from app.snapshot import build_snapshot, fts5_available
from app.util import new_id, utcnow_iso


def _apply_delta(connection, delta):
    """The delta-application SQL catalog.worker.js runs: producers first (so a drink's
    FTS row can pick up its producer name), then drinks, each maintained in
    the FTS indexes."""
    for producer in delta["producers"]:
        connection.execute(
            "INSERT OR REPLACE INTO producers (id, name, kind, location)"
            " VALUES (:id, :name, :kind, :location)",
            {k: producer[k] for k in ("id", "name", "kind", "location")},
        )
        connection.execute(
            "DELETE FROM producers_fts WHERE producer_id = :id",
            {"id": producer["id"]},
        )
        connection.execute(
            "INSERT INTO producers_fts (producer_id, name) VALUES (:id, :name)",
            {"id": producer["id"], "name": producer["name"]},
        )
    for drink in delta["drinks"]:
        connection.execute(
            "INSERT OR REPLACE INTO drinks (id, name, producer_id, category,"
            " style, abv, vintage) VALUES (:id, :name, :producer_id, :category,"
            " :style, :abv, :vintage)",
            {
                k: drink[k]
                for k in ("id", "name", "producer_id", "category", "style", "abv", "vintage")
            },
        )
        connection.execute(
            "DELETE FROM drinks_fts WHERE drink_id = :id",
            {"id": drink["id"]},
        )
        connection.execute(
            "INSERT INTO drinks_fts (drink_id, name, producer_name, style)"
            " VALUES (:id, :name,"
            " (SELECT name FROM producers WHERE id = :producer_id), :style)",
            {k: drink[k] for k in ("id", "name", "producer_id", "style")},
        )
        # Tags ride the drink upsert as {id, name} objects; the bare-names
        # shape (an offline creation) is skipped, mirroring setDrinkTags.
        tags = drink.get("tags") or []
        if tags and isinstance(tags[0], dict):
            for tag in tags:
                connection.execute(
                    "INSERT OR REPLACE INTO tags (id, name) VALUES (:id, :name)",
                    {"id": tag["id"], "name": tag["name"]},
                )
            connection.execute(
                "DELETE FROM drink_tags WHERE drink_id = :id",
                {"id": drink["id"]},
            )
            for tag in tags:
                connection.execute(
                    "INSERT OR IGNORE INTO drink_tags (drink_id, tag_id)"
                    " VALUES (:drink_id, :tag_id)",
                    {"drink_id": drink["id"], "tag_id": tag["id"]},
                )
    connection.commit()


def _search_fts(connection, match, category=None):
    sql = (
        "SELECT d.id, d.name, p.name AS producer_name, d.category"
        " FROM drinks_fts JOIN drinks d ON d.id = drinks_fts.drink_id"
        " JOIN producers p ON p.id = d.producer_id"
        " WHERE drinks_fts MATCH :match"
    )
    params = {"match": match}
    if category:
        sql += " AND d.category = :category"
        params["category"] = category
    sql += " ORDER BY bm25(drinks_fts) LIMIT 100"
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute(sql, params)]
    finally:
        connection.row_factory = None


def test_delta_upserts_and_fts_search(db, producer, drink, tmp_path):
    if not fts5_available(db):
        pytest.skip("this SQLite build has no FTS5")
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    connection = sqlite3.connect(dest)
    try:
        # The seeded drink is already findable by a partial name.
        seeded = _search_fts(connection, '"test"*')
        assert [row["id"] for row in seeded] == [drink.id]

        # A delta in the exact shape /api/changes returns lands a new producer
        # and drink, and the FTS indexes pick them up.
        _apply_delta(
            connection,
            {
                "producers": [
                    {"id": "p2", "name": "Second Brewery", "kind": "brewery", "location": None}
                ],
                "drinks": [
                    {
                        "id": "d2",
                        "name": "Second Beer",
                        "producer_id": "p2",
                        "category": "beer",
                        "style": None,
                        "abv": None,
                        "vintage": None,
                    }
                ],
            },
        )

        found = _search_fts(connection, '"second"*')
        assert [(row["id"], row["producer_name"]) for row in found] == [
            ("d2", "Second Brewery")
        ]

        # The category filter narrows to the matching drink only.
        assert _search_fts(connection, '"beer"*', category="wine") == []
        beer_ids = {row["id"] for row in _search_fts(connection, '"beer"*', category="beer")}
        assert beer_ids == {drink.id, "d2"}
    finally:
        connection.close()


def test_delta_is_idempotent(db, producer, drink, tmp_path):
    """Re-applying a delta must not duplicate rows — the outbox retries."""
    if not fts5_available(db):
        pytest.skip("this SQLite build has no FTS5")
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    delta = {
        "producers": [
            {"id": "p2", "name": "Second Brewery", "kind": "brewery", "location": None}
        ],
        "drinks": [
            {
                "id": "d2",
                "name": "Second Beer",
                "producer_id": "p2",
                "category": "beer",
                "style": None,
                "abv": None,
                "vintage": None,
            }
        ],
    }
    connection = sqlite3.connect(dest)
    try:
        _apply_delta(connection, delta)
        _apply_delta(connection, delta)
        assert connection.execute("SELECT COUNT(*) FROM drinks").fetchone()[0] == 2
        assert connection.execute("SELECT COUNT(*) FROM drinks_fts").fetchone()[0] == 2
    finally:
        connection.close()


def test_delta_applies_tags(db, producer, drink, tmp_path):
    """Tags ride the drink upsert; the local catalog keeps the drink <-> tag
    join, so a tag edit propagates (design.md §6)."""
    if not fts5_available(db):
        pytest.skip("this SQLite build has no FTS5")
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    connection = sqlite3.connect(dest)
    try:
        _apply_delta(
            connection,
            {
                "producers": [],
                "drinks": [
                    {
                        "id": "d-tag",
                        "name": "Tagged Beer",
                        "producer_id": producer.id,
                        "category": "beer",
                        "style": None,
                        "abv": None,
                        "vintage": None,
                        "tags": [{"id": "t-1", "name": "Semisweet"}],
                    }
                ],
            },
        )
        rows = connection.execute(
            "SELECT t.name FROM drink_tags dt JOIN tags t ON t.id = dt.tag_id"
            " WHERE dt.drink_id = 'd-tag'"
        ).fetchall()
        assert [row[0] for row in rows] == ["Semisweet"]
    finally:
        connection.close()


def test_offline_created_rows_are_searchable_at_once(db, producer, tmp_path):
    """An offline-created producer and drink are inserted into the local
    catalog on creation (design.md §6), so search finds them right away —
    before any sync. The upserts are the same statements catalog.worker.js runs."""
    if not fts5_available(db):
        pytest.skip("this SQLite build has no FTS5")
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    connection = sqlite3.connect(dest)
    try:
        connection.execute(
            "INSERT OR REPLACE INTO producers (id, name, kind, location)"
            " VALUES (:id, :name, :kind, :location)",
            {"id": "p-off", "name": "Offline Brewery", "kind": "brewery", "location": None},
        )
        connection.execute(
            "DELETE FROM producers_fts WHERE producer_id = :id",
            {"id": "p-off"},
        )
        connection.execute(
            "INSERT INTO producers_fts (producer_id, name) VALUES (:id, :name)",
            {"id": "p-off", "name": "Offline Brewery"},
        )
        connection.execute(
            "INSERT OR REPLACE INTO drinks (id, name, producer_id, category,"
            " style, abv, vintage) VALUES (:id, :name, :producer_id, :category,"
            " :style, :abv, :vintage)",
            {
                "id": "d-off",
                "name": "Offline Beer",
                "producer_id": "p-off",
                "category": "beer",
                "style": None,
                "abv": None,
                "vintage": None,
            },
        )
        connection.execute(
            "DELETE FROM drinks_fts WHERE drink_id = :id",
            {"id": "d-off"},
        )
        connection.execute(
            "INSERT INTO drinks_fts (drink_id, name, producer_name, style)"
            " VALUES (:id, :name,"
            " (SELECT name FROM producers WHERE id = :producer_id), :style)",
            {"id": "d-off", "name": "Offline Beer", "producer_id": "p-off", "style": None},
        )
        connection.commit()

        found = _search_fts(connection, '"offline"*')
        assert [(row["id"], row["producer_name"]) for row in found] == [
            ("d-off", "Offline Brewery")
        ]
    finally:
        connection.close()


def test_like_fallback_finds_the_seeded_drink(db, producer, drink, tmp_path):
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    connection = sqlite3.connect(dest)
    try:
        rows = connection.execute(
            "SELECT d.id FROM drinks d JOIN producers p ON p.id = d.producer_id"
            " WHERE d.name LIKE :pattern ESCAPE '\\'",
            {"pattern": "%est Be%"},
        ).fetchall()
        assert [row[0] for row in rows] == [drink.id]
    finally:
        connection.close()


def test_producer_search_fts_and_like_fallback(db, producer, tmp_path):
    """The drink form's producer picker searches the local catalog: the same
    statements catalog.worker.js runs — an FTS prefix match, and the LIKE
    substring fallback — over the snapshot's producers table."""
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    connection = sqlite3.connect(dest)
    connection.row_factory = sqlite3.Row
    try:
        if fts5_available(db):
            found = connection.execute(
                "SELECT p.id, p.name, p.kind FROM producers_fts"
                " JOIN producers p ON p.id = producers_fts.producer_id"
                " WHERE producers_fts MATCH :match"
                " ORDER BY bm25(producers_fts) LIMIT 100",
                {"match": '"test"*'},
            ).fetchall()
            assert [(row["id"], row["name"], row["kind"]) for row in found] == [
                (producer.id, producer.name, producer.kind)
            ]
        rows = connection.execute(
            "SELECT id, name, kind FROM producers"
            " WHERE name LIKE :pattern ESCAPE '\\'"
            " ORDER BY name LIMIT 100",
            {"pattern": "%est Brew%"},
        ).fetchall()
        assert [row["id"] for row in rows] == [producer.id]
    finally:
        connection.row_factory = None
        connection.close()


def test_snapshot_schema_has_no_liveness_columns(db, producer, drink, tmp_path):
    """The snapshot holds live rows only, so its tables carry no
    active/merged columns — local search must not reference them."""
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    connection = sqlite3.connect(dest)
    try:
        drink_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(drinks)")
        }
        producer_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(producers)")
        }
    finally:
        connection.close()
    assert drink_columns == {"id", "name", "producer_id", "category", "style", "abv", "vintage"}
    assert producer_columns == {"id", "name", "kind", "location"}

def test_tag_search_finds_the_seeded_tag(db, producer, drink, tmp_path):
    """The drink form's tag typeahead searches the local catalog: the same
    statement catalog.worker.js runs — a case-insensitive substring — over
    the snapshot's tags table."""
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
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    connection = sqlite3.connect(dest)
    try:
        rows = connection.execute(
            "SELECT id, name FROM tags"
            " WHERE name LIKE :pattern ESCAPE '\\'"
            " ORDER BY name LIMIT 100",
            {"pattern": "%emis%"},
        ).fetchall()
        assert [row[1] for row in rows] == ["Semisweet"]
    finally:
        connection.close()
