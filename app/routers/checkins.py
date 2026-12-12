"""Check-in routes (M1): the check-in form, its drink picker, the check-in
detail page, soft delete, and photo uploads (flows.md: check-in / check-in
detail / photo lifecycle).

The form works with JS disabled: the drink field is a plain text input that
the server resolves to a unique drink; JS layers the picker on top. Photos
ride along as multipart uploads — the form still posts without JS.
"""

import logging
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog import normalize_name
from app.checkins import (
    find_drinks_by_name,
    rating_to_stored,
    validate_rating,
)
from app.db import get_db
from app.models import Checkin, Drink, Photo, User
from app.photos import PhotoError, ProcessedPhoto, process_photo
from app.search import search_catalog
from app.security import get_current_user, verify_csrf_token
from app.util import format_timestamp, new_id, utcnow_iso

logger = logging.getLogger(__name__)

router = APIRouter()

# The drink form can hand off to the check-in form (flows.md: create drink —
# "create this drink", then back here with the drink filled in). Anything
# else is ignored (no open-redirect surface).
_RETURN_TO_CHECKIN_FORM = "/checkins/new"

# The picker shows a shortlist, not the full search page (which caps at
# search.RESULT_LIMIT).
PICK_LIMIT = 10


def _render_checkin_form(
    request: Request,
    user,
    *,
    drink: Drink | None = None,
    drink_name: str = "",
    rating: str = "",
    note: str = "",
    venue: str = "",
    errors: dict[str, str] | None = None,
    create_drink_url: str | None = None,
) -> Response:
    return request.app.state.templates.TemplateResponse(
        request,
        "checkin_new.html",
        {
            "user": user,
            "drink": drink,
            "drink_id": drink.id if drink is not None else "",
            "drink_name": drink.name if drink is not None else drink_name,
            "rating": rating,
            "note": note,
            "venue": venue,
            "errors": errors or {},
            "create_drink_url": create_drink_url,
        },
    )


def _create_drink_url(drink_name: str) -> str:
    """The 'create this drink' handoff: the drink form pre-filled with the
    typed name, returning here with the drink filled in."""
    return f"/drinks/new?name={quote(drink_name.strip())}&return_to=/checkins/new"


@router.get("/checkins/new")
def checkin_form(request: Request, db: Session = Depends(get_db), drink_id: str = ""):
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse("/login?next=/checkins/new", status_code=303)
    # A stale or tampered drink_id is ignored: the form opens fresh rather
    # than erroring on a link the user didn't consciously follow.
    drink = db.get(Drink, drink_id) if drink_id else None
    if drink is not None and (drink.active != 1 or drink.merged_into is not None):
        drink = None
    return _render_checkin_form(request, user, drink=drink)


@router.get("/checkins/pick")
def checkin_pick(request: Request, db: Session = Depends(get_db), q: str = ""):
    """Picker results for the check-in form: the same search engine as
    /search (flows.md: search — surface 2), drinks only, as a fragment."""
    results = search_catalog(db, q)
    create_url = None
    if results.queried and not results.drinks:
        create_url = _create_drink_url(q)
    return request.app.state.templates.TemplateResponse(
        request,
        "partials/checkin_pick_partial.html",
        {"drinks": results.drinks[:PICK_LIMIT], "create_url": create_url},
    )


