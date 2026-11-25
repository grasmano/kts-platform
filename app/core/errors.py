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
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import Language
from app.core.i18n import pick_language, translate

logger = logging.getLogger(__name__)


class ErrorCode(StrEnum):
    INTERNAL = "E1000"
    DATABASE_UNAVAILABLE = "E1001"
    NOT_FOUND = "E1002"
    VALIDATION_FAILED = "E1003"
    METHOD_NOT_ALLOWED = "E1005"
    JOB_ABANDONED = "E1010"
    JOB_TYPE_UNKNOWN = "E1011"


HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.INTERNAL: 500,
    ErrorCode.DATABASE_UNAVAILABLE: 503,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.METHOD_NOT_ALLOWED: 405,
    ErrorCode.JOB_ABANDONED: 500,
    ErrorCode.JOB_TYPE_UNKNOWN: 500,
}


class AppError(Exception):
    """An expected failure with a catalogued, user-facing explanation."""

    def __init__(self, code: ErrorCode, **params: Any) -> None:
        # The exception text is the code only, so it is safe to reach the technical log.
        super().__init__(code.value)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class ErrorView:
    code: str
    message: str
    hint: str


def describe(code: ErrorCode, language: Language, **params: Any) -> ErrorView:
    return ErrorView(
        code=code.value,
        message=translate(f"error.{code.value}.message", language, **params),
        hint=translate(f"error.{code.value}.hint", language, **params),
    )


def request_language(request: Request) -> Language:
    default: Language = getattr(request.app.state, "default_language", "ru")
    return pick_language(
        request.cookies.get("lang"), request.headers.get("accept-language"), default
    )


def error_response(
    request: Request,
    code: ErrorCode,
    extra_headers: Mapping[str, str] | None = None,
    **params: Any,
) -> JSONResponse:
    view = describe(code, request_language(request), **params)
    headers = {**(extra_headers or {}), "Cache-Control": "no-store"}
    return JSONResponse(
        status_code=HTTP_STATUS[code],
        content={"error": {"code": view.code, "message": view.message, "hint": view.hint}},
        headers=headers,
    )


def install_error_handlers(app: FastAPI) -> None:
    async def on_app_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, AppError)
        return error_response(request, exc.code, **exc.params)

    async def on_validation(request: Request, exc: Exception) -> JSONResponse:
        # Field values are never echoed back or logged: they may hold anything.
        return error_response(request, ErrorCode.VALIDATION_FAILED)

    async def on_http(request: Request, exc: Exception) -> JSONResponse:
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

    async def on_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.error("http.unhandled_error", exc_info=exc, extra={"error_code": "E1000"})
        return error_response(request, ErrorCode.INTERNAL)

    app.add_exception_handler(AppError, on_app_error)
    app.add_exception_handler(RequestValidationError, on_validation)
    app.add_exception_handler(StarletteHTTPException, on_http)
    app.add_exception_handler(Exception, on_unexpected)
