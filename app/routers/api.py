"""JSON API for the PWA's offline features (design.md §5): the catalog
snapshot and its deltas, plus the idempotent write endpoints the offline
outbox flushes through.

Same session auth as the HTML pages — every endpoint requires a logged-in
session and answers 401 (JSON) otherwise. State-changing endpoints carry the
CSRF token in an ``X-CSRF-Token`` header rather than a form field (design.md
§10): the client reads the token the page already renders and echoes it back.

Writes are idempotent on client-generated ids: re-posting an existing id is an
accepted no-op, so a flush that retries after a dropped connection never
duplicates (design.md §5).
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from sqlalchemy import bindparam, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.catalog import (
    clean_tag_names,
    find_duplicate_drink,
    find_duplicate_producer,
    normalize_name,
    resolve_tags,
    validate_abv,
    validate_category,
    validate_kind,
    validate_name,
    validate_vintage,
)
from app.checkins import (
    rating_to_stored,
    soft_delete_checkin,
    validate_rating,
)
from app.db import get_db
from app.models import Checkin, Drink, Producer
from app.security import csrf_binding, get_current_user, verify_csrf_token
from app.snapshot import (
    SCHEMA_VERSION,
    build_snapshot,
    current_watermark,
    snapshot_schema_version,
    snapshot_watermark,
)
from app.util import is_valid_id, to_iso, utcnow_iso

router = APIRouter(prefix="/api")

# Snapshot cache: one file per instance, beside the database on the volume
# (design.md §7: /data holds threebeers.db and snapshot/).
SNAPSHOT_FILENAME = "catalog.db"
SNAPSHOT_MEDIA_TYPE = "application/x-sqlite3"

# A client-supplied created_at is the device's clock at the moment the row was
# made — always in the past. The tolerance keeps a device a few minutes fast
# from sticking its outbox; a wrong-year clock is refused, because a future
# check-in would pin the top of the timeline forever.
FUTURE_TOLERANCE = timedelta(minutes=5)


# --- guards ----------------------------------------------------------------------


def _require_user(request: Request, db: Session):
    """The session-authenticated caller, or 401. Every /api/ endpoint is
    session-gated (design.md §5)."""
    user = get_current_user(request, db)
    if user is None:
        raise HTTPException(status_code=401, detail="Log in to use the offline API.")
    return user


def _require_csrf(request: Request) -> None:
    """State-changing API writes are CSRF-protected like form POSTs (design.md
    §10). The token rides in a header: the client reads the one the page
    renders and echoes it back."""
    if not verify_csrf_token(request.headers.get("x-csrf-token", ""), csrf_binding(request)):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")


async def _json_body(request: Request) -> Any:
    """The parsed JSON body, or 400 when the request carries none."""
    try:
        return await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Expected a JSON body.")


def _as_utc(moment: datetime) -> datetime:
    """A naive timestamp is read as UTC: the catalog stores UTC, and letting a
    naive value ride on the server's local clock would shift it."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment


def _normalize_since(raw: str) -> str:
    """Parse a client-supplied ISO 8601 timestamp into the fixed-width UTC form
    the catalog stores, so the delta comparison is a correct string comparison.
    400 when it does not parse."""
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="since is not valid ISO 8601.")
    return to_iso(_as_utc(moment))