@router.post("/checkins/new")
async def checkin_create(
    request: Request,
    db: Session = Depends(get_db),
    drink_id: str = Form(""),
    drink_name: str = Form(""),
    rating: str = Form(""),
    note: str = Form(""),
    venue: str = Form(""),
    photos: list[UploadFile] = File(default=[]),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse("/login?next=/checkins/new", status_code=303)

    errors: dict[str, str] = {}
    drink: Drink | None = None
    create_drink_url: str | None = None

    if drink_id:
        # The picker (or a pre-filled link) names the drink directly; a
        # stale/merged id is an error, not a silent fallback.
        candidate = db.get(Drink, drink_id)
        if candidate is not None and candidate.active == 1 and candidate.merged_into is None:
            drink = candidate
        else:
            errors["drink"] = "That drink doesn't exist."
    elif drink_name.strip():
        # No-JS fallback: resolve the typed name to a unique drink.
        matches = find_drinks_by_name(db, normalize_name(drink_name))
        if len(matches) == 1:
            drink = matches[0]
        elif not matches:
            errors["drink"] = "No drink matches that name."
            create_drink_url = _create_drink_url(drink_name)
        else:
            errors["drink"] = "Multiple drinks match that name."
    else:
        errors["drink"] = "Drink is required."

    rating_value: int | None = None
    if rating.strip():
        try:
            rating_float = float(rating)
        except ValueError:
            errors["rating"] = "Rating must be a number."
        else:
            if (error := validate_rating(rating_float)) is not None:
                errors["rating"] = error
            else:
                rating_value = rating_to_stored(rating_float)

    # Photos are validated and processed before the check-in exists: a
    # rejected upload preserves the form with no check-in created. (A
    # degenerate empty part never reaches here — FastAPI rejects it — and
    # browsers omit a file input with nothing picked anyway.)
    processed_photos: list[ProcessedPhoto] = []
    for photo in photos:
        if "photos" not in errors:
            try:
                processed_photos.append(process_photo(await photo.read()))
            except PhotoError as exc:
                errors["photos"] = str(exc)

    if errors:
        return _render_checkin_form(
            request,
            user,
            drink_name=drink_name,
            rating=rating,
            note=note,
            venue=venue,
            errors=errors,
            create_drink_url=create_drink_url,
        )

    checkin = Checkin(
        id=new_id(),
        user_id=user.id,
        drink_id=drink.id,
        rating=rating_value,
        note=note.strip() or None,
        venue=venue.strip() or None,
        created_at=utcnow_iso(),
        logged_at=utcnow_iso(),
        deleted=0,
    )
    db.add(checkin)
    db.commit()

    # Only the transcoded JPEG + thumbnail are kept; the original is
    # discarded (design.md §2). Paths are volume-relative (design.md §4).
    photos_dir = request.app.state.photos_dir
    for processed in processed_photos:
        photo_id = new_id()
        directory = photos_dir / checkin.id
        directory.mkdir(parents=True, exist_ok=True)
        image_path = directory / f"{photo_id}.jpg"
        image_path.write_bytes(processed.image_bytes)
        thumb_path = directory / f"{photo_id}_thumb.jpg"
        thumb_path.write_bytes(processed.thumb_bytes)
        db.add(
            Photo(
                id=photo_id,
                checkin_id=checkin.id,
                path=f"photos/{checkin.id}/{photo_id}.jpg",
                thumb_path=f"photos/{checkin.id}/{photo_id}_thumb.jpg",
                width=processed.width,
                height=processed.height,
                created_at=utcnow_iso(),
            )
        )
    db.commit()

    # flows.md: return to the timeline with the new check-in at the top.
    return RedirectResponse("/", status_code=303)


@router.get("/checkins/{checkin_id}")
def checkin_detail(request: Request, checkin_id: str, db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(f"/login?next=/checkins/{checkin_id}", status_code=303)
    checkin = db.get(Checkin, checkin_id)
    if checkin is None:
        raise HTTPException(status_code=404)
    # The user id can dangle on purpose (account deletion keeps check-ins);
    # a missing row renders as the "deleted user" placeholder (flows.md).
    photos = list(
        db.scalars(
            select(Photo).where(Photo.checkin_id == checkin.id).order_by(Photo.created_at, Photo.id)
        )
    )
    return request.app.state.templates.TemplateResponse(
        request,
        "checkin_detail.html",
        {
            "user": user,
            "checkin": checkin,
            "drink": db.get(Drink, checkin.drink_id),
            "checkin_user": db.get(User, checkin.user_id),
            "is_owner": user.id == checkin.user_id,
            "when": format_timestamp(checkin.created_at),
            "photos": photos,
        },
    )


@router.post("/checkins/{checkin_id}/delete")
def checkin_delete(
    request: Request,
    checkin_id: str,
    db: Session = Depends(get_db),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(f"/login?next=/checkins/{checkin_id}", status_code=303)
    checkin = db.get(Checkin, checkin_id)
    if checkin is None:
        raise HTTPException(status_code=404)
    if checkin.user_id != user.id:
        # The action is hidden from non-owners; this rejects a forged POST
        # (flows.md: error & edge states).
        raise HTTPException(status_code=403, detail="You can only delete your own check-ins.")

    # Soft delete: rows are never hard-deleted or edited (design.md §4).
    checkin.deleted = 1
    # Photo files and rows are removed immediately — the content is
    # genuinely gone, matching the privacy stance (flows.md: photo
    # lifecycle). Rows commit first; file removal is best effort. The
    # paths are captured before the rows go away: a deleted instance can
    # no longer be loaded.
    photo_rows = list(db.scalars(select(Photo).where(Photo.checkin_id == checkin.id)))
    photo_paths = [(photo.path, photo.thumb_path) for photo in photo_rows]
    for photo in photo_rows:
        db.delete(photo)
    db.commit()
    photos_dir = request.app.state.photos_dir
    for path, thumb_path in photo_paths:
        for relative in (path, thumb_path):
            try:
                (photos_dir.parent / relative).unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove photo file %s", relative)
    return RedirectResponse(f"/checkins/{checkin_id}", status_code=303)


@router.get("/photos/{checkin_id}/{photo_file}")
def serve_photo(request: Request, checkin_id: str, photo_file: str):
    """Serve a stored photo or thumbnail. IDs are unguessable (UUIDv7) and
    the pages embedding photos are login-gated, so the files need no session
    check of their own. The resolve + containment check keeps traversal out;
    deleted check-ins have no files left to serve."""
    photos_dir = request.app.state.photos_dir.resolve()
    candidate = (photos_dir / checkin_id / photo_file).resolve()
    if not candidate.is_relative_to(photos_dir) or not candidate.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(candidate)
