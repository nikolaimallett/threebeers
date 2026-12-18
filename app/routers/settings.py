"""Account settings routes (M1): display name + password change."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.db import get_db
from app.security import (
    SESSION_COOKIE_NAME,
    destroy_other_sessions,
    get_current_user,
    hash_password,
    verify_csrf_token,
    verify_password,
)
from app.users import validate_display_name, validate_password

router = APIRouter()

_LOGIN_REDIRECT = "/login?next=/settings"

_SAVED_MESSAGES = {
    "profile": "Display name updated.",
    "password": "Password changed.",
}


@router.get("/settings")
def settings_page(request: Request, db: Session = Depends(get_db), saved: str = ""):
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(_LOGIN_REDIRECT, status_code=303)
    return request.app.state.templates.TemplateResponse(
        request,
        "settings.html",
        {
            "user": user,
            "banner": _SAVED_MESSAGES.get(saved),
            "errors": {},
            "display_name": user.display_name or "",
        },
    )


@router.post("/settings/profile")
def update_profile(
    request: Request,
    db: Session = Depends(get_db),
    display_name: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, request.cookies.get(SESSION_COOKIE_NAME, "")):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(_LOGIN_REDIRECT, status_code=303)

    error = validate_display_name(display_name)
    if error is not None:
        return request.app.state.templates.TemplateResponse(
            request,
            "settings.html",
            {
                "user": user,
                "errors": {"display_name": error},
                "display_name": display_name,
            },
        )

    user.display_name = display_name.strip() or None
    db.commit()
    return RedirectResponse("/settings?saved=profile", status_code=303)


@router.post("/settings/password")
def change_password(
    request: Request,
    db: Session = Depends(get_db),
    current_password: str = Form(""),
    new_password: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, request.cookies.get(SESSION_COOKIE_NAME, "")):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(_LOGIN_REDIRECT, status_code=303)

    errors: dict[str, str] = {}
    if not verify_password(current_password, user.password_hash):
        errors["current_password"] = "Current password is incorrect."
    if (error := validate_password(new_password)) is not None:
        errors["new_password"] = error

    if errors:
        return request.app.state.templates.TemplateResponse(
            request,
            "settings.html",
            {"user": user, "errors": errors, "display_name": user.display_name or ""},
        )

    # One transaction: the new hash + deleting the user's other sessions.
    user.password_hash = hash_password(new_password)
    destroy_other_sessions(db, user.id, keep_session_id=request.cookies.get(SESSION_COOKIE_NAME))
    db.commit()
    return RedirectResponse("/settings?saved=password", status_code=303)
