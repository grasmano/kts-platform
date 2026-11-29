"""What every route of the module reads from the request (ported from ``api_context``).

The old ``require_same_origin`` is gone: routes are guarded by the platform (sign-in, the
module's permissions, CSRF on every write, SECURITY_BASELINE §4-§7). The person acting comes from
the platform session and is handed to the services in their settings (audit R5).
"""

from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth.deps import DB, AuthContext, require
from app.core.auth.permissions import (
    LOGISTICS_AUDIT_ADMIN,
    LOGISTICS_AUDIT_OPERATE,
    LOGISTICS_AUDIT_VIEW,
)
from app.core.errors import request_language as platform_language
from app.modules.logistics_audit.config import Language, Settings, get_settings


def _signed_in(permission: str) -> Callable[[Request, Session], AuthContext | None]:
    """The platform's access rule, its short transaction ended before the route runs.

    The module works through its own sessions (``sessions``); an analysis or an import may take
    longer than the database allows a transaction to idle (``idle_in_transaction_session_timeout``),
    and the request's connection would be closed under it: the final "last seen" write would then
    fail after the work was saved (review WP3). That write still happens, at the end of the
    request, in a transaction of its own.
    """
    rule = require(permission)

    def dependency(request: Request, db: DB) -> AuthContext | None:
        context = rule(request, db)
        db.commit()
        return context

    dependency.kts_access = rule.kts_access  # type: ignore[attr-defined]
    dependency.__name__ = rule.__name__
    return dependency


Viewer = Annotated[AuthContext, Depends(_signed_in(LOGISTICS_AUDIT_VIEW))]
Operator = Annotated[AuthContext, Depends(_signed_in(LOGISTICS_AUDIT_OPERATE))]
Administrator = Annotated[AuthContext, Depends(_signed_in(LOGISTICS_AUDIT_ADMIN))]


def request_language(request: Request) -> Language:
    return platform_language(request)


def module_settings(request: Request, auth: AuthContext) -> Settings:
    """The module's settings, acting as the signed-in person."""
    configured: Settings = getattr(request.app.state, "logistics_audit_settings", None) or (
        get_settings()
    )
    return configured.acting(auth.actor(request))


def sessions(request: Request) -> sessionmaker[Session]:
    factory: sessionmaker[Session] = request.app.state.sessions
    return factory