def _optional_text(body: dict, key: str) -> str | None:
    """A stripped optional string field, or None when absent/blank/not text —
    matching how the HTML forms store empty optional fields as NULL."""
    value = body.get(key)
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _is_json_number(value: Any) -> bool:
    """True for a JSON number — an int or a float, never a bool (JSON's
    true/false is not a number) and never a string."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_json_whole_number(value: Any) -> bool:
    """True for a JSON integer — an int, never a bool. A float is refused even
    when whole: 2020.0 is not the integer the field asks for, and 2020.7 must
    not truncate to 2020 on the quiet."""
    return isinstance(value, int) and not isinstance(value, bool)


def _normalize_timestamp(raw: Any) -> tuple[str | None, str | None]:
    """A client-supplied timestamp, normalized to the fixed-width UTC ISO
    form the rest of the app stores (design.md §4), or an error message.
    Returns (None, None) when the field is absent so the caller can default
    it — an offline client may omit it and mean "now". A timestamp more than
    FUTURE_TOLERANCE ahead of the server's clock is refused: the field is the
    device's clock at logging time, and a wrong-year clock must not stick
    rows at the top of the timeline."""
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "Timestamp must be a string."
    try:
        moment = datetime.fromisoformat(raw)
    except ValueError:
        return None, "Timestamp is not valid ISO 8601."
    moment = _as_utc(moment)
    if moment > datetime.now(UTC) + FUTURE_TOLERANCE:
        return None, "Timestamp is in the future."
    return to_iso(moment), None


# --- snapshot --------------------------------------------------------------------


@router.get("/snapshot")
def get_snapshot(request: Request, db: Session = Depends(get_db)):
    """The full catalog as a prebuilt SQLite file (design.md §5). Built on
    demand and cached to the volume. The ETag is the file's watermark and may
    trail the database's: a conditional GET that matches it returns 304 and
    the client closes the gap with /api/changes — rebuilding the file on every
    catalog move would move the ETag and turn every delta into a full
    re-download. The file is rebuilt when it is missing or unreadable, when
    its schema version is old (an old-schema file never 304s, so the client
    always lands on the new shape even when the watermark has not moved), or
    when the request carries no ``If-None-Match`` — a full download always
    gets the current catalog."""
    _require_user(request, db)
    snapshot_path = request.app.state.snapshot_dir / SNAPSHOT_FILENAME
    wants_full = not request.headers.get("if-none-match")

    with request.app.state.snapshot_lock:
        watermark = current_watermark(db)
        built = snapshot_watermark(snapshot_path)
        version = snapshot_schema_version(snapshot_path)
        schema_is_old = version != SCHEMA_VERSION
        if built is None or schema_is_old or wants_full:
            build_snapshot(db, snapshot_path)
            built = watermark

    etag = f'"{built}"'
    if not schema_is_old and request.headers.get("if-none-match", "").strip() == etag:
        return Response(status_code=304)
    return FileResponse(
        snapshot_path,
        media_type=SNAPSHOT_MEDIA_TYPE,
        headers={"ETag": etag, "Cache-Control": "no-cache"},
    )


# --- changes ---------------------------------------------------------------------


@router.get("/changes")
def get_changes(request: Request, since: str = "", db: Session = Depends(get_db)):
    """The catalog delta since ``since`` (design.md §5): rows created or edited
    after the watermark, as ``op: "upsert"`` entries — an edit stamps
    ``updated_at``, so it rides the delta too. Only live rows ride: merged and
    hidden rows stay out, the same rule the snapshot carries — a delta must not
    resurrect a row the server has replaced. Merged/tombstoned ops arrive with
    the M4 merge tool; upserts are the only op reachable today."""
    _require_user(request, db)
    if not since:
        raise HTTPException(status_code=400, detail="since is required.")
    # Normalized to the stored fixed-width UTC form before the comparison: a
    # `since` in any other valid ISO 8601 shape would otherwise compare
    # wrong against the stored rows and silently skip them.
    since = _normalize_since(since)

    drink_rows = db.execute(
        text(
            "SELECT id, name, producer_id, category, style, abv, vintage"
            " FROM drinks"
            " WHERE (created_at > :since OR updated_at > :since)"
            " AND active = 1 AND merged_into IS NULL"
            " ORDER BY created_at, id"
        ),
        {"since": since},
    ).all()
    producer_rows = db.execute(
        text(
            "SELECT id, name, kind, location FROM producers"
            " WHERE (created_at > :since OR updated_at > :since)"
            " AND merged_into IS NULL"
            " ORDER BY created_at, id"
        ),
        {"since": since},
    ).all()

    # Tags ride the drink upserts (design.md §5): a tag edit propagates to the
    # local catalog, which keeps the drink_tags join.
    tags_by_drink = _tags_by_drink(db, [row[0] for row in drink_rows])
    drinks = [
        {"op": "upsert", "id": row[0], "name": row[1], "producer_id": row[2],
         "category": row[3], "style": row[4], "abv": row[5], "vintage": row[6],
         "tags": tags_by_drink.get(row[0], [])}
        for row in drink_rows
    ]
    producers = [
        {"op": "upsert", "id": row[0], "name": row[1], "kind": row[2], "location": row[3]}
        for row in producer_rows
    ]
    # The watermark is read in the same transaction as the rows above, so the
    # client can advance past exactly what it received.
    return {"watermark": current_watermark(db), "drinks": drinks, "producers": producers}


def _tags_by_drink(db: Session, drink_ids: list[str]) -> dict[str, list[dict]]:
    """Each drink's tags as {id, name} objects, keyed by drink id — one batched
    query, so a delta's drinks fetch their tags together, not one per drink."""
    if not drink_ids:
        return {}
    rows = db.execute(
        text(
            "SELECT dt.drink_id, t.id, t.name FROM drink_tags dt"
            " JOIN tags t ON t.id = dt.tag_id"
            " WHERE dt.drink_id IN :drink_ids"
        ).bindparams(bindparam("drink_ids", expanding=True)),
        {"drink_ids": drink_ids},
    )
    tags: dict[str, list[dict]] = {}
    for drink_id, tag_id, tag_name in rows:
        tags.setdefault(drink_id, []).append({"id": tag_id, "name": tag_name})
    return tags


