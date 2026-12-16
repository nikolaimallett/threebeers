"""App factory (design.md §2, §7). Run with:

uvicorn app.main:create_app --factory
"""

import logging
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import inspect
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.catalog import name_slug
from app.checkins import format_rating
from app.config import ConfigError, get_settings
from app.db import make_engine, make_session_factory
from app.routers import auth
from app.routers.admin import router as admin_router
from app.routers.api import router as api_router
from app.routers.catalog import router as catalog_router
from app.routers.checkins import router as checkins_router
from app.routers.search import router as search_router
from app.routers.settings import router as settings_router
from app.routers.timeline import router as timeline_router
from app.routers.users import router as users_router
from app.security import (
    SESSION_COOKIE_NAME,
    get_session,
    issue_csrf_token,
    set_session_cookie,
)
from app.users import bootstrap_admin

STATIC_DIR = Path(__file__).parent / "static"
TEMPLATES_DIR = Path(__file__).parent / "templates"

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    settings = get_settings()
    if not settings.secret_key:
        raise ConfigError(
            "THREEBEERS_SECRET_KEY is required: set it to a long random string (design.md §7)."
        )
    if not settings.base_url:
        logger.warning(
            "THREEBEERS_BASE_URL is not set: session cookies will not carry "
            "the Secure flag. Set it to the instance's public URL (design.md "
            "§7) — the https URL when TLS terminates at a reverse proxy."
        )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Fail fast with a clear message when the schema is missing:
        # migrations run before the server starts (§7), and a raw "no such
        # table" OperationalError mid-request is baffling on first run.
        expected = {"users", "sessions", "producers", "drinks", "checkins", "photos"}
        missing = expected - set(inspect(app.state.engine).get_table_names())
        if missing:
            raise RuntimeError(
                "The database is not migrated (missing tables: "
                + ", ".join(sorted(missing))
                + "). Run 'alembic upgrade head' before starting the server (design.md §7)."
            )
        # Bootstrap the first admin on startup (design.md §7).
        with app.state.session_factory() as db:
            bootstrap_admin(db, settings.admin_user)
        yield

    app = FastAPI(title="threebeers", lifespan=lifespan)
    app.state.settings = settings
    app.state.engine = make_engine(settings)
    app.state.session_factory = make_session_factory(app.state.engine)
    # Photos live on the volume beside the database (design.md §7: the
    # /data volume holds threebeers.db, photos/, snapshot/).
    app.state.photos_dir = Path(settings.db_path).parent / "photos"
    app.state.photos_dir.mkdir(parents=True, exist_ok=True)
    # The catalog snapshot cache (design.md §5, §7): one prebuilt SQLite file,
    # rebuilt on request when its watermark trails the database's. The lock
    # serializes builds so concurrent requests never interleave a write.
    app.state.snapshot_dir = Path(settings.db_path).parent / "snapshot"
    app.state.snapshot_dir.mkdir(parents=True, exist_ok=True)
    app.state.snapshot_lock = threading.Lock()
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    # Every template can call {{ csrf_token() }} for a fresh hidden form field;
    # the token is a stateless signature, so no request/session context needed.
    templates.env.globals["csrf_token"] = issue_csrf_token
    # {{ checkin.rating | format_rating }}: stored half-step int -> displayed
    # number (design.md §4).
    templates.env.filters["format_rating"] = format_rating
    # {{ drink.name | slug }}: the name's URL slug — normalized name with
    # spaces as hyphens (design.md §5). Idempotent on name_norm too.
    templates.env.filters["slug"] = name_slug

    app.state.templates = templates
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # The PWA manifest (design.md §8) is served from the root so its install
    # scope stays "/": a manifest's default scope is its own directory, and
    # the manifest lives in /static/.
    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "manifest.webmanifest",
            media_type="application/manifest+json",
        )

    # The service worker lives at the root so it controls the whole site
    # (design.md §6). The browser must revalidate it on every load: an
    # updated sw.js is how shell updates land.
    @app.get("/sw.js", include_in_schema=False)
    def service_worker() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "sw.js",
            media_type="text/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.middleware("http")
    async def refresh_session_cookie(request: Request, call_next):
        """Sliding window: extend session expiry and refresh the cookie on
        activity (flows.md: session & cookies)."""
        response = await call_next(request)
        session_id = request.cookies.get(SESSION_COOKIE_NAME)
        # Static assets never need the refresh: skip the DB round-trip.
        if session_id is None or request.url.path.startswith("/static/"):
            return response
        with app.state.session_factory() as db:
            if get_session(db, session_id) is not None:
                set_session_cookie(response, session_id, secure=settings.secure_cookies)
        return response

    @app.middleware("http")
    async def cross_origin_isolation(request: Request, call_next):
        """COOP/COEP make the page cross-origin isolated, which SQLite-WASM's
        OPFS VFS requires: it blocks on Atomics.wait(), and a browser only
        allows that on an isolated page (design.md §2). Every resource this
        app loads is same-origin, so require-corp costs nothing — there is no
        cross-origin subresource to block."""
        response = await call_next(request)
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
        return response

    # Error rendering (flows.md: error & edge states): HTML pages get HTML,
    # the JSON API (M3+) keeps machine-readable errors.
    def _is_api(request: Request) -> bool:
        return request.url.path.startswith("/api/")

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(request: Request, exc: StarletteHTTPException):
        if _is_api(request):
            return JSONResponse(
                {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
            )
        return templates.TemplateResponse(
            request,
            "error.html",
            {"status_code": exc.status_code},
            status_code=exc.status_code,
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        if _is_api(request):
            return JSONResponse({"detail": "Internal server error."}, status_code=500)
        return templates.TemplateResponse(
            request, "error.html", {"status_code": 500}, status_code=500
        )

    app.include_router(auth.router)
    app.include_router(settings_router)
    app.include_router(admin_router)
    app.include_router(catalog_router)
    app.include_router(checkins_router)
    app.include_router(search_router)
    app.include_router(timeline_router)
    app.include_router(users_router)
    app.include_router(api_router)
    return app
