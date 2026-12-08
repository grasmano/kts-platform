"""The module's page in the platform shell: ``/logistics-audit/`` (audit §10.8).

The old single page becomes a page of the shell: the platform's header, navigation, language
and theme, the module's tabs inside: the check and the history. Its settings are a page of the
platform's settings (``/logistics-audit/settings``; owner, UAT of Gate 5). The scripts get every
text of the module's catalogue, without its prefix, next to the shell's own (no key is shared),
as the old page gave them (R047); the data reaches them through ``data-*`` attributes only
(SECURITY_BASELINE §7).
"""

from pathlib import Path
from typing import Any, Final

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, Environment, FileSystemLoader

from app.core.web import pages
from app.modules.logistics_audit.i18n import load_own_catalog
from app.modules.logistics_audit.i18n import template as module_template
from app.modules.logistics_audit.i18n import translate as module_translate
from app.modules.logistics_audit.web.context import Operator, Viewer, request_language

WEB_DIR: Final = Path(__file__).resolve().parent
STATIC_PATH: Final = "/logistics-audit/static"
PAGE_PATH: Final = "/logistics-audit/"
SETTINGS_PAGE_PATH: Final = "/logistics-audit/settings"

# The module's templates first, then the shell's (``base.html``), with the shell's filters.
_shell_loader = pages.TEMPLATES.env.loader
assert _shell_loader is not None
_environment = Environment(
    loader=ChoiceLoader([FileSystemLoader(WEB_DIR / "templates"), _shell_loader]),
    autoescape=True,
)
_environment.filters.update(pages.TEMPLATES.env.filters)
TEMPLATES: Final = Jinja2Templates(env=_environment)

router = APIRouter()


def static_files() -> StaticFiles:
    return StaticFiles(directory=WEB_DIR / "static")


@router.get(PAGE_PATH)
def page(request: Request, auth: Viewer) -> HTMLResponse:
    return _render(request, "logistics_audit.html")


@router.get(SETTINGS_PAGE_PATH)
def settings_page(request: Request, auth: Operator) -> HTMLResponse:
    """The module's settings, a page of the platform's settings (owner, UAT of Gate 5)."""
    return _render(request, "logistics_audit_settings.html")


def _render(request: Request, name: str) -> HTMLResponse:
    language = request_language(request)
    context = pages.context(request)

    def lt(key: str, **params: Any) -> str:
        return module_translate(key, language, **params)

    context["lt"] = lt
    context["ui_text"] = {
        **context["ui_text"],
        **{key: module_template(key, language) for key in load_own_catalog("ru")},
    }
    return TEMPLATES.TemplateResponse(request, name, context, headers=pages.NO_STORE)
