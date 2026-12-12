"""Timeline route (M1): the home page after login — a self-only feed of
check-ins, newest first (flows.md: timeline). M4 widens it to followed
users + self."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.checkins import PAGE_SIZE, checkin_entries
from app.db import get_db
from app.models import Checkin
from app.security import get_current_user
from app.util import parse_page

router = APIRouter()


@router.get("/")
def timeline(request: Request, db: Session = Depends(get_db), page: str = ""):
    user = get_current_user(request, db)
    if user is None:
        # design.md §5: the timeline is session-authenticated.
        return RedirectResponse("/login?next=/", status_code=303)

    page_number = parse_page(page)
    # Tombstoned check-ins are hidden from lists; a direct link to one
    # shows the tombstone (flows.md: privacy model).
    rows = list(
        db.scalars(
            select(Checkin)
            .where(Checkin.user_id == user.id, Checkin.deleted == 0)
            .order_by(Checkin.created_at.desc(), Checkin.id.desc())
            .limit(PAGE_SIZE + 1)
            .offset((page_number - 1) * PAGE_SIZE)
        )
    )
    has_more = len(rows) > PAGE_SIZE
    return request.app.state.templates.TemplateResponse(
        request,
        "timeline.html",
        {
            "user": user,
            "entries": checkin_entries(db, rows[:PAGE_SIZE]),
            "show_drink": True,
            "next_page": page_number + 1 if has_more else None,
        },
    )
