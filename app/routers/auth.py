"""Auth routes. This slice: signup with auto-login. Login/logout land in a
later M1 slice."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import (
    create_session,
    get_current_user,
    hash_password,
    issue_csrf_token,
    set_session_cookie,
    verify_csrf_token,
)
from app.users import (
    normalize_username,
    username_taken,
    validate_display_name,
    validate_password,
    validate_username,
)
from app.util import new_id, utcnow_iso

router = APIRouter()


def _render_signup(
    request: Request,
    *,
    errors: dict[str, str] | None = None,
    username: str = "",
    display_name: str = "",
) -> Response:
    return request.app.state.templates.TemplateResponse(
        request,
        "signup.html",
        {
            "csrf_token": issue_csrf_token(),
            "errors": errors or {},
            "username": username,
            "display_name": display_name,
        },
    )


@router.get("/signup")
def signup_form(request: Request, db: Session = Depends(get_db)):
    settings = request.app.state.settings
    if get_current_user(request, db) is not None:
        return RedirectResponse("/", status_code=303)
    if not settings.signup_open:
        return request.app.state.templates.TemplateResponse(
            request, "signup_closed.html", status_code=200
        )
    return _render_signup(request)


@router.post("/signup")
def signup_submit(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Form(""),
    password: str = Form(""),
    display_name: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    settings = request.app.state.settings
    if get_current_user(request, db) is not None:
        return RedirectResponse("/", status_code=303)
    if not settings.signup_open:
        return request.app.state.templates.TemplateResponse(
            request, "signup_closed.html", status_code=403
        )

    errors: dict[str, str] = {}
    if (error := validate_username(username)) is not None:
        errors["username"] = error
    if (error := validate_password(password)) is not None:
        errors["password"] = error
    if (error := validate_display_name(display_name)) is not None:
        errors["display_name"] = error

    normalized = normalize_username(username)
    if "username" not in errors and username_taken(db, normalized):
        errors["username"] = "That username is taken."

    if errors:
        return _render_signup(request, errors=errors, username=username, display_name=display_name)

    user = User(
        id=new_id(),
        username=normalized,
        password_hash=hash_password(password),
        display_name=display_name.strip() or None,
        is_admin=0,  # the first signup is NOT an admin (flows.md: signup)
        created_at=utcnow_iso(),
    )
    db.add(user)
    session = create_session(db, user.id)
    try:
        db.commit()
    except IntegrityError:
        # Lost a uniqueness race against a concurrent signup.
        db.rollback()
        return _render_signup(
            request,
            errors={"username": "That username is taken."},
            username=username,
            display_name=display_name,
        )

    response = RedirectResponse("/", status_code=303)
    set_session_cookie(response, session.id, secure=settings.secure_cookies)
    return response