# --- check-ins -------------------------------------------------------------------


@router.post("/checkins")
async def post_checkins(request: Request, db: Session = Depends(get_db)):
    """Accept a batch of check-ins (design.md §5). Each item is validated on
    its own: the response names what was accepted and what was rejected, and
    a bad item never blocks the good ones."""
    user = _require_user(request, db)
    _require_csrf(request)
    body = await _json_body(request)

    items = body.get("checkins") if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise HTTPException(status_code=400, detail='Expected {"checkins": [...]}.')

    accepted: list[str] = []
    rejected: list[dict] = []
    for item in items:
        checkin_id, error = _ingest_checkin(db, user, item)
        if error is None:
            accepted.append(checkin_id)
        else:
            rejected.append({"id": checkin_id, "error": error})
    db.commit()
    return {"accepted": accepted, "rejected": rejected}


def _ingest_checkin(db: Session, user, item: Any) -> tuple[str | None, str | None]:
    """Validate and store one batch item. Returns (id, None) on accept — a
    re-post of an existing id is an accepted no-op — or (id, error) on
    reject. The id is whatever the client sent (None when it sent none), so a
    rejection is always attributable."""
    if not isinstance(item, dict):
        return None, "Each check-in must be an object."
    checkin_id = item.get("id")
    if not isinstance(checkin_id, str) or not checkin_id:
        return None, "A check-in needs an id."
    if not is_valid_id(checkin_id):
        return checkin_id, "A check-in id is not valid."

    # Idempotent: the id already exists, so this is a retry, not a new row.
    # Client-generated UUIDv7 ids make a cross-user collision impractical
    # (design.md §4). An id the caller owns is an accepted no-op; one owned
    # by someone else is refused — accepting it would settle the poster's
    # record as sent while nothing of theirs is stored (design.md §5).
    existing = db.get(Checkin, checkin_id)
    if existing is not None:
        if existing.user_id != user.id:
            return checkin_id, "That check-in id is already in use."
        return checkin_id, None

    drink = db.get(Drink, item.get("drink_id") or "")
    if drink is None or drink.active != 1 or drink.merged_into is not None:
        return checkin_id, "That drink doesn't exist."

    rating_value: int | None = None
    raw_rating = item.get("rating")
    if raw_rating is not None:
        if not _is_json_number(raw_rating):
            return checkin_id, "Rating must be a number."
        try:
            rating_float = float(raw_rating)
        except OverflowError:
            # A JSON integer too large for a float.
            return checkin_id, "Rating must be a number."
        if (error := validate_rating(rating_float)) is not None:
            return checkin_id, error
        rating_value = rating_to_stored(rating_float)

    created_at, error = _normalize_timestamp(item.get("created_at"))
    if error is not None:
        return checkin_id, error
    created_at = created_at or utcnow_iso()

    note = item.get("note")
    if note is not None and not isinstance(note, str):
        return checkin_id, "Note must be text."
    venue = item.get("venue")
    if venue is not None and not isinstance(venue, str):
        return checkin_id, "Venue must be text."

    db.add(
        Checkin(
            id=checkin_id,
            user_id=user.id,
            drink_id=drink.id,
            rating=rating_value,
            # A blank optional field stores NULL, the way the HTML forms store
            # it — not an empty string the two paths would disagree on.
            note=(note.strip() or None) if isinstance(note, str) else None,
            venue=(venue.strip() or None) if isinstance(venue, str) else None,
            created_at=created_at,
            logged_at=utcnow_iso(),
            deleted=0,
        )
    )
    return checkin_id, None


