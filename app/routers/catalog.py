"""Catalog routes (M1): browse + create producers and drinks.

The check-in jump from the drink dedupe prompt lands with the check-in slice.
"""

import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.catalog import (
    CATEGORIES,
    PRODUCER_KINDS,
    clean_tag_names,
    drink_checkin_stats,
    find_duplicate_drink,
    find_duplicate_producer,
    find_live_drink_by_slug,
    find_live_producer_by_name,
    find_live_producer_by_slug,
    find_tag_by_norm,
    normalize_name,
    producer_checkin_stats,
    resolve_tags,
    validate_abv,
    validate_category,
    validate_kind,
    validate_name,
    validate_vintage,
)
from app.checkins import PAGE_SIZE, checkin_entries
from app.db import get_db
from app.models import Checkin, Drink, Producer, Tag, drink_tags
from app.search import search_catalog, search_tags
from app.security import csrf_binding, get_current_user, verify_csrf_token
from app.util import is_valid_id, new_id, parse_page, utcnow_iso

router = APIRouter()

# The only handoff the drink form offers to producer creation: come back with
# a producer picked. Anything else is ignored (no open-redirect surface).
_RETURN_TO_DRINK_FORM = "/drinks/new"

# The handoff the check-in form offers to drink creation ("create this
# drink", flows.md: check-in): come back with the drink filled in.
_RETURN_TO_CHECKIN_FORM = "/checkins/new"

# The picker shows a shortlist, not the full search page (which caps at
# search.RESULT_LIMIT).
PICK_LIMIT = 10

# Ids are UUIDv7 strings (util.new_id); a ref that has that shape is an id,
# anything else is a name slug (design.md §5). A name that happens to look
# like a UUID resolves by id — the id wins.
_UUID_SHAPE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


# --- producers ----------------------------------------------------------------


@router.get("/producers")
def producers_index(request: Request, db: Session = Depends(get_db)):
    producers = list(
        db.scalars(select(Producer).where(Producer.merged_into.is_(None)).order_by(Producer.name))
    )
    return request.app.state.templates.TemplateResponse(
        request,
        "producers.html",
        {"user": get_current_user(request, db), "producers": producers},
    )


def _render_producer_form(
    request: Request,
    user,
    *,
    errors: dict[str, str] | None = None,
    name: str = "",
    kind: str = "",
    location: str = "",
    notes: str = "",
    return_to: str = "",
    duplicate: Producer | None = None,
    editing: Producer | None = None,
) -> Response:
    return request.app.state.templates.TemplateResponse(
        request,
        "producer_new.html",
        {
            "user": user,
            "errors": errors or {},
            "name": name,
            "kind": kind,
            "location": location,
            "notes": notes,
            "return_to": return_to,
            "duplicate": duplicate,
            "editing": editing,
            "kinds": PRODUCER_KINDS,
        },
    )


@router.get("/producers/new")
def producer_form(request: Request, db: Session = Depends(get_db), return_to: str = ""):
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse("/login?next=/producers/new", status_code=303)
    if return_to != _RETURN_TO_DRINK_FORM:
        return_to = ""
    return _render_producer_form(request, user, return_to=return_to)


