"""Catalog snapshot builder (design.md §5, §7): what lands in the file, the
watermark that drives staleness, and the FTS5-optional indexes."""

import sqlite3

from app.models import Drink, Tag
from app.snapshot import (
    SCHEMA_VERSION,
    build_snapshot,
    current_watermark,
    fts5_available,
    snapshot_watermark,
)
from app.util import new_id, utcnow_iso


def _snapshot_rows(path, query, params=()):
    connection = sqlite3.connect(path)
    try:
        return connection.execute(query, params).fetchall()
    finally:
        connection.close()


def _snapshot_tables(path):
    return {
        row[0]
        for row in _snapshot_rows(
            path, "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }


def test_build_snapshot_writes_live_rows(db, producer, drink, tmp_path):
    dest = tmp_path / "catalog.db"
    watermark = build_snapshot(db, dest)

    assert dest.is_file()
    assert watermark == current_watermark(db)
    assert _snapshot_rows(dest, "SELECT id FROM drinks") == [(drink.id,)]
    assert _snapshot_rows(dest, "SELECT id FROM producers") == [(producer.id,)]
    meta = dict(_snapshot_rows(dest, "SELECT key, value FROM meta"))
    assert meta["watermark"] == watermark


def test_build_snapshot_carries_tags(db, producer, drink, tmp_path):
    # The local catalog carries tags, so the drink form's tag typeahead can
    # suggest offline too (design.md §6).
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

    assert _snapshot_rows(dest, "SELECT name FROM tags") == [("Semisweet",)]


def test_build_snapshot_carries_drink_tags(db, producer, drink, tmp_path):
    # The drink <-> tag join ships with the snapshot, so a tag edit propagates
    # to the local catalog (design.md §6).
    tag = Tag(
        id=new_id(),
        name="Semisweet",
        name_norm="semisweet",
        created_by="seed",
        created_at=utcnow_iso(),
    )
    db.add(tag)
    db.flush()
    drink.tags.append(tag)
    db.commit()
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    rows = _snapshot_rows(
        dest,
        "SELECT t.name FROM drink_tags dt JOIN tags t ON t.id = dt.tag_id"
        " WHERE dt.drink_id = ?",
        (drink.id,),
    )
    assert rows == [("Semisweet",)]


def test_build_snapshot_empty_catalog(db, tmp_path):
    dest = tmp_path / "catalog.db"
    watermark = build_snapshot(db, dest)

    # Nothing to watermark yet: "" compares below any ISO timestamp, so the
    # first write always rebuilds.
    assert watermark == ""
    assert _snapshot_rows(dest, "SELECT COUNT(*) FROM drinks") == [(0,)]


def test_build_snapshot_excludes_merged_and_inactive(db, producer, drink, tmp_path):
    drink.active = 0
    db.commit()
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    assert _snapshot_rows(dest, "SELECT COUNT(*) FROM drinks") == [(0,)]


def test_build_snapshot_excludes_merged_producer(db, producer, drink, tmp_path):
    producer.merged_into = producer.id
    db.commit()
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)

    assert _snapshot_rows(dest, "SELECT COUNT(*) FROM producers") == [(0,)]


def test_snapshot_watermark_roundtrips(db, producer, drink, tmp_path):
    dest = tmp_path / "catalog.db"
    watermark = build_snapshot(db, dest)
    assert snapshot_watermark(dest) == watermark


def test_snapshot_schema_version_roundtrips(db, producer, drink, tmp_path):
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)
    meta = dict(_snapshot_rows(dest, "SELECT key, value FROM meta"))
    assert meta["schema_version"] == SCHEMA_VERSION


def test_snapshot_watermark_missing_file(tmp_path):
    assert snapshot_watermark(tmp_path / "nope.db") is None


def test_snapshot_watermark_corrupt_file(tmp_path):
    dest = tmp_path / "catalog.db"
    dest.write_bytes(b"not a sqlite file")
    assert snapshot_watermark(dest) is None


def test_current_watermark_is_the_newest_created_at(db, producer):
    later = "2999-01-01T00:00:00.000000+00:00"
    db.add(
        Drink(
            id=new_id(),
            name="Future Beer",
            name_norm="future beer",
            producer_id=producer.id,
            category="beer",
            created_by="seed",
            created_at=later,
        )
    )
    db.commit()
    assert current_watermark(db) == later


def test_current_watermark_sees_an_edit(db, producer, drink):
    # An edit stamps updated_at with no row created; the watermark reads it, so
    # the snapshot still rebuilds (design.md §4: the watermark is the newest
    # created_at/updated_at).
    later = "2999-01-01T00:00:00.000000+00:00"
    drink.updated_at = later
    db.commit()
    assert current_watermark(db) == later


def test_fts_indexes_present_when_available(db, producer, drink, tmp_path):
    dest = tmp_path / "catalog.db"
    build_snapshot(db, dest)
    tables = _snapshot_tables(dest)

    if fts5_available(db):
        assert {"drinks_fts", "producers_fts"} <= tables
        # The drink FTS row carries the producer name, matching the server's
        # drinks_fts content (migration 0003).
        rows = _snapshot_rows(
            dest,
            "SELECT name, producer_name FROM drinks_fts WHERE drink_id = ?",
            (drink.id,),
        )
        assert rows == [(drink.name, producer.name)]
    else:
        assert "drinks_fts" not in tables