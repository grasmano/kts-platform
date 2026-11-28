"""Shell home page and health endpoints (ARCHITECTURE §13).

``/healthz`` and ``/readyz`` are public: they are for external monitoring and the header
indicator, and return only a status, never versions, hosts or error details.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import Engine

from app.core.auth.deps import LoggedIn, Public
from app.core.db import database_is_ready
from app.core.web import pages
from app.core.web.pages import NO_STORE, STATIC_DIR

router = APIRouter()

__all__ = ["STATIC_DIR", "router"]


@router.get("/")
def home(request: Request, auth: LoggedIn) -> Response:
    previous_at, previous_ip, failures = (
        auth.session.previous_login_at,
        auth.session.previous_login_ip,
        auth.session.failures_before_login,
    )
    return pages.render(
        request,
        "home.html",
        welcome=request.query_params.get("welcome") == "1",
        previous_at=previous_at,
        previous_ip=previous_ip,
        failures=failures,
    )


@router.get("/healthz")
def healthz(_: Public) -> JSONResponse:
    return JSONResponse({"status": "ok"}, headers=NO_STORE)


@router.get("/readyz")
def readyz(request: Request, _: Public) -> JSONResponse:
    engine: Engine = request.app.state.engine
    if database_is_ready(engine):
        return JSONResponse({"status": "ready"}, headers=NO_STORE)
    return JSONResponse({"status": "not_ready"}, status_code=503, headers=NO_STORE)
