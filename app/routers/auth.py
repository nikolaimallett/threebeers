"""Auth routes: signup, login, logout (M1)."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import (
    SESSION_COOKIE_NAME,
    anonymous_csrf_binding,
    create_session,
    csrf_binding,
    destroy_session,
    get_current_user,
    hash_password,
    login_throttle,
    set_anonymous_csrf_cookie,
    set_session_cookie,
    verify_csrf_token,
    verify_password,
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

# Verified against when no user matches, so response time does not reveal
# which usernames exist (flows.md: never reveal which was wrong).
_DUMMY_HASH = hash_password("timing-equalizer-not-a-real-password")

_INVALID_CREDENTIALS = "Invalid username or password."
# The throttle's answer (security.py: login throttling). It names the misses,
# not the account: every username — existing or not — misses alike, so the
# message reveals nothing about which usernames exist.
_TOO_MANY_ATTEMPTS = "Too many attempts. Try again later."


def _safe_next(raw: str | None) -> str:
    """Bounce-back targets must be single-slash relative paths; absolute URLs,
    protocol-relative hosts, and targets carrying whitespace or control
    characters are rejected (open-redirect protection). The last one matters
    because browsers strip TAB/LF/CR when parsing redirect URLs, so a target
    like "/<TAB>/evil.example" would resolve to protocol-relative
    "//evil.example" despite passing a naive prefix check."""
    if not raw or not raw.startswith("/"):
        return "/"
    if raw.startswith(("//", "/\\")):
        return "/"
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return "/"
    return raw


def _render_signup(
    request: Request,
    *,
    errors: dict[str, str] | None = None,
    username: str = "",
    display_name: str = "",
) -> Response:
    # The CSRF token comes from the `csrf_token()` template global (main.py).
    return request.app.state.templates.TemplateResponse(
        request,
        "signup.html",
        {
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
    # The form's token is bound to this visitor's anonymous binding — the
    # cookie is handed over with the rendered form.
    binding, hand_out = anonymous_csrf_binding(request)
    response = _render_signup(request)
    if hand_out:
        set_anonymous_csrf_cookie(response, binding, secure=settings.secure_cookies)
    return response


@router.post("/signup")
def signup_submit(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Form(""),
    password: str = Form(""),
    display_name: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, csrf_binding(request)):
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
        # The first signup is NOT an admin — unless it is the
        # THREEBEERS_ADMIN_USER bootstrap name (design.md §7).
        is_admin=1 if normalized == settings.admin_user else 0,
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


@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    if get_current_user(request, db) is not None:
        return RedirectResponse("/", status_code=303)
    # The form's token is bound to this visitor's anonymous binding — the
    # cookie is handed over with the rendered form.
    binding, hand_out = anonymous_csrf_binding(request)
    response = request.app.state.templates.TemplateResponse(
        request,
        "login.html",
        {"next": _safe_next(request.query_params.get("next"))},
    )
    if hand_out:
        set_anonymous_csrf_cookie(
            response, binding, secure=request.app.state.settings.secure_cookies
        )
    return response


@router.post("/login")
def login_submit(
    request: Request,
    db: Session = Depends(get_db),
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, csrf_binding(request)):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    settings = request.app.state.settings
    if get_current_user(request, db) is not None:
        return RedirectResponse("/", status_code=303)

    target = _safe_next(next)
    normalized = normalize_username(username)

    # The throttle answers before any password work: a blocked username waits
    # out the window whether or not the password is right.
    if normalized and login_throttle.blocked(normalized):
        return request.app.state.templates.TemplateResponse(
            request,
            "login.html",
            {"next": target, "username": username, "error": _TOO_MANY_ATTEMPTS},
        )

    user = db.scalar(select(User).where(User.username == normalized)) if normalized else None
    if user is None:
        verify_password(password, _DUMMY_HASH)  # equalize timing
        authenticated = False
    else:
        authenticated = verify_password(password, user.password_hash)

    if not authenticated:
        if normalized:
            login_throttle.record_failure(normalized)
        return request.app.state.templates.TemplateResponse(
            request,
            "login.html",
            {"next": target, "username": username, "error": _INVALID_CREDENTIALS},
        )

    # A success clears the counter (the username is necessarily non-empty:
    # the row was found by it).
    login_throttle.reset(normalized)

    # Session-fixation protection: destroy any old session, issue a fresh one.
    old_session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if old_session_id is not None:
        destroy_session(db, old_session_id)
    session = create_session(db, user.id)
    db.commit()

    response = RedirectResponse(target, status_code=303)
    set_session_cookie(response, session.id, secure=settings.secure_cookies)
    return response


@router.post("/logout")
def logout_submit(request: Request, db: Session = Depends(get_db), csrf_token: str = Form("")):
    if not verify_csrf_token(csrf_token, csrf_binding(request)):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    session_id = request.cookies.get(SESSION_COOKIE_NAME)
    if session_id is not None:
        destroy_session(db, session_id)

    # A logout with no valid session is a harmless redirect, not an error.
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return response
