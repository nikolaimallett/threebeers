"""Check-in routes (M1): the check-in form, its drink picker and venue
suggestions, the check-in detail page, and soft delete (flows.md: check-in /
check-in detail).

The form works with JS disabled: the drink field is a plain text input that
the server resolves to a unique drink; JS layers the picker on top.
"""

from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    Form,
    HTTPException,
    Request,
    Response,
)
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.catalog import normalize_name
from app.checkins import (
    find_drinks_by_name,
    rating_to_stored,
    soft_delete_checkin,
    validate_rating,
    venue_suggestions,
)
from app.db import get_db
from app.models import Checkin, Drink, User
from app.search import search_catalog
from app.security import csrf_binding, get_current_user, verify_csrf_token
from app.util import format_timestamp, is_valid_id, new_id, utcnow_iso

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
    /search (flows.md: search — surface 2), drinks only, as JSON. The picker
    merges the local and server rows itself (design.md §6 — local wins on
    id), so the endpoint answers rows, not markup."""
    results = search_catalog(db, q)
    create_url = None
    if results.queried and not results.drinks:
        create_url = _create_drink_url(q)
    return {
        "drinks": [
            {
                "id": drink.id,
                "name": drink.name,
                "producer_name": drink.producer_name,
                "category": drink.category,
            }
            for drink in results.drinks[:PICK_LIMIT]
        ],
        "create_url": create_url,
    }


@router.get("/checkins/venues")
def checkin_venues(request: Request, db: Session = Depends(get_db), q: str = ""):
    """Venue suggestions for the check-in form: the requester's own past
    venues, most recently used first (flows.md: check-in). Check-ins are
    self-only, so the list never carries another user's venues. The endpoint
    answers JSON, so it answers JSON errors too — the page-based error
    renderer would hand an anonymous caller's fetch an HTML page."""
    user = get_current_user(request, db)
    if user is None:
        return JSONResponse(
            {"detail": "Log in to use the venue suggestions."}, status_code=401
        )
    return {"venues": venue_suggestions(db, user.id, q)}


@router.post("/checkins/new")
def checkin_create(
    request: Request,
    db: Session = Depends(get_db),
    drink_id: str = Form(""),
    drink_name: str = Form(""),
    rating: str = Form(""),
    note: str = Form(""),
    venue: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, csrf_binding(request)):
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

    # flows.md: return to the timeline with the new check-in at the top.
    return RedirectResponse("/", status_code=303)


@router.get("/checkins/{checkin_id}")
def checkin_detail(request: Request, checkin_id: str, db: Session = Depends(get_db)):
    if not is_valid_id(checkin_id):
        raise HTTPException(status_code=404)
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(f"/login?next=/checkins/{checkin_id}", status_code=303)
    checkin = db.get(Checkin, checkin_id)
    if checkin is None:
        raise HTTPException(status_code=404)
    # The user id can dangle on purpose (account deletion keeps check-ins);
    # a missing row renders as the "deleted user" placeholder (flows.md).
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
        },
    )


@router.post("/checkins/{checkin_id}/delete")
def checkin_delete(
    request: Request,
    checkin_id: str,
    db: Session = Depends(get_db),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, csrf_binding(request)):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")
    if not is_valid_id(checkin_id):
        raise HTTPException(status_code=404)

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
    soft_delete_checkin(db, checkin)
    return RedirectResponse(f"/checkins/{checkin_id}", status_code=303)