@router.delete("/checkins/{checkin_id}")
def delete_checkin(request: Request, checkin_id: str, db: Session = Depends(get_db)):
    """Soft-delete a check-in (design.md §5). Owner only; idempotent — an
    already-tombstoned check-in is a no-op, so a retried flush is safe."""
    user = _require_user(request, db)
    _require_csrf(request)
    checkin = db.get(Checkin, checkin_id)
    if checkin is None:
        raise HTTPException(status_code=404)
    if checkin.user_id != user.id:
        raise HTTPException(status_code=403, detail="You can only delete your own check-ins.")
    if checkin.deleted != 1:
        soft_delete_checkin(db, checkin)
    return {"id": checkin.id, "deleted": True}


# --- drinks / producers ----------------------------------------------------------


@router.post("/drinks")
async def post_drinks(request: Request, db: Session = Depends(get_db)):
    """Create a drink from an offline flush, on a client-generated id (design.md
    §5). Idempotent on the id; a name that duplicates an existing drink under a
    different id is refused, and the client surfaces the item as stuck."""
    user = _require_user(request, db)
    _require_csrf(request)
    body = await _json_body(request)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object.")

    drink_id = body.get("id")
    if not isinstance(drink_id, str) or not drink_id:
        raise HTTPException(status_code=422, detail="A drink needs an id.")
    if not is_valid_id(drink_id):
        raise HTTPException(status_code=422, detail="A drink id is not valid.")
    existing = db.get(Drink, drink_id)
    if existing is not None:
        # Idempotent re-post: a row the caller owns is a no-op. One owned by
        # someone else is refused rather than settled as sent (design.md §5).
        if existing.created_by != user.id:
            raise HTTPException(status_code=409, detail="That drink id is already in use.")
        return {"id": drink_id, "created": False}

    name = body.get("name", "")
    if (error := validate_name(name) if isinstance(name, str) else "Name is required.") is not None:
        raise HTTPException(status_code=422, detail=error)
    category = body.get("category", "")
    if (error := validate_category(category)) is not None:
        raise HTTPException(status_code=422, detail=error)

    # Tags ride the drink creation record (design.md §6: the drink op carries
    # them; there is no drink-edit flow). A list of names, cleaned and
    # deduped, resolved to rows on create.
    raw_tags = body.get("tags") or []
    if not isinstance(raw_tags, list) or not all(isinstance(tag, str) for tag in raw_tags):
        raise HTTPException(status_code=422, detail="Tags must be a list of names.")

    producer = db.get(Producer, body.get("producer_id") or "")
    if producer is None or producer.merged_into is not None:
        raise HTTPException(status_code=422, detail="Pick a producer.")

    abv_value: float | None = None
    raw_abv = body.get("abv")
    if raw_abv is not None:
        if not _is_json_number(raw_abv):
            raise HTTPException(status_code=422, detail="ABV must be a number.")
        try:
            abv_value = float(raw_abv)
        except OverflowError:
            # A JSON integer too large for a float.
            raise HTTPException(status_code=422, detail="ABV must be a number.")
        if (error := validate_abv(abv_value)) is not None:
            raise HTTPException(status_code=422, detail=error)

    vintage_value: int | None = None
    raw_vintage = body.get("vintage")
    if raw_vintage is not None:
        if not _is_json_whole_number(raw_vintage):
            raise HTTPException(status_code=422, detail="Vintage must be a whole number.")
        vintage_value = raw_vintage
        if (error := validate_vintage(vintage_value)) is not None:
            raise HTTPException(status_code=422, detail=error)

    created_at, error = _normalize_timestamp(body.get("created_at"))
    if error is not None:
        raise HTTPException(status_code=422, detail=error)

    normalized = normalize_name(name)
    if find_duplicate_drink(db, producer.id, normalized) is not None:
        # The centralized dedupe routine (design.md §4): one active drink per
        # (producer, name_norm). A different id means a genuine duplicate.
        raise HTTPException(
            status_code=422,
            detail="A drink with this name already exists for this producer.",
        )

    stamp = created_at or utcnow_iso()
    drink = Drink(
        id=drink_id,
        name=name.strip(),
        name_norm=normalized,
        producer_id=producer.id,
        category=category,
        style=_optional_text(body, "style"),
        abv=abv_value,
        vintage=vintage_value,
        notes=_optional_text(body, "notes"),
        created_by=user.id,
        created_at=stamp,
        updated_at=stamp,
    )
    drink.tags = resolve_tags(db, clean_tag_names(raw_tags), user.id)
    db.add(drink)
    try:
        db.commit()
    except IntegrityError:
        # The check passed, but a concurrent create won the race and the
        # unique index refused ours (design.md §4): answer the same refusal
        # the check would have produced.
        db.rollback()
        if find_duplicate_drink(db, producer.id, normalized) is None:
            raise  # not a name collision — the generic handler logs it
        raise HTTPException(
            status_code=422,
            detail="A drink with this name already exists for this producer.",
        )
    return {"id": drink_id, "created": True}


