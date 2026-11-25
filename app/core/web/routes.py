"""Shell pages and health endpoints (ARCHITECTURE §13).

``/healthz`` and ``/readyz`` are for external monitoring and the header indicator: they return
only a status, never versions, hosts or error details.

Authentication arrives in WP2; until then the development server listens on 127.0.0.1 only
(``compose.yml``) and there is no production deployment (Gate 5).
"""

from pathlib import Path
from typing import Any, Final

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import Engine

from app.core.db import database_is_ready
from app.core.errors import request_language
from app.core.i18n import LANGUAGES, template, translate
from app.core.modules import ModuleEntry

WEB_DIR: Final = Path(__file__).resolve().parent
STATIC_DIR: Final = WEB_DIR / "static"
TEMPLATES: Final = Jinja2Templates(directory=WEB_DIR / "templates")

# Texts the page script needs, sent as data rather than written into the script.
SCRIPT_TEXT_KEYS: Final = (
    "ui.backend.checking",
    "ui.backend.ok",
    "ui.backend.down",
    "ui.backend.unreachable",
    "ui.theme.dark",
    "ui.theme.light",
)

NO_STORE: Final = {"Cache-Control": "no-store"}

router = APIRouter()


def _page_context(request: Request) -> dict[str, Any]:
    language = request_language(request)
    modules: list[ModuleEntry] = list(getattr(request.app.state, "modules", []))

    def t(key: str, **params: Any) -> str:
        return translate(key, language, **params)

    return {
        "lang": language,
        "languages": LANGUAGES,
        "t": t,
        "modules": modules,
        "ui_text": {key: template(key, language) for key in SCRIPT_TEXT_KEYS},
    }


@router.get("/", response_class=HTMLResponse)
def home(request: Request) -> HTMLResponse:
    return TEMPLATES.TemplateResponse(
        request, "home.html", _page_context(request), headers=NO_STORE
    )


@router.get("/healthz")
def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok"}, headers=NO_STORE)


@router.get("/readyz")
def readyz(request: Request) -> JSONResponse:
    engine: Engine = request.app.state.engine
    if database_is_ready(engine):
        return JSONResponse({"status": "ready"}, headers=NO_STORE)
    return JSONResponse({"status": "not_ready"}, status_code=503, headers=NO_STORE)
