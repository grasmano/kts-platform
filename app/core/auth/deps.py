"""FastAPI dependencies: database session, authentication, permissions, CSRF (SECURITY §4, §5, §7).

Every route declares its access through ``access(...)`` / ``require(...)``; the dependency carries
a ``kts_access`` marker, and the route enumerator test fails for a route without one. Every
non-GET route also depends on ``csrf_protect`` (marker ``kts_write``); GET routes must not.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import DetachedInstanceError, ObjectDeletedError
from starlette.concurrency import run_in_threadpool

from app.core.audit.journal import Actor
from app.core.auth import service
from app.core.auth.models import SessionState, User, UserSession
from app.core.config import Settings
from app.core.db import session_scope
from app.core.security import tokens

SESSION_COOKIE = "__Host-kts_session"
PRELOGIN_CSRF_COOKIE = "__Host-kts_csrf"
CSRF_FIELD = "csrf_token"
CSRF_HEADER = "x-csrf-token"
TOUCH_KEY = "kts.touch_session"


class NotAuthenticated(Exception):
    """No usable session. ``step`` is where a live session in another sign-in step continues."""

    def __init__(self, step: str | None = None) -> None:
        super().__init__(step or "login")
        self.step = step


# Where a session in each sign-in state continues.
STEP_PAGES = {
    SessionState.PENDING_MFA.value: "/login/mfa",
    SessionState.ENROLLMENT.value: "/account/mfa/enroll",
    SessionState.ACTIVE.value: "/",
}


class Forbidden(Exception):
    """A missing permission. The exception handler journals it, after the request's database
    session has been closed: the denial never waits for a second pool connection while the
    request still holds one."""

    def __init__(self, permission: str, actor: Actor | None = None) -> None:
        super().__init__(permission)
        self.permission = permission
        self.actor = actor


class CsrfFailed(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class AuthContext:
    user: User
    session: UserSession
    permissions: frozenset[str]
    # Plain copies for rendering: a rollback (403, error) expires the ORM objects above.
    user_id: int = 0
    login: str = ""
    display_name: str = ""
    state: str = ""
    csrf: str = ""

    def has(self, permission: str) -> bool:
        return permission in self.permissions

    def current_csrf(self) -> str:
        """The session's CSRF token, also after a rotation in this request."""
        try:
            self.csrf = self.session.csrf_token
        except (DetachedInstanceError, ObjectDeletedError):
            pass
        return self.csrf

    def actor(self, request: Request) -> Actor:
        return Actor(
            user_id=self.user.id,
            login=self.user.login,
            ip=client_ip(request),
            request_id=getattr(request.state, "request_id", None),
        )


