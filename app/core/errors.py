"""Error-code catalogue (ported from kts-logistics-auditor, R045).

Each code has a human text and a next-step hint in the message catalogue under
``error.<code>.message`` and ``error.<code>.hint``. The user sees the code, the text and the hint;
technical details go to the technical log only, without exception text (SECURITY_BASELINE §11.2).

Ranges: E1xxx platform; E2xxx Logistics Invoice Audit (codes kept from the old application,
WP3); E3xxx Erply and data; E4xxx Supply Planner; E5xxx Orders and Containers.
"""

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import Language
from app.core.i18n import pick_language, translate

logger = logging.getLogger(__name__)


class ErrorCode(StrEnum):
    INTERNAL = "E1000"
    DATABASE_UNAVAILABLE = "E1001"
    NOT_FOUND = "E1002"
    VALIDATION_FAILED = "E1003"
    FOREIGN_ORIGIN = "E1004"
    METHOD_NOT_ALLOWED = "E1005"
    NOT_AUTHENTICATED = "E1006"
    FORBIDDEN = "E1007"
    RATE_LIMITED = "E1008"
    BODY_TOO_LARGE = "E1009"
    JOB_ABANDONED = "E1010"
    JOB_TYPE_UNKNOWN = "E1011"
    MFA_KEY_UNAVAILABLE = "E1012"
    FILE_TOO_LARGE = "E1013"
    NOT_A_WORKBOOK = "E1014"
    ARCHIVE_SUSPICIOUS = "E1015"
    MACROS_NOT_ALLOWED = "E1016"
    SECRET_KEY_UNAVAILABLE = "E1017"  # noqa: S105  # an error code, not a key
    INTEGRATION_CHECK_FAILED = "E1018"
    INTEGRATION_NOT_SET = "E1019"


HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.INTERNAL: 500,
    ErrorCode.DATABASE_UNAVAILABLE: 503,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.FOREIGN_ORIGIN: 403,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.NOT_AUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.BODY_TOO_LARGE: 413,
    ErrorCode.JOB_ABANDONED: 500,
    ErrorCode.JOB_TYPE_UNKNOWN: 500,
    ErrorCode.MFA_KEY_UNAVAILABLE: 500,
    ErrorCode.FILE_TOO_LARGE: 413,
    ErrorCode.NOT_A_WORKBOOK: 415,
    ErrorCode.ARCHIVE_SUSPICIOUS: 422,
    ErrorCode.MACROS_NOT_ALLOWED: 422,
    ErrorCode.SECRET_KEY_UNAVAILABLE: 503,
    ErrorCode.INTEGRATION_CHECK_FAILED: 422,
    ErrorCode.INTEGRATION_NOT_SET: 409,
}


# Codes of the modules: value -> (HTTP status, catalogue key prefix). Registered by the
# composition root (``app.main``): the core imports no module (D-06).
_MODULE_CODES: dict[str, tuple[int, str]] = {}


def register_error_codes(statuses: Mapping[StrEnum, int], key_prefix: str) -> None:
    """Make a module's codes known to the error handler. Only codes outside the core range are
    registered; a module enum member with a core value is that core code."""
    core_values = {code.value for code in ErrorCode}
    for code, status in statuses.items():
        if code.value in core_values:
            raise ValueError(f"{code.value} is a core code")
        known = _MODULE_CODES.get(code.value)
        if known is not None and known != (status, key_prefix):
            raise ValueError(f"{code.value} is already registered differently")
        _MODULE_CODES[code.value] = (status, key_prefix)


def _resolve(code: StrEnum) -> tuple[str, int, str]:
    """The code value, HTTP status and catalogue key prefix of any code. An unregistered code is
    reported as an internal error rather than with a text nobody wrote."""
    try:
        core = ErrorCode(code.value)
    except ValueError:
        entry = _MODULE_CODES.get(code.value)
        if entry is None:
            logger.error("error.code_unregistered", extra={"error_code": "E1000"})
            return ErrorCode.INTERNAL.value, HTTP_STATUS[ErrorCode.INTERNAL], ""
        return code.value, entry[0], entry[1]
    return core.value, HTTP_STATUS[core], ""


def http_status(code: StrEnum) -> int:
    return _resolve(code)[1]


class AppError(Exception):
    """An expected failure with a catalogued, user-facing explanation. The code is a core
    ``ErrorCode`` or a module code registered with ``register_error_codes``."""

    def __init__(self, code: StrEnum, **params: Any) -> None:
        # The exception text is the code only, so it is safe to reach the technical log.
        super().__init__(code.value)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class ErrorView:
    code: str
    message: str
    hint: str


def describe(code: StrEnum, language: Language, **params: Any) -> ErrorView:
    value, _status, prefix = _resolve(code)
    return ErrorView(
        code=value,
        message=translate(f"{prefix}error.{value}.message", language, **params),
        hint=translate(f"{prefix}error.{value}.hint", language, **params),
    )


def request_language(request: Request) -> Language:
    provider = getattr(request.app.state, "default_language_provider", None)
    default: Language = (
        provider() if provider else getattr(request.app.state, "default_language", "ru")
    )
    return pick_language(
        request.cookies.get("lang"), request.headers.get("accept-language"), default
    )


def wants_html(request: Request) -> bool:
    """A browser navigation (Accept: text/html) gets an error page; scripts get JSON."""
    return "text/html" in request.headers.get("accept", "")


def error_response(
    request: Request,
    code: StrEnum,
    extra_headers: Mapping[str, str] | None = None,
    **params: Any,
) -> Response:
    view = describe(code, request_language(request), **params)
    headers = {**(extra_headers or {}), "Cache-Control": "no-store"}
    renderer = getattr(request.app.state, "html_error_renderer", None)
    if renderer is not None and wants_html(request):
        page: Response = renderer(request, view, http_status(code), headers)
        return page
    return JSONResponse(
        status_code=http_status(code),
        content={"error": {"code": view.code, "message": view.message, "hint": view.hint}},
        headers=headers,
    )


def install_error_handlers(app: FastAPI) -> None:
    async def on_app_error(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, AppError)
        return error_response(request, exc.code, **exc.params)

    async def on_validation(request: Request, exc: Exception) -> Response:
        # Field values are never echoed back or logged: they may hold anything.
        return error_response(request, ErrorCode.VALIDATION_FAILED)

    async def on_http(request: Request, exc: Exception) -> Response:
        assert isinstance(exc, StarletteHTTPException)
        if exc.status_code == 404:
            return error_response(request, ErrorCode.NOT_FOUND)
        if exc.status_code == 405:
            # Keep the router's Allow header: it lists the methods the path accepts.
            allow = (exc.headers or {}).get("Allow")
            return error_response(
                request, ErrorCode.METHOD_NOT_ALLOWED, {"Allow": allow} if allow else None
            )
        return error_response(request, ErrorCode.INTERNAL)

    async def on_unexpected(request: Request, exc: Exception) -> Response:
        logger.error("http.unhandled_error", exc_info=exc, extra={"error_code": "E1000"})
        return error_response(request, ErrorCode.INTERNAL)

    app.add_exception_handler(AppError, on_app_error)
    app.add_exception_handler(RequestValidationError, on_validation)
    app.add_exception_handler(StarletteHTTPException, on_http)
    app.add_exception_handler(Exception, on_unexpected)
