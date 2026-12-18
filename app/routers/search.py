"""Search route (M1): public catalog search (design.md §5).

The plain GET form works with JS disabled; htmx layers debounced partial
updates on top (HX-Request gets the results partial instead of the page).
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog import CATEGORIES, normalize_name
from app.db import get_db
from app.models import Tag
from app.search import search_catalog
from app.security import get_current_user

router = APIRouter()


@router.get("/search")
def search_page(
    request: Request,
    db: Session = Depends(get_db),
    q: str = "",
    category: str = "",
    tag: str = "",
):
    # The tag filter takes the tag's normalized name; the engine narrows the
    # drink results with it. A name that matches no tag narrows them to
    # nothing — the filter is honest about itself (design.md §5).
    tag_norm = normalize_name(tag) if tag else ""
    results = search_catalog(db, q, category or None, tag_norm or None)
    context = {
        "user": get_current_user(request, db),
        "q": q,
        "category": category,
        "categories": CATEGORIES,
        "tags": list(db.scalars(select(Tag).order_by(Tag.name))),
        "tag": tag_norm,
        "queried": results.queried,
        "drinks": results.drinks,
        "producers": results.producers,
    }
    template = (
        "partials/search_results_partial.html"
        if request.headers.get("hx-request") == "true"
        else "search.html"
    )
    return request.app.state.templates.TemplateResponse(request, template, context)
