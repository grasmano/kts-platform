"""Application factory and composition root.

This is the only place, together with ``app.worker``, that may import core and modules alike: it
wires each module's routes, navigation entry and job handlers into the platform (D-06).

Run: ``uvicorn app.main:create_app --factory``.
"""

from collections.abc import Mapping

from fastapi import FastAPI, Request
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine
from starlette.concurrency import run_in_threadpool

from app import catalog
from app.catalog import web as catalog_web
from app.core.audit import journal
from app.core.auth.deps import CsrfFailed, Forbidden, NotAuthenticated, anonymous_actor
from app.core.config import Settings, get_settings
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import ErrorCode, ErrorView, error_response, install_error_handlers, wants_html
from app.core.language import DefaultLanguage, LanguageRefresh
from app.core.logging import configure_logging
from app.core.middleware import SecurityMiddleware
from app.core.modules import ModuleEntry
from app.core.security.secret_box import SecretBox
from app.core.security.totp import KeyRing
from app.core.web import pages
from app.core.web.account_routes import router as account_router
from app.core.web.admin_routes import router as admin_router
from app.core.web.auth_routes import router as auth_router
from app.core.web.integration_routes import router as integration_router
from app.core.web.routes import STATIC_DIR
from app.core.web.routes import router as shell_router
from app.integrations import erply
from app.modules import logistics_audit, supply_planner
from app.modules.logistics_audit.web import api as logistics_audit_api
from app.modules.logistics_audit.web import page as logistics_audit_page
from app.modules.supply_planner.web import card as supply_planner_card
from app.modules.supply_planner.web import data_quality as supply_planner_data_quality
from app.modules.supply_planner.web import logistics as supply_planner_logistics
from app.modules.supply_planner.web import orders as supply_planner_orders
from app.modules.supply_planner.web import planning as supply_planner_planning
from app.modules.supply_planner.web import plans as supply_planner_plans
from app.modules.supply_planner.web import rates as supply_planner_rates
from app.modules.supply_planner.web import reference as supply_planner_reference
from app.modules.supply_planner.web import rules as supply_planner_rules
from app.modules.supply_planner.web import sku as supply_planner_sku

# The modules' error codes, texts and journal keys (D-06: the core imports no module).
logistics_audit.register()
supply_planner.register()
erply.register()
catalog.register()

# Navigation entries. ``available`` turns true when the module's gate is delivered.
MODULES: tuple[ModuleEntry, ...] = (
    ModuleEntry(
        key="logistics_audit",
        title_key="ui.module.logistics_audit",
        path=logistics_audit_page.PAGE_PATH,
        available=True,
    ),
    ModuleEntry(
        key="supply_planner",
        title_key="ui.module.supply_planner",
        path="/supply-planner/",
        available=True,
        side_menu=supply_planner_planning.side_menu,
    ),
)

# Routes that accept uploads get the larger body limit (SECURITY_BASELINE §13).
UPLOAD_PREFIXES: tuple[str, ...] = (logistics_audit_api.UPLOAD_PATH,)


def render_error_page(
    request: Request, view: ErrorView, status_code: int, headers: Mapping[str, str]
) -> Response:
    response = pages.render(request, "error.html", status_code=status_code, view=view)
    for name, value in headers.items():
        response.headers[name] = value
    return response


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    settings = settings or get_settings()
    if engine is None:
        configure_logging()
        engine = create_db_engine(settings, "web")
    if settings.totp_keys is None or not settings.totp_keys.get_secret_value().strip():
        raise RuntimeError("KTS_TOTP_KEYS is not set: second-factor secrets cannot be protected")

    # API documentation stays closed (SECURITY_BASELINE §15, item 7).
    app = FastAPI(title="KTS Platform", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.engine = engine
    app.state.sessions = create_session_factory(engine)
    app.state.keyring = KeyRing.parse(settings.totp_keys.get_secret_value())
    secret_keys = settings.secret_keys.get_secret_value().strip() if settings.secret_keys else ""
    app.state.secret_box = SecretBox.parse(secret_keys) if secret_keys else None
    app.state.default_language = settings.default_language
    app.state.default_language_provider = DefaultLanguage(
        app.state.sessions, settings.default_language
    )
    app.state.modules = MODULES
    app.state.html_error_renderer = render_error_page

    install_error_handlers(app)

    async def on_not_authenticated(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, NotAuthenticated)
        if wants_html(request) or request.method == "GET":
            # A live session in another sign-in step continues there; otherwise sign in again.
            # The cookie is left alone: the token may be unknown only because a parallel request
            # of the same browser has just rotated it, and a deletion arriving after that answer
            # would sign the browser out. A dead token is harmless; sign-in replaces it.
            return pages.redirect(exc.step or "/login")
        return error_response(request, ErrorCode.NOT_AUTHENTICATED)

    async def on_forbidden(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, Forbidden)
        route = request.scope.get("route")
        # The request's own session is closed by now (rolled back): this is the only connection.
        await run_in_threadpool(
            journal.write_separately,
            request.app.state.sessions,
            exc.actor or anonymous_actor(request),
            module="core",
            action="auth.access_denied",
            outcome="denied",
            details={
                "permission": exc.permission,
                "path_template": getattr(route, "path", None),
                "method": request.method,
            },
        )
        return error_response(request, ErrorCode.FORBIDDEN)

    async def on_csrf_failed(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, CsrfFailed)
        route = request.scope.get("route")
        await run_in_threadpool(
            journal.write_separately,
            request.app.state.sessions,
            anonymous_actor(request),
            module="core",
            action="auth.csrf_failed",
            outcome="denied",
            details={
                "path_template": getattr(route, "path", None),
                "method": request.method,
                "reason": exc.reason,
            },
        )
        return error_response(request, ErrorCode.FOREIGN_ORIGIN)

    app.add_exception_handler(NotAuthenticated, on_not_authenticated)
    app.add_exception_handler(Forbidden, on_forbidden)
    app.add_exception_handler(CsrfFailed, on_csrf_failed)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(shell_router)
    app.include_router(auth_router)
    app.include_router(account_router)
    app.include_router(admin_router)
    app.include_router(integration_router)
    app.include_router(catalog_web.router)
    app.include_router(supply_planner_reference.router)
    app.include_router(supply_planner_data_quality.router)
    app.include_router(supply_planner_logistics.router)
    app.include_router(supply_planner_sku.router)
    app.include_router(supply_planner_rates.router)
    app.include_router(supply_planner_plans.router)
    app.include_router(supply_planner_planning.router)
    app.include_router(supply_planner_rules.router)
    app.include_router(supply_planner_card.router)
    app.include_router(supply_planner_orders.router)
    app.mount(
        logistics_audit_page.STATIC_PATH,
        logistics_audit_page.static_files(),
        name="logistics_audit_static",
    )
    app.include_router(logistics_audit_page.router)
    app.include_router(logistics_audit_api.router)
    app.add_middleware(LanguageRefresh, provider=app.state.default_language_provider)
    app.add_middleware(
        SecurityMiddleware,
        upload_prefixes=UPLOAD_PREFIXES,
        static_prefixes=("/static/", f"{logistics_audit_page.STATIC_PATH}/"),
    )
    return app
