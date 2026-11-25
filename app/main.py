"""Application factory and composition root.

This is the only place, together with ``app.worker``, that may import core and modules alike: it
wires each module's routes, navigation entry and job handlers into the platform (D-06).

Run: ``uvicorn app.main:create_app --factory``.
"""

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine

from app.core.config import Settings, get_settings
from app.core.db import create_db_engine
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.core.modules import ModuleEntry
from app.core.web.routes import STATIC_DIR
from app.core.web.routes import router as shell_router

# Navigation entries. ``available`` turns true when the module's gate is delivered.
MODULES: tuple[ModuleEntry, ...] = (
    ModuleEntry(
        key="logistics_audit",
        title_key="ui.module.logistics_audit",
        path="/logistics-audit/",
        available=False,
    ),
    ModuleEntry(
        key="supply_planner",
        title_key="ui.module.supply_planner",
        path="/supply-planner/",
        available=False,
    ),
)


def create_app(settings: Settings | None = None, engine: Engine | None = None) -> FastAPI:
    settings = settings or get_settings()
    if engine is None:
        configure_logging()
        engine = create_db_engine(settings, "web")

    # API documentation stays closed (SECURITY_BASELINE §15, item 7).
    app = FastAPI(title="KTS Platform", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.engine = engine
    app.state.default_language = settings.default_language
    app.state.modules = MODULES

    install_error_handlers(app)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(shell_router)
    return app
