"""Timeline route (M1): the home page after login — a self-only feed of
check-ins, newest first (flows.md: timeline). M4 widens it to followed
users + self."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog import find_tag_by_norm, normalize_name
from app.checkins import PAGE_SIZE, checkin_entries
from app.db import get_db
from app.models import Checkin, drink_tags
from app.security import get_current_user
from app.util import parse_page

router = APIRouter()


@router.get("/")
def timeline(
    request: Request, db: Session = Depends(get_db), page: str = "", tag: str = ""
):
    user = get_current_user(request, db)
    if user is None:
        # design.md §5: the timeline is session-authenticated.
        return RedirectResponse("/login?next=/", status_code=303)

    page_number = parse_page(page)
    # `?tag=` narrows the feed to check-ins whose drink carries the tag. A
    # name that matches no tag shows the empty feed, not the full one — the
    # filter is honest about itself (design.md §5).
    tag = tag.strip()
    tag_norm = normalize_name(tag) if tag else ""
    tag_row = find_tag_by_norm(db, tag_norm) if tag_norm else None
    # Tombstoned check-ins are hidden from lists; a direct link to one
    # shows the tombstone (flows.md: privacy model).
    statement = select(Checkin).where(Checkin.user_id == user.id, Checkin.deleted == 0)
    if tag_norm and tag_row is None:
        rows = []
    else:
        if tag_row is not None:
            statement = statement.where(
                Checkin.drink_id.in_(
                    select(drink_tags.c.drink_id).where(drink_tags.c.tag_id == tag_row.id)
                )
            )
        rows = list(
            db.scalars(
                statement.order_by(Checkin.created_at.desc(), Checkin.id.desc())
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
            "tag": tag if tag_norm else "",
            "next_page": page_number + 1 if has_more else None,
        },
    )
