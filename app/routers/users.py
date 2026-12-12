"""Profile route (M1): the user profile — identity, stats, activity grid,
and check-in history (flows.md: profile). Login required; the M4 follow
buttons land here too."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Checkin, Drink, User
from app.security import get_current_user
from app.users import PAGE_SIZE, activity_grid, profile_stats
from app.util import format_timestamp

router = APIRouter()


@router.get("/u/{username}")
def profile(request: Request, username: str, db: Session = Depends(get_db), page: str = ""):
    user = get_current_user(request, db)
    if user is None:
        return RedirectResponse(f"/login?next=/u/{username}", status_code=303)

    # Usernames are stored lowercased (design.md §4); look up
    # case-insensitively, like login does.
    profile_user = db.scalar(select(User).where(func.lower(User.username) == username.lower()))
    if profile_user is None:
        raise HTTPException(status_code=404)

    try:
        page_number = max(1, int(page))
    except ValueError:
        page_number = 1

    # Tombstoned check-ins are hidden from lists; a direct link to one
    # shows the tombstone (flows.md: privacy model).
    rows = list(
        db.scalars(
            select(Checkin)
            .where(Checkin.user_id == profile_user.id, Checkin.deleted == 0)
            .order_by(Checkin.created_at.desc(), Checkin.id.desc())
            .limit(PAGE_SIZE + 1)
            .offset((page_number - 1) * PAGE_SIZE)
        )
    )
    has_more = len(rows) > PAGE_SIZE
    entries = [
        {
            "checkin": checkin,
            "drink": db.get(Drink, checkin.drink_id),
            "entry_user": db.get(User, checkin.user_id),
            "when": format_timestamp(checkin.created_at),
        }
        for checkin in rows[:PAGE_SIZE]
    ]

    checkin_count, drink_count = profile_stats(db, profile_user.id)
    return request.app.state.templates.TemplateResponse(
        request,
        "profile.html",
        {
            "user": user,
            "profile_user": profile_user,
            "joined": format_timestamp(profile_user.created_at),
            "checkin_count": checkin_count,
            "drink_count": drink_count,
            "grid": activity_grid(db, profile_user.id),
            "entries": entries,
            "next_page": page_number + 1 if has_more else None,
        },
    )