@router.post("/producers")
async def post_producers(request: Request, db: Session = Depends(get_db)):
    """Create a producer from an offline flush, on a client-generated id (design.md
    §5). Idempotent on the id; a duplicate normalized name under a different id
    is refused."""
    user = _require_user(request, db)
    _require_csrf(request)
    body = await _json_body(request)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object.")

    producer_id = body.get("id")
    if not isinstance(producer_id, str) or not producer_id:
        raise HTTPException(status_code=422, detail="A producer needs an id.")
    if not is_valid_id(producer_id):
        raise HTTPException(status_code=422, detail="A producer id is not valid.")
    existing = db.get(Producer, producer_id)
    if existing is not None:
        # Idempotent re-post: an own row is a no-op; someone else's id is
        # refused rather than settled as sent (design.md §5).
        if existing.created_by != user.id:
            raise HTTPException(status_code=409, detail="That producer id is already in use.")
        return {"id": producer_id, "created": False}

    name = body.get("name", "")
    if (error := validate_name(name) if isinstance(name, str) else "Name is required.") is not None:
        raise HTTPException(status_code=422, detail=error)
    kind = body.get("kind", "")
    if (error := validate_kind(kind)) is not None:
        raise HTTPException(status_code=422, detail=error)

    created_at, error = _normalize_timestamp(body.get("created_at"))
    if error is not None:
        raise HTTPException(status_code=422, detail=error)

    normalized = normalize_name(name)
    if find_duplicate_producer(db, normalized) is not None:
        raise HTTPException(
            status_code=422,
            detail="A producer with this name already exists.",
        )

    stamp = created_at or utcnow_iso()
    db.add(
        Producer(
            id=producer_id,
            name=name.strip(),
            name_norm=normalized,
            kind=kind,
            location=_optional_text(body, "location"),
            notes=_optional_text(body, "notes"),
            created_by=user.id,
            created_at=stamp,
            updated_at=stamp,
        )
    )
    try:
        db.commit()
    except IntegrityError:
        # The check passed, but a concurrent create won the race and the
        # unique index refused ours (design.md §4): answer the same refusal
        # the check would have produced.
        db.rollback()
        if find_duplicate_producer(db, normalized) is None:
            raise  # not a name collision — the generic handler logs it
        raise HTTPException(
            status_code=422,
            detail="A producer with this name already exists.",
        )
    return {"id": producer_id, "created": True}


# --- catalog edits ------------------------------------------------------------------