def settings_of(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def policy_of(request: Request) -> service.SessionPolicy:
    settings = settings_of(request)
    return service.SessionPolicy(
        idle=timedelta(minutes=settings.session_idle_minutes),
        absolute=timedelta(hours=settings.session_absolute_hours),
    )


def client_ip(request: Request) -> str:
    return (request.client.host if request.client else "unknown")[:45]


def anonymous_actor(request: Request, login: str = "anonymous") -> Actor:
    return Actor(
        user_id=None,
        login=login,
        ip=client_ip(request),
        request_id=getattr(request.state, "request_id", None),
    )


def get_db(request: Request) -> Iterator[Session]:
    factory: sessionmaker[Session] = request.app.state.sessions
    with session_scope(factory) as session:
        yield session
        # The session's "last seen" is written last, after every row lock the request took:
        # an earlier write would lock the session row before the user row and break the lock
        # order user -> session that credential checks and the TOTP commands rely on.
        record = session.info.pop(TOUCH_KEY, None)
        if isinstance(record, UserSession):
            service.touch(record)


# scope="function": the transaction commits before the response is sent, so a client never gets
# a confirmation (new cookie, recovery codes) of work the database did not keep.
DB = Annotated[Session, Depends(get_db, scope="function")]


def _context(request: Request, db: Session, states: set[SessionState]) -> AuthContext:
    record = service.load_session(db, request.cookies.get(SESSION_COOKIE), policy_of(request))
    if record is None:
        db.commit()  # keep the revocation of an expired session
        raise NotAuthenticated
    if SessionState(record.state) not in states:
        raise NotAuthenticated(STEP_PAGES[record.state])
    user = db.get(User, record.user_id)
    if user is None or not user.is_active:
        service.revoke_sessions(db, record.user_id)
        db.commit()
        raise NotAuthenticated
    db.info[TOUCH_KEY] = record  # written at the end of the request (get_db)
    permissions = (
        service.permissions_for(db, user.id)
        if record.state == SessionState.ACTIVE.value
        else frozenset()
    )
    context = AuthContext(
        user=user,
        session=record,
        permissions=permissions,
        user_id=user.id,
        login=user.login,
        display_name=user.display_name,
        state=record.state,
        csrf=record.csrf_token,
    )
    request.state.auth = context
    return context


def access(
    kind: str, permission: str | None = None
) -> Callable[[Request, Session], AuthContext | None]:
    """The access rule of a route. ``kind``: public, pending_mfa, enrollment, authenticated,
    permission (with ``permission``)."""
    marker = f"permission:{permission}" if kind == "permission" else kind

    def dependency(request: Request, db: DB) -> AuthContext | None:
        if kind == "public":
            return None
        if kind == "pending_mfa":
            return _context(request, db, {SessionState.PENDING_MFA})
        if kind == "enrollment":
            return _context(request, db, {SessionState.ENROLLMENT, SessionState.ACTIVE})
        context = _context(request, db, {SessionState.ACTIVE})
        if kind == "permission" and permission is not None and not context.has(permission):
            raise Forbidden(permission, context.actor(request))
        return context

    dependency.kts_access = marker  # type: ignore[attr-defined]
    dependency.__name__ = f"access_{marker.replace(':', '_').replace('.', '_')}"
    return dependency


def require(permission: str) -> Callable[[Request, Session], AuthContext | None]:
    return access("permission", permission)


def require_any(
    area: str, permissions: Callable[[], frozenset[str]]
) -> Callable[[Request, Session], AuthContext]:
    """Any one of the permissions of an area, read at request time (the settings screen: modules
    register their sections after the routes are built). Marker ``any:<area>``; a refusal is
    journalled with the area's name."""

    def dependency(request: Request, db: DB) -> AuthContext:
        context = _context(request, db, {SessionState.ACTIVE})
        if not context.permissions & permissions():
            raise Forbidden(area, context.actor(request))
        return context

    dependency.kts_access = f"any:{area}"  # type: ignore[attr-defined]
    dependency.__name__ = f"access_any_{area}"
    return dependency


def same_origin(request: Request) -> tuple[bool, str]:
    expected = settings_of(request).public_origin.rstrip("/")
    origin = request.headers.get("origin")
    if origin is not None:
        return origin.rstrip("/") == expected, "origin"
    referer = request.headers.get("referer")
    if referer is not None:
        return referer == expected or referer.startswith(expected + "/"), "referer"
    return False, "no_origin"


async def _sent_token(request: Request) -> str | None:
    sent = request.headers.get(CSRF_HEADER)
    if sent is None and request.headers.get("content-type", "").startswith(
        ("application/x-www-form-urlencoded", "multipart/form-data")
    ):
        form = await request.form()
        value = form.get(CSRF_FIELD)
        sent = value if isinstance(value, str) else None
    return sent


async def csrf_session(request: Request) -> None:
    """Forms of a signed-in session: own Origin/Referer and the session's token (SECURITY §7)."""
    ok, how = same_origin(request)
    if not ok:
        raise CsrfFailed(how)
    # The database lookup is synchronous: run it off the event loop.
    expected = await run_in_threadpool(_session_csrf, request)
    if not expected:
        # No usable session: the request is refused as not signed in (S01: 401 or the sign-in
        # page), before anything runs. A foreign origin is refused above as CSRF (S05).
        raise NotAuthenticated
    sent = await _sent_token(request)
    if not sent or not tokens.same(sent, expected):
        raise CsrfFailed("token")


async def csrf_session_header(request: Request) -> None:
    """``csrf_session`` with the token from the header only, for upload routes: the body is never
    read to find a token, so the route checks the declared length and the permission before the
    form is parsed once, with its own limits (SECURITY_BASELINE §8). The module's scripts send the
    header; a form without it is refused."""
    ok, how = same_origin(request)
    if not ok:
        raise CsrfFailed(how)
    expected = await run_in_threadpool(_session_csrf, request)
    if not expected:
        raise NotAuthenticated
    sent = request.headers.get(CSRF_HEADER)
    if not sent or not tokens.same(sent, expected):
        raise CsrfFailed("token")


async def csrf_public(request: Request) -> None:
    """Forms shown before sign-in (login, one-time links): own Origin/Referer and the
    double-submit cookie the page set. The same source is used to render and to check."""
    ok, how = same_origin(request)
    if not ok:
        raise CsrfFailed(how)
    sent = await _sent_token(request)
    expected = request.cookies.get(PRELOGIN_CSRF_COOKIE)
    if not sent or not expected or not tokens.same(sent, expected):
        raise CsrfFailed("token")


def _session_csrf(request: Request) -> str | None:
    factory: sessionmaker[Session] = request.app.state.sessions
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw or len(raw) > 128:
        return None
    with factory() as db:
        record = service.load_session(db, raw, policy_of(request))
        return record.csrf_token if record is not None else None


csrf_session.kts_write = "session"  # type: ignore[attr-defined]
csrf_public.kts_write = "public"  # type: ignore[attr-defined]
csrf_session_header.kts_write = "session"  # type: ignore[attr-defined]

Write = Annotated[None, Depends(csrf_session)]
WriteUpload = Annotated[None, Depends(csrf_session_header)]
WritePublic = Annotated[None, Depends(csrf_public)]
Public = Annotated[None, Depends(access("public"))]
PendingMfa = Annotated[AuthContext, Depends(access("pending_mfa"))]
Enrollment = Annotated[AuthContext, Depends(access("enrollment"))]
LoggedIn = Annotated[AuthContext, Depends(access("authenticated"))]
