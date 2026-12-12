"""Search route (M1): public catalog search (design.md §5).

The plain GET form works with JS disabled; htmx layers debounced partial
updates on top (HX-Request gets the results partial instead of the page).
"""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.catalog import CATEGORIES
from app.db import get_db
from app.search import search_catalog
from app.security import get_current_user

router = APIRouter()


@router.get("/search")
def search_page(request: Request, db: Session = Depends(get_db), q: str = "", category: str = ""):
    results = search_catalog(db, q, category or None)
    context = {
        "user": get_current_user(request, db),
        "q": q,
        "category": category,
        "categories": CATEGORIES,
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