@router.post("/drinks/{drink_id}")
async def update_drink(request: Request, drink_id: str, db: Session = Depends(get_db)):
    """Apply an offline drink edit (design.md §5): the row is addressed by its
    id, so a rename re-runs the dedupe check excluding this row and a merged
    row is refused. Re-posting the same edit lands the same row."""
    user = _require_user(request, db)
    _require_csrf(request)
    drink = db.get(Drink, drink_id)
    if drink is None:
        raise HTTPException(status_code=404, detail="That drink doesn't exist.")
    if drink.merged_into is not None:
        raise HTTPException(status_code=409, detail="That drink was merged into another.")
    body = await _json_body(request)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object.")

    name = body.get("name", "")
    if (error := validate_name(name) if isinstance(name, str) else "Name is required.") is not None:
        raise HTTPException(status_code=422, detail=error)
    category = body.get("category", "")
    if (error := validate_category(category)) is not None:
        raise HTTPException(status_code=422, detail=error)

    # The producer is editable: the payload carries the target by id. A
    # missing producer_id leaves the row where it is; a present one that does
    # not resolve is refused (the resolution the form runs).
    target_producer_id = drink.producer_id
    raw_producer = body.get("producer_id")
    if raw_producer:
        if not isinstance(raw_producer, str):
            raise HTTPException(status_code=422, detail="Producer is required.")
        target = db.get(Producer, raw_producer)
        if target is None or target.merged_into is not None:
            raise HTTPException(status_code=422, detail="That producer doesn't exist.")
        target_producer_id = target.id

    raw_tags = body.get("tags") or []
    if not isinstance(raw_tags, list) or not all(isinstance(tag, str) for tag in raw_tags):
        raise HTTPException(status_code=422, detail="Tags must be a list of names.")

    abv_value: float | None = None
    raw_abv = body.get("abv")
    if raw_abv is not None:
        if not _is_json_number(raw_abv):
            raise HTTPException(status_code=422, detail="ABV must be a number.")
        try:
            abv_value = float(raw_abv)
        except OverflowError:
            # A JSON integer too large for a float.
            raise HTTPException(status_code=422, detail="ABV must be a number.")
        if (error := validate_abv(abv_value)) is not None:
            raise HTTPException(status_code=422, detail=error)

    vintage_value: int | None = None
    raw_vintage = body.get("vintage")
    if raw_vintage is not None:
        if not _is_json_whole_number(raw_vintage):
            raise HTTPException(status_code=422, detail="Vintage must be a whole number.")
        vintage_value = raw_vintage
        if (error := validate_vintage(vintage_value)) is not None:
            raise HTTPException(status_code=422, detail=error)

    normalized = normalize_name(name)
    # The dedupe intent, scoped to the target producer: moving the drink
    # re-runs it against the producer it is moving to (design.md §4).
    duplicate = find_duplicate_drink(db, target_producer_id, normalized)
    if duplicate is not None and duplicate.id != drink.id:
        raise HTTPException(
            status_code=422,
            detail="A drink with this name already exists for this producer.",
        )

    # Tags resolve before the edit is applied: a raced tag name rolls back
    # cleanly here (resolve_tags retries), where a rollback after the edit
    # would discard the pending edit too.
    tag_rows = resolve_tags(db, clean_tag_names(raw_tags), user.id)

    try:
        drink.producer_id = target_producer_id
        drink.name = name.strip()
        drink.name_norm = normalized
        drink.category = category
        drink.style = _optional_text(body, "style")
        drink.abv = abv_value
        drink.vintage = vintage_value
        drink.notes = _optional_text(body, "notes")
        drink.tags = tag_rows
        drink.updated_at = utcnow_iso()
        db.commit()
    except IntegrityError:
        # The edit raced a concurrent create of the same (producer, name): the
        # index refused it (design.md §4). Answer the same refusal the check
        # would have produced. (The whole edit is inside the try: the tags
        # assignment flushes too, so the collision can surface before the
        # commit.)
        db.rollback()
        duplicate = find_duplicate_drink(db, target_producer_id, normalized)
        if duplicate is None or duplicate.id == drink.id:
            raise  # not a name collision — the generic handler logs it
        raise HTTPException(
            status_code=422,
            detail="A drink with this name already exists for this producer.",
        )
    return {"id": drink.id, "updated": True}


@router.post("/producers/{producer_id}")
async def update_producer(request: Request, producer_id: str, db: Session = Depends(get_db)):
    """Apply an offline producer edit (design.md §5): a rename re-runs the
    dedupe check excluding this row and a merged row is refused. Re-posting the
    same edit lands the same row."""
    _require_user(request, db)
    _require_csrf(request)
    producer = db.get(Producer, producer_id)
    if producer is None:
        raise HTTPException(status_code=404, detail="That producer doesn't exist.")
    if producer.merged_into is not None:
        raise HTTPException(status_code=409, detail="That producer was merged into another.")
    body = await _json_body(request)
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected a JSON object.")

    name = body.get("name", "")
    if (error := validate_name(name) if isinstance(name, str) else "Name is required.") is not None:
        raise HTTPException(status_code=422, detail=error)
    kind = body.get("kind", "")
    if (error := validate_kind(kind)) is not None:
        raise HTTPException(status_code=422, detail=error)

    normalized = normalize_name(name)
    duplicate = find_duplicate_producer(db, normalized)
    if duplicate is not None and duplicate.id != producer.id:
        raise HTTPException(
            status_code=422,
            detail="A producer with this name already exists.",
        )

    producer.name = name.strip()
    producer.name_norm = normalized
    producer.kind = kind
    producer.location = _optional_text(body, "location")
    producer.notes = _optional_text(body, "notes")
    producer.updated_at = utcnow_iso()
    try:
        db.commit()
    except IntegrityError:
        # The rename raced a concurrent create of the same name: the index
        # refused it (design.md §4). Answer the same refusal the check would
        # have produced.
        db.rollback()
        duplicate = find_duplicate_producer(db, normalized)
        if duplicate is None or duplicate.id == producer.id:
            raise  # not a name collision — the generic handler logs it
        raise HTTPException(
            status_code=422,
            detail="A producer with this name already exists.",
        )
    return {"id": producer.id, "updated": True}