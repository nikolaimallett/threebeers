"""App factory (design.md §2, §7). Run with:

uvicorn app.main:create_app --factory
"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.config import ConfigError, get_settings
from app.db import get_db, make_engine, make_session_factory
from app.routers import auth
from app.routers.admin import router as admin_router
from app.routers.catalog import router as catalog_router
from app.routers.settings import router as settings_router
from app.security import (
    SESSION_COOKIE_NAME,
    get_current_user,
    get_session,
    issue_csrf_token,
    set_session_cookie,
)
from app.users import bootstrap_admin

STATIC_DIR = Path(__file__).parent / "static"
TEMPLATES_DIR = Path(__file__).parent / "templates"


def create_app() -> FastAPI:
    settings = get_settings()
    if not settings.secret_key:
        raise ConfigError(
            "THREEBEERS_SECRET_KEY is required: set it to a long random string (design.md §7)."
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Bootstrap the first admin on startup (design.md §7). Migrations run
        # before the server in production (§7), so the tables exist by now.
        with app.state.session_factory() as db:
            bootstrap_admin(db, settings.admin_user)
        yield

    app = FastAPI(title="threebeers", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = make_engine(settings)
    app.state.session_factory = make_session_factory(app.state.engine)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    # Every template can call {{ csrf_token() }} for a fresh hidden form field;
    # the token is a stateless signature, so no request/session context needed.
    templates.env.globals["csrf_token"] = issue_csrf_token

    app.state.templates = templates
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.middleware("http")
    async def refresh_session_cookie(request: Request, call_next):
        """Sliding window: extend session expiry and refresh the cookie on
        activity (flows.md: session & cookies)."""
        response = await call_next(request)
        session_id = request.cookies.get(SESSION_COOKIE_NAME)
        if session_id is None:
            return response
        with app.state.session_factory() as db:
            if get_session(db, session_id) is not None:
                set_session_cookie(response, session_id, secure=settings.secure_cookies)
        return response

    @app.get("/")
    def home(request: Request, db: Session = Depends(get_db)):
        # M1 stub: the timeline slice replaces this page.
        user = get_current_user(request, db)
        return request.app.state.templates.TemplateResponse(request, "index.html", {"user": user})

    app.include_router(auth.router)
    app.include_router(settings_router)
    app.include_router(admin_router)
    app.include_router(catalog_router)
    return app