@router.post("/producers/new")
def producer_create(
    request: Request,
    db: Session = Depends(get_db),
    name: str = Form(""),
    kind: str = Form(""),
    location: str = Form(""),
    notes: str = Form(""),
    return_to: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, csrf_binding(request)):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse("/login?next=/producers/new", status_code=303)
    if return_to != _RETURN_TO_DRINK_FORM:
        return_to = ""

    errors: dict[str, str] = {}
    if (error := validate_name(name)) is not None:
        errors["name"] = error
    if (error := validate_kind(kind)) is not None:
        errors["kind"] = error

    if errors:
        return _render_producer_form(
            request,
            user,
            errors=errors,
            name=name,
            kind=kind,
            location=location,
            notes=notes,
            return_to=return_to,
        )

    normalized = normalize_name(name)
    duplicate = find_duplicate_producer(db, normalized)
    if duplicate is not None:
        # Dedupe intent: one producer per normalized name — creation is
        # blocked, the existing row is offered instead.
        return _render_producer_form(
            request,
            user,
            name=name,
            kind=kind,
            location=location,
            notes=notes,
            return_to=return_to,
            duplicate=duplicate,
        )

    now = utcnow_iso()
    producer = Producer(
        id=new_id(),
        name=name.strip(),
        name_norm=normalized,
        kind=kind,
        location=location.strip() or None,
        notes=notes.strip() or None,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(producer)
    try:
        db.commit()
    except IntegrityError:
        # The check passed, but a concurrent create won the race and the
        # unique index refused ours (design.md §4): roll back and answer the
        # same duplicate prompt the check would have produced.
        db.rollback()
        duplicate = find_duplicate_producer(db, normalized)
        if duplicate is None:
            raise  # not a name collision — the generic handler logs it
        return _render_producer_form(
            request,
            user,
            name=name,
            kind=kind,
            location=location,
            notes=notes,
            return_to=return_to,
            duplicate=duplicate,
        )

    if return_to:
        return RedirectResponse(f"/drinks/new?producer_id={producer.id}", status_code=303)
    return RedirectResponse(f"/producers/{producer.id}", status_code=303)


@router.get("/producers/{producer_id}/edit")
def producer_edit_form(request: Request, producer_id: str, db: Session = Depends(get_db)):
    """The producer edit form, pre-filled with the row's values (flows.md: edit
    producer). A merged row is refused — it has been replaced, not edited."""
    if not is_valid_id(producer_id):
        raise HTTPException(status_code=404)
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(f"/login?next=/producers/{producer_id}/edit", status_code=303)
    producer = db.get(Producer, producer_id)
    if producer is None:
        raise HTTPException(status_code=404)
    if producer.merged_into is not None:
        raise HTTPException(status_code=409, detail="This producer was merged into another.")
    return _render_producer_form(
        request,
        user,
        editing=producer,
        name=producer.name,
        kind=producer.kind,
        location=producer.location or "",
        notes=producer.notes or "",
    )


@router.post("/producers/{producer_id}/edit")
def producer_edit(
    request: Request,
    producer_id: str,
    db: Session = Depends(get_db),
    name: str = Form(""),
    kind: str = Form(""),
    location: str = Form(""),
    notes: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, csrf_binding(request)):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")
    if not is_valid_id(producer_id):
        raise HTTPException(status_code=404)
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(f"/login?next=/producers/{producer_id}/edit", status_code=303)
    producer = db.get(Producer, producer_id)
    if producer is None:
        raise HTTPException(status_code=404)
    if producer.merged_into is not None:
        raise HTTPException(status_code=409, detail="This producer was merged into another.")

    errors: dict[str, str] = {}
    if (error := validate_name(name)) is not None:
        errors["name"] = error
    if (error := validate_kind(kind)) is not None:
        errors["kind"] = error
    preserved = {"name": name, "kind": kind, "location": location, "notes": notes}
    if errors:
        return _render_producer_form(
            request, user, editing=producer, errors=errors, **preserved
        )

    normalized = normalize_name(name)
    duplicate = find_duplicate_producer(db, normalized)
    if duplicate is not None and duplicate.id != producer.id:
        # The dedupe intent on a rename: one live producer per normalized name.
        # A different id is a genuine collision; this row itself is not (the
        # centralized routine, design.md §4).
        errors["name"] = "A producer with this name already exists."
        return _render_producer_form(
            request, user, editing=producer, errors=errors, **preserved
        )

    producer.name = name.strip()
    producer.name_norm = normalized
    producer.kind = kind
    producer.location = location.strip() or None
    producer.notes = notes.strip() or None
    producer.updated_at = utcnow_iso()
    try:
        db.commit()
    except IntegrityError:
        # The rename raced a concurrent create of the same name: the index
        # refused it (design.md §4). Roll back — the row keeps its old name —
        # and answer the same collision the check would have caught.
        db.rollback()
        duplicate = find_duplicate_producer(db, normalized)
        if duplicate is None or duplicate.id == producer.id:
            raise  # not a name collision — the generic handler logs it
        errors["name"] = "A producer with this name already exists."
        return _render_producer_form(
            request, user, editing=producer, errors=errors, **preserved
        )
    return RedirectResponse(f"/producers/{producer.id}", status_code=303)


@router.get("/producers/pick")
def producers_pick(request: Request, db: Session = Depends(get_db), q: str = ""):
    """Picker results for the drink form: the same search engine as
    /search, producers only, as JSON (flows.md: create drink). The picker
    merges the local and server rows itself (design.md §6 — local wins on
    id), so the endpoint answers rows, not markup."""
    results = search_catalog(db, q)
    return {
        "producers": [
            {"id": producer.id, "name": producer.name, "kind": producer.kind}
            for producer in results.producers[:PICK_LIMIT]
        ]
    }


@router.get("/tags/pick")
def tags_pick(request: Request, db: Session = Depends(get_db), q: str = ""):
    """Suggestion results for the drink form's tags field: existing tags
    whose names contain the query, as JSON (flows.md: create drink). The
    picker merges the local and server rows itself, so the endpoint answers
    rows, not markup."""
    return {
        "tags": [{"id": tag.id, "name": tag.name} for tag in search_tags(db, q)[:PICK_LIMIT]]
    }


@router.get("/tags")
def tags_index(request: Request, db: Session = Depends(get_db)):
    """The tags page: every tag with its count of live drinks, most-used
    first (flows.md: tags page). Public — tags are catalog metadata."""
    usage = func.count(Drink.id).label("usage")
    rows = db.execute(
        select(Tag, usage)
        .outerjoin(drink_tags, drink_tags.c.tag_id == Tag.id)
        .outerjoin(
            Drink,
            and_(
                Drink.id == drink_tags.c.drink_id,
                Drink.active == 1,
                Drink.merged_into.is_(None),
            ),
        )
        .group_by(Tag.id)
        .order_by(usage.desc(), Tag.name)
    )
    return request.app.state.templates.TemplateResponse(
        request,
        "tags.html",
        {"user": get_current_user(request, db), "tags": list(rows)},
    )


@router.get("/producers/{ref}")
def producer_detail(request: Request, ref: str, db: Session = Depends(get_db)):
    """The producer page, addressed by id or by name slug (design.md §5)."""
    if _UUID_SHAPE.fullmatch(ref):
        producer = db.get(Producer, ref)
    else:
        producer = find_live_producer_by_slug(db, ref.lower())
    if producer is None:
        raise HTTPException(status_code=404)
    drinks = list(
        db.scalars(
            select(Drink)
            .where(
                Drink.producer_id == producer.id,
                Drink.active == 1,
                Drink.merged_into.is_(None),
            )
            .order_by(Drink.name)
        )
    )
    checkin_count, avg = producer_checkin_stats(db, producer.id)
    return request.app.state.templates.TemplateResponse(
        request,
        "producer_detail.html",
        {
            "user": get_current_user(request, db),
            "producer": producer,
            "drinks": drinks,
            "checkin_count": checkin_count,
            "avg_display": f"{avg:g}" if avg is not None else None,
        },
    )


@router.get("/producers/{producer_slug}/{drink_slug}")
def producer_drink_detail(
    request: Request, producer_slug: str, drink_slug: str, db: Session = Depends(get_db)
):
    """A drink under its producer, by name slug — the same page as
    /drinks/{ref} (design.md §5). The slug names the producer too, so the
    drink must belong to it."""
    producer = find_live_producer_by_slug(db, producer_slug.lower())
    if producer is None:
        raise HTTPException(status_code=404)
    drink = db.scalar(
        select(Drink).where(
            Drink.producer_id == producer.id,
            func.replace(Drink.name_norm, " ", "-") == drink_slug.lower(),
            Drink.active == 1,
            Drink.merged_into.is_(None),
        )
    )
    if drink is None:
        raise HTTPException(status_code=404)
    return _render_drink_detail(request, db, drink, "")


# --- drinks -------------------------------------------------------------------


@router.get("/drinks")
def drinks_index(request: Request, db: Session = Depends(get_db), tag: str = ""):
    """The drinks index. `?tag=` narrows the list to drinks carrying the tag;
    a name that matches no tag shows the empty list, not the full one — the
    filter is honest about itself (design.md §5)."""
    tag = tag.strip()
    tag_norm = normalize_name(tag) if tag else ""
    tag_row = find_tag_by_norm(db, tag_norm) if tag_norm else None
    statement = (
        select(Drink)
        .where(Drink.active == 1, Drink.merged_into.is_(None))
        .options(selectinload(Drink.producer))
        .order_by(Drink.name)
    )
    if tag_norm and tag_row is None:
        drinks: list[Drink] = []
    else:
        if tag_row is not None:
            statement = statement.where(
                Drink.id.in_(
                    select(drink_tags.c.drink_id).where(drink_tags.c.tag_id == tag_row.id)
                )
            )
        drinks = list(db.scalars(statement))
    return request.app.state.templates.TemplateResponse(
        request,
        "drinks.html",
        {"user": get_current_user(request, db), "drinks": drinks, "tag": tag if tag_norm else ""},
    )


def _render_drink_form(
    request: Request,
    user,
    *,
    errors: dict[str, str] | None = None,
    name: str = "",
    producer_id: str = "",
    producer_name: str = "",
    category: str = "",
    style: str = "",
    abv: str = "",
    vintage: str = "",
    notes: str = "",
    tags: str = "",
    return_to: str = "",
    duplicate: Drink | None = None,
    editing: Drink | None = None,
) -> Response:
    return request.app.state.templates.TemplateResponse(
        request,
        "drink_new.html",
        {
            "user": user,
            "errors": errors or {},
            "name": name,
            "producer_id": producer_id,
            "producer_name": producer_name,
            "categories": CATEGORIES,
            "category": category,
            "style": style,
            "abv": abv,
            "vintage": vintage,
            "notes": notes,
            "tags": tags,
            "return_to": return_to,
            "duplicate": duplicate,
            "editing": editing,
        },
    )


@router.get("/drinks/new")
def drink_form(
    request: Request,
    db: Session = Depends(get_db),
    producer_id: str = "",
    name: str = "",
    return_to: str = "",
):
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse("/login?next=/drinks/new", status_code=303)
    if return_to != _RETURN_TO_CHECKIN_FORM:
        return_to = ""
    # The producer handoff names the producer by id; the form pre-fills its
    # name. A stale or tampered id is ignored: the form opens fresh rather
    # than erroring on a link the user didn't consciously follow.
    producer_name = ""
    if producer_id:
        producer = db.get(Producer, producer_id)
        if producer is not None and producer.merged_into is None:
            producer_name = producer.name
        else:
            producer_id = ""
    return _render_drink_form(
        request,
        user,
        producer_id=producer_id,
        producer_name=producer_name,
        name=name,
        return_to=return_to,
    )


@router.post("/drinks/new")
def drink_create(
    request: Request,
    db: Session = Depends(get_db),
    name: str = Form(""),
    producer_id: str = Form(""),
    producer_name: str = Form(""),
    category: str = Form(""),
    style: str = Form(""),
    abv: str = Form(""),
    vintage: str = Form(""),
    notes: str = Form(""),
    tags: str = Form(""),
    return_to: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, csrf_binding(request)):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse("/login?next=/drinks/new", status_code=303)
    if return_to != _RETURN_TO_CHECKIN_FORM:
        return_to = ""

    errors: dict[str, str] = {}
    if (error := validate_name(name)) is not None:
        errors["name"] = error
    if (error := validate_category(category)) is not None:
        errors["category"] = error

    producer = None
    if producer_id:
        # The picker (or a pre-filled link) names the producer directly; a
        # stale/merged id is an error, not a silent fallback.
        candidate = db.get(Producer, producer_id)
        if candidate is not None and candidate.merged_into is None:
            producer = candidate
        else:
            errors["producer"] = "That producer doesn't exist."
    elif producer_name.strip():
        # No-JS fallback: resolve the typed name. Producer names are deduped,
        # so a name matches at most one live producer — no ambiguity branch.
        producer = find_live_producer_by_name(db, normalize_name(producer_name))
        if producer is None:
            errors["producer"] = "No producer matches that name."
    else:
        errors["producer"] = "Producer is required."

    abv_value: float | None = None
    if abv.strip():
        try:
            abv_value = float(abv)
        except ValueError:
            errors["abv"] = "ABV must be a number."
        else:
            if (error := validate_abv(abv_value)) is not None:
                errors["abv"] = error

    vintage_value: int | None = None
    if vintage.strip():
        try:
            vintage_value = int(vintage)
        except ValueError:
            errors["vintage"] = "Vintage must be a whole number."
        else:
            if (error := validate_vintage(vintage_value)) is not None:
                errors["vintage"] = error

    preserved = {
        "name": name,
        "producer_id": producer_id,
        "producer_name": producer_name,
        "category": category,
        "style": style,
        "abv": abv,
        "vintage": vintage,
        "notes": notes,
        "tags": tags,
        "return_to": return_to,
    }
    if errors:
        return _render_drink_form(request, user, errors=errors, **preserved)

    normalized = normalize_name(name)
    duplicate = find_duplicate_drink(db, producer.id, normalized)
    if duplicate is not None:
        # Dedupe intent: one active drink per (producer, name_norm) —
        # creation is blocked, the existing row is offered instead.
        return _render_drink_form(request, user, duplicate=duplicate, **preserved)

    # Tags resolve only once the drink itself is settled: a rejected drink
    # creates no tags. Suggest-and-allow-new: a typed name that matches
    # nothing becomes a new tag, deduped case-insensitively.
    tag_rows = resolve_tags(db, clean_tag_names(tags.split(",")), user.id)

    now = utcnow_iso()
    drink = Drink(
        id=new_id(),
        name=name.strip(),
        name_norm=normalized,
        producer_id=producer.id,
        category=category,
        style=style.strip() or None,
        abv=abv_value,
        vintage=vintage_value,
        notes=notes.strip() or None,
        created_by=user.id,
        created_at=now,
        updated_at=now,
    )
    drink.tags = tag_rows
    db.add(drink)
    try:
        db.commit()
    except IntegrityError:
        # The check passed, but a concurrent create won the race and the
        # unique index refused ours (design.md §4): roll back and answer the
        # same duplicate prompt the check would have produced.
        db.rollback()
        duplicate = find_duplicate_drink(db, producer.id, normalized)
        if duplicate is None:
            raise  # not a name collision — the generic handler logs it
        return _render_drink_form(request, user, duplicate=duplicate, **preserved)
    if return_to:
        # The check-in handoff: back to the check-in form with the drink
        # filled in (flows.md: check-in — "create this drink").
        return RedirectResponse(f"{return_to}?drink_id={drink.id}", status_code=303)
    return RedirectResponse(f"/drinks/{drink.id}", status_code=303)


@router.get("/drinks/{drink_id}/edit")
def drink_edit_form(request: Request, drink_id: str, db: Session = Depends(get_db)):
    """The drink edit form, pre-filled with the row's values (flows.md: edit
    drink). The producer is editable — the form carries it, pre-filled with
    the row's. A merged row is refused — it has been replaced, not edited."""
    if not is_valid_id(drink_id):
        raise HTTPException(status_code=404)
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(f"/login?next=/drinks/{drink_id}/edit", status_code=303)
    drink = db.get(Drink, drink_id)
    if drink is None:
        raise HTTPException(status_code=404)
    if drink.merged_into is not None:
        raise HTTPException(status_code=409, detail="This drink was merged into another.")
    producer = db.get(Producer, drink.producer_id)
    return _render_drink_form(
        request,
        user,
        editing=drink,
        name=drink.name,
        producer_id=drink.producer_id,
        producer_name=producer.name if producer is not None else "",
        category=drink.category,
        style=drink.style or "",
        abv="" if drink.abv is None else f"{drink.abv:g}",
        vintage="" if drink.vintage is None else str(drink.vintage),
        notes=drink.notes or "",
        tags=", ".join(tag.name for tag in drink.tags),
    )


@router.post("/drinks/{drink_id}/edit")
def drink_edit(
    request: Request,
    drink_id: str,
    db: Session = Depends(get_db),
    name: str = Form(""),
    producer_id: str = Form(""),
    producer_name: str = Form(""),
    category: str = Form(""),
    style: str = Form(""),
    abv: str = Form(""),
    vintage: str = Form(""),
    notes: str = Form(""),
    tags: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, csrf_binding(request)):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")
    if not is_valid_id(drink_id):
        raise HTTPException(status_code=404)
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(f"/login?next=/drinks/{drink_id}/edit", status_code=303)
    drink = db.get(Drink, drink_id)
    if drink is None:
        raise HTTPException(status_code=404)
    if drink.merged_into is not None:
        raise HTTPException(status_code=409, detail="This drink was merged into another.")

    errors: dict[str, str] = {}
    if (error := validate_name(name)) is not None:
        errors["name"] = error
    if (error := validate_category(category)) is not None:
        errors["category"] = error

    # The producer is editable: the picker (or a pre-filled link) names it by
    # id; the no-JS fallback resolves the typed name. A stale or merged id is
    # an error, not a silent fallback — the same resolution the creation form
    # runs (flows.md: edit drink).
    producer = None
    if producer_id:
        candidate = db.get(Producer, producer_id)
        if candidate is not None and candidate.merged_into is None:
            producer = candidate
        else:
            errors["producer"] = "That producer doesn't exist."
    elif producer_name.strip():
        producer = find_live_producer_by_name(db, normalize_name(producer_name))
        if producer is None:
            errors["producer"] = "No producer matches that name."
    else:
        errors["producer"] = "Producer is required."

    abv_value: float | None = None
    if abv.strip():
        try:
            abv_value = float(abv)
        except ValueError:
            errors["abv"] = "ABV must be a number."
        else:
            if (error := validate_abv(abv_value)) is not None:
                errors["abv"] = error

    vintage_value: int | None = None
    if vintage.strip():
        try:
            vintage_value = int(vintage)
        except ValueError:
            errors["vintage"] = "Vintage must be a whole number."
        else:
            if (error := validate_vintage(vintage_value)) is not None:
                errors["vintage"] = error

    preserved = {
        "name": name,
        "producer_id": producer_id,
        "producer_name": producer_name,
        "category": category,
        "style": style,
        "abv": abv,
        "vintage": vintage,
        "notes": notes,
        "tags": tags,
    }
    if errors:
        return _render_drink_form(request, user, editing=drink, errors=errors, **preserved)

    normalized = normalize_name(name)
    # The dedupe intent, scoped to the target producer: one active drink per
    # (producer, name_norm). Moving the drink re-runs it against the producer
    # it is moving to (the centralized routine, design.md §4).
    duplicate = find_duplicate_drink(db, producer.id, normalized)
    if duplicate is not None and duplicate.id != drink.id:
        # A different id is a genuine collision; this row itself is not.
        errors["name"] = "A drink with this name already exists for this producer."
        return _render_drink_form(request, user, editing=drink, errors=errors, **preserved)

    # Tags resolve before the edit is applied: a raced tag name rolls back
    # cleanly here (resolve_tags retries), where a rollback after the edit
    # would discard the pending rename too.
    tag_rows = resolve_tags(db, clean_tag_names(tags.split(",")), user.id)

    try:
        drink.producer_id = producer.id
        drink.name = name.strip()
        drink.name_norm = normalized
        drink.category = category
        drink.style = style.strip() or None
        drink.abv = abv_value
        drink.vintage = vintage_value
        drink.notes = notes.strip() or None
        drink.tags = tag_rows
        drink.updated_at = utcnow_iso()
        db.commit()
    except IntegrityError:
        # The edit raced a concurrent create of the same (producer, name): the
        # index refused it (design.md §4). Roll back — the row keeps its old
        # values — and answer the same collision the check would have caught.
        # (The whole edit is inside the try: the tags assignment flushes too,
        # so the collision can surface before the commit.)
        db.rollback()
        duplicate = find_duplicate_drink(db, producer.id, normalized)
        if duplicate is None or duplicate.id == drink.id:
            raise  # not a name collision — the generic handler logs it
        errors["name"] = "A drink with this name already exists for this producer."
        return _render_drink_form(request, user, editing=drink, errors=errors, **preserved)
    return RedirectResponse(f"/drinks/{drink.id}", status_code=303)


def _render_drink_detail(request: Request, db: Session, drink: Drink, page: str) -> Response:
    user = get_current_user(request, db)
    checkin_count, avg = drink_checkin_stats(db, drink.id)

    entries: list[dict] = []
    next_page: int | None = None
    if user is not None:
        # The check-in list is login-gated; the stats above are public
        # (flows.md: drink detail — permission variant). Tombstoned
        # check-ins are hidden from lists.
        page_number = parse_page(page)
        rows = list(
            db.scalars(
                select(Checkin)
                .where(Checkin.drink_id == drink.id, Checkin.deleted == 0)
                .order_by(Checkin.created_at.desc(), Checkin.id.desc())
                .limit(PAGE_SIZE + 1)
                .offset((page_number - 1) * PAGE_SIZE)
            )
        )
        has_more = len(rows) > PAGE_SIZE
        entries = checkin_entries(db, rows[:PAGE_SIZE])
        next_page = page_number + 1 if has_more else None

    return request.app.state.templates.TemplateResponse(
        request,
        "drink_detail.html",
        {
            "user": user,
            "drink": drink,
            "producer": db.get(Producer, drink.producer_id),
            "checkin_count": checkin_count,
            "avg_display": f"{avg:g}" if avg is not None else None,
            "entries": entries,
            "show_drink": False,
            "next_page": next_page,
        },
    )


@router.get("/drinks/{ref}")
def drink_detail(request: Request, ref: str, db: Session = Depends(get_db), page: str = ""):
    """The drink page, addressed by id or by name slug (design.md §5)."""
    if _UUID_SHAPE.fullmatch(ref):
        drink = db.get(Drink, ref)
    else:
        slug = ref.lower()
        matches = find_live_drink_by_slug(db, slug)
        if len(matches) > 1:
            # Ambiguous slug: two producers share the drink name. The
            # search surface is where the user picks one. The slug's
            # hyphens stand for the name's spaces, so search gets the
            # name back apart (the LIKE fallback would otherwise strip
            # the hyphens into one word).
            return RedirectResponse(f"/search?q={quote(slug.replace('-', ' '))}", status_code=302)
        drink = matches[0] if matches else None
    if drink is None:
        raise HTTPException(status_code=404)
    return _render_drink_detail(request, db, drink, page)
