"""Admin area routes (M1): user list, promote, password reset, deletion."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import User
from app.security import (
    SESSION_COOKIE_NAME,
    destroy_other_sessions,
    get_current_user,
    hash_password,
    verify_csrf_token,
)
from app.users import validate_password

router = APIRouter()

_LOGIN_REDIRECT = "/login?next=/admin"

_SAVED_MESSAGES = {
    "password": "Password reset.",
    "promote": "User is now an admin.",
    "delete": "Account deleted.",
}


def _admin_or_403(request: Request, db: Session) -> User | None:
    """The shared gate: returns the logged-in admin, 403s a logged-in
    non-admin, and returns None when logged out (the caller redirects)."""
    user = get_current_user(request, db)
    if user is not None and not user.is_admin:
        raise HTTPException(status_code=403)
    return user


def _get_user_or_404(db: Session, user_id: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404)
    return user


def _render_admin(
    request: Request,
    db: Session,
    admin: User,
    *,
    banner: str | None = None,
    errors: dict[str, str] | None = None,
) -> Response:
    users = db.scalars(select(User).order_by(User.created_at)).all()
    return request.app.state.templates.TemplateResponse(
        request,
        "admin.html",
        {"user": admin, "users": users, "banner": banner, "errors": errors or {}},
    )


@router.get("/admin")
def admin_page(request: Request, db: Session = Depends(get_db), saved: str = ""):
    admin = _admin_or_403(request, db)
    if admin is None:
        return RedirectResponse(_LOGIN_REDIRECT, status_code=303)
    return _render_admin(request, db, admin, banner=_SAVED_MESSAGES.get(saved))


@router.post("/admin/users/{user_id}/promote")
def promote_user(
    request: Request, user_id: str, db: Session = Depends(get_db), csrf_token: str = Form("")
):
    if not verify_csrf_token(csrf_token, request.cookies.get(SESSION_COOKIE_NAME, "")):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    admin = _admin_or_403(request, db)
    if admin is None:
        return RedirectResponse(_LOGIN_REDIRECT, status_code=303)

    target = _get_user_or_404(db, user_id)
    target.is_admin = 1  # idempotent; there is no demote in v1
    db.commit()
    return RedirectResponse("/admin?saved=promote", status_code=303)


@router.post("/admin/users/{user_id}/password")
def reset_password(
    request: Request,
    user_id: str,
    db: Session = Depends(get_db),
    new_password: str = Form(""),
    csrf_token: str = Form(""),
):
    if not verify_csrf_token(csrf_token, request.cookies.get(SESSION_COOKIE_NAME, "")):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    admin = _admin_or_403(request, db)
    if admin is None:
        return RedirectResponse(_LOGIN_REDIRECT, status_code=303)

    target = _get_user_or_404(db, user_id)
    error = validate_password(new_password)
    if error is not None:
        return _render_admin(request, db, admin, errors={"password": error})

    # One transaction: the new hash + killing the target's sessions — they
    # log in again (recorded decision; flows.md: admin area).
    target.password_hash = hash_password(new_password)
    destroy_other_sessions(db, target.id, keep_session_id=None)
    db.commit()
    return RedirectResponse("/admin?saved=password", status_code=303)


@router.get("/admin/users/{user_id}/delete")
def delete_confirm(request: Request, user_id: str, db: Session = Depends(get_db)):
    admin = _admin_or_403(request, db)
    if admin is None:
        return RedirectResponse(_LOGIN_REDIRECT, status_code=303)
    target = _get_user_or_404(db, user_id)
    return request.app.state.templates.TemplateResponse(
        request,
        "admin_confirm_delete.html",
        {"user": admin, "target": target},
    )


@router.post("/admin/users/{user_id}/delete")
def delete_user(
    request: Request, user_id: str, db: Session = Depends(get_db), csrf_token: str = Form("")
):
    if not verify_csrf_token(csrf_token, request.cookies.get(SESSION_COOKIE_NAME, "")):
        raise HTTPException(status_code=400, detail="CSRF token missing or invalid.")

    admin = _admin_or_403(request, db)
    if admin is None:
        return RedirectResponse(_LOGIN_REDIRECT, status_code=303)

    target = _get_user_or_404(db, user_id)
    if target.id == admin.id:
        # Self-deletion is blocked: an instance shouldn't lose its admin by
        # accident (recorded decision; flows.md: admin area).
        raise HTTPException(status_code=400, detail="You cannot delete your own account.")

    # Remove the target's sessions and the user row in one transaction.
    # (Surviving check-ins keep rendering under a "deleted user" placeholder
    # once the checkins table exists — flows.md: privacy model.)
    destroy_other_sessions(db, target.id, keep_session_id=None)
    db.delete(target)
    db.commit()
    return RedirectResponse("/admin?saved=delete", status_code=303)
