"""Page rendering shared by all shell and module pages.

Every page gets: the language and ``t``, the module navigation filtered by permissions, the
signed-in user (or none), the CSRF token for its forms, and the texts its script needs.
"""

import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Final
from zoneinfo import ZoneInfo

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.core import settings_store
from app.core.auth.deps import PRELOGIN_CSRF_COOKIE, SESSION_COOKIE, AuthContext
from app.core.auth.permissions import ADMIN_AREA
from app.core.config import Language
from app.core.errors import request_language
from app.core.i18n import LANGUAGES, template, translate
from app.core.modules import ModuleEntry
from app.core.security import tokens

WEB_DIR: Final = Path(__file__).resolve().parent
STATIC_DIR: Final = WEB_DIR / "static"
TEMPLATES: Final = Jinja2Templates(directory=WEB_DIR / "templates")
# Business dates and times are shown in Europe/Tallinn (D-21); storage stays UTC.
BUSINESS_TZ: Final = ZoneInfo("Europe/Tallinn")
ISO_DAY: Final = re.compile(r"\d{4}-\d{2}-\d{2}")


def format_datetime(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.astimezone(BUSINESS_TZ).strftime("%d.%m.%Y %H:%M")


def format_day(value: object) -> str:
    """A date as DD.MM.YYYY on every screen and in every language (owner, 04.12.2026). Takes a
    ``date`` or an ISO date string ``YYYY-MM-DD``; a date and time goes to ``format_datetime``;
    nothing gives an empty string, so ``x | day or "—"`` keeps its dash; any other value passes
    as text. Only the extended form counts as a date: Python reads eight digits ("20261207") as
    one too, and a quantity of a calculation step would turn into a date (review of Gate 5)."""
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        return format_datetime(value)
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, str):
        if not ISO_DAY.fullmatch(value):
            return value
        try:
            return date.fromisoformat(value).strftime("%d.%m.%Y")
        except ValueError:
            return value
    return str(value)


TEMPLATES.env.filters["dt"] = format_datetime
TEMPLATES.env.filters["day"] = format_day

SCRIPT_TEXT_KEYS: Final = (
    "ui.backend.checking",
    "ui.backend.ok",
    "ui.backend.down",
    "ui.backend.unreachable",
    "ui.theme.dark",
    "ui.theme.light",
    "ui.date.placeholder",
    "ui.date.pick",
    "ui.date.invalid",
    "ui.date.range",
    "ui.flash.close",
)

# None: the settings screen, open with the permission of any registered section (D-63). Users,
# the journal and the technical errors are links of their settings sections, not of the main
# menu (owner, UAT of Gate 5: the menu was overloaded); every administration permission opens
# the settings screen, where its section links them.
ADMIN_LINKS: Final = ((None, "/admin/settings", "ui.admin.settings"),)


def admin_links(permissions: frozenset[str]) -> list[tuple[str, str]]:
    """Administration links the person may open, a module's settings section included."""
    settings_area = bool(permissions & settings_store.area_permissions())
    return [
        (path, key)
        for permission, path, key in ADMIN_LINKS
        if (settings_area if permission is None else permission in permissions)
    ]


NO_STORE: Final = {"Cache-Control": "no-store"}


def context(request: Request, **extra: Any) -> dict[str, Any]:
    language: Language = request_language(request)
    auth: AuthContext | None = getattr(request.state, "auth", None)
    modules: list[ModuleEntry] = list(getattr(request.app.state, "modules", []))
    permissions = auth.permissions if auth else frozenset()

    def t(key: str, **params: Any) -> str:
        return translate(key, language, **params)

    csrf = auth.current_csrf() if auth else getattr(request.state, "prelogin_csrf", None)
    return {
        "lang": language,
        "languages": LANGUAGES,
        "t": t,
        "modules": modules if auth and auth.state == "active" else [],
        "auth": auth,
        "permissions": permissions,
        "admin_links": admin_links(permissions),
        # Side menus (owner, UAT of Gate 5): the settings' sections, each module's own screens.
        "settings_menu": settings_store.visible_section_titles(permissions),
        "module_menus": {
            module.key: module.side_menu(permissions)
            for module in modules
            if module.side_menu is not None and auth and auth.state == "active"
        },
        "show_admin": bool(ADMIN_AREA & permissions),
        "csrf_token": csrf,
        "ui_text": {key: template(key, language) for key in SCRIPT_TEXT_KEYS},
        **extra,
    }


def render(request: Request, name: str, status_code: int = 200, **extra: Any) -> HTMLResponse:
    response = TEMPLATES.TemplateResponse(
        request, name, context(request, **extra), status_code=status_code, headers=NO_STORE
    )
    prelogin = getattr(request.state, "prelogin_csrf_new", None)
    if prelogin:
        set_cookie(response, PRELOGIN_CSRF_COOKIE, prelogin, max_age=3600)
    return response


def ensure_prelogin_csrf(request: Request) -> None:
    """Pages shown before sign-in carry a double-submit CSRF token (SECURITY §7)."""
    current = request.cookies.get(PRELOGIN_CSRF_COOKIE)
    if current and 20 <= len(current) <= 128:
        request.state.prelogin_csrf = current
        return
    value = tokens.new_token()
    request.state.prelogin_csrf = value
    request.state.prelogin_csrf_new = value


def set_cookie(response: Response, name: str, value: str, max_age: int | None = None) -> None:
    # __Host- prefix: Secure, Path=/, no Domain (SECURITY §4).
    response.set_cookie(
        name, value, max_age=max_age, path="/", secure=True, httponly=True, samesite="lax"
    )


def set_session_cookie(response: Response, raw_token: str) -> None:
    set_cookie(response, SESSION_COOKIE, raw_token)


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="lax")


def redirect(path: str) -> RedirectResponse:
    # Only our own paths: never redirect to a value taken from the request.
    if not path.startswith("/") or path.startswith("//"):
        path = "/"
    return RedirectResponse(path, status_code=303, headers=NO_STORE)
