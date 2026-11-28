"""Sign-in, second factor, one-time links, TOTP enrolment, sign-out (SECURITY §3, §3.1, D-54).

Every credential check: reserve the per-IP attempt first (own transaction), lock the user row,
refuse while locked, then check; every failure is counted and journalled with its reason, never
with the password, code or token.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.auth import service
from app.core.auth.deps import (
    DB,
    SESSION_COOKIE,
    AuthContext,
    Enrollment,
    LoggedIn,
    PendingMfa,
    Public,
    Write,
    WritePublic,
    anonymous_actor,
    client_ip,
    policy_of,
)
from app.core.auth.models import SessionState, TokenKind, User
from app.core.security import passwords, totp
from app.core.types import utc_now
from app.core.web import pages
from app.core.web.forms import AccessForm, CodeForm, EmptyForm, LoginForm

router = APIRouter()


def keyring(request: Request) -> totp.KeyRing:
    ring: totp.KeyRing = request.app.state.keyring
    return ring


def password_errors(password: str, confirm: str, login: str) -> list[str]:
    problems = [f"ui.password.{p.value}" for p in passwords.password_problems(password, login)]
    if password != confirm:
        problems.append("ui.password.mismatch")
    return problems


def reserve_ip_quota(request: Request) -> bool:
    """Reserve one authentication attempt for the client IP (shared by all credential forms).

    A dependency, declared before the authentication dependency of the route: the reservation
    takes its own short pool connection and returns it before the request's session takes one,
    so a request never holds a connection while waiting for a second (a full pool cannot
    deadlock). The route enumerator test checks the order.
    """
    return service.reserve_ip_attempt(request.app.state.sessions, client_ip(request))


reserve_ip_quota.kts_ip_quota = True  # type: ignore[attr-defined]
IpQuota = Annotated[bool, Depends(reserve_ip_quota)]


def ip_quota_ok(request: Request, db: Session, reserved: bool) -> bool:
    """True when the attempt was reserved; otherwise the refusal is journalled."""
    if reserved:
        return True
    journal.write(
        db,
        anonymous_actor(request),
        module="core",
        action="auth.rate_limited",
        outcome="denied",
        details={"scope": "ip"},
    )
    return False


def fail(db: Session, actor: Actor, user: User, action: str, reason: str) -> None:
    """Count and journal a failed credential check of a known user (row already locked)."""
    service.register_failure(db, actor, user)
    journal.write(
        db,
        actor,
        module="core",
        action=action,
        outcome="failure",
        object_type="user",
        object_id=user.id,
        details={"reason": reason},
    )


def back_to_login(db: Session, user_id: int) -> Response:
    service.revoke_sessions(db, user_id)
    response = pages.redirect("/login")
    pages.clear_session_cookie(response)
    return response


def stale_session() -> Response:
    """The session changed under a parallel request with the same cookie (its token was
    rotated): this request does nothing and leaves the winner's session alone, the cookie too.
    The browser may receive this answer after the winner's: a cookie deletion here would drop
    the winner's new token. The redirect lets the next page find the right step."""
    return pages.redirect("/")


# --- password


@router.get("/login")
def login_page(request: Request, _: Public) -> Response:
    pages.ensure_prelogin_csrf(request)
    return pages.render(request, "login.html", notice=request.query_params.get("notice"))


@router.post("/login")
def login_submit(
    request: Request,
    db: DB,
    _w: WritePublic,
    _a: Public,
    quota: IpQuota,
    data: Annotated[LoginForm, Form()],
) -> Response:
    pages.ensure_prelogin_csrf(request)
    if not ip_quota_ok(request, db, quota):
        return pages.render(request, "login.html", status_code=429, error="ui.login.rate_limited")
    user = service.find_user(db, data.login, lock=True)
    ok = service.check_password(user, data.password)
    if user is None:
        journal.write(
            db,
            anonymous_actor(request),
            module="core",
            action="auth.login",
            outcome="failure",
            details={"reason": "unknown_login"},
        )
    else:
        actor = anonymous_actor(request, user.login)
        if service.is_locked(user):
            journal.write(
                db,
                actor,
                module="core",
                action="auth.login",
                outcome="failure",
                object_type="user",
                object_id=user.id,
                details={"reason": "locked"},
            )
            ok = False
        elif not ok:
            fail(db, actor, user, "auth.login", "bad_password")
        elif not user.totp_secret_enc:
            journal.write(
                db,
                actor,
                module="core",
                action="auth.login",
                outcome="failure",
                object_type="user",
                object_id=user.id,
                details={"reason": "no_second_factor"},
            )
            ok = False
    if user is None or not ok:
        # One message for every failure: unknown login, wrong password, lock, no 2FA.
        return pages.render(request, "login.html", status_code=401, error="ui.login.failed")
    service.refresh_hash_if_needed(user, data.password)
    _record, raw = service.start_session(
        db,
        user,
        SessionState.PENDING_MFA,
        client_ip(request),
        request.headers.get("user-agent"),
        policy_of(request),
    )
    response = pages.redirect("/login/mfa")
    pages.set_session_cookie(response, raw)
    return response


# --- second factor


@router.get("/login/mfa")
def mfa_page(request: Request, auth: PendingMfa) -> Response:
    return pages.render(request, "login_mfa.html")


@router.post("/login/mfa")
def mfa_submit(
    request: Request,
    db: DB,
    _w: Write,
    quota: IpQuota,
    auth: PendingMfa,
    data: Annotated[CodeForm, Form()],
) -> Response:
    if not ip_quota_ok(request, db, quota):
        return pages.render(
            request, "login_mfa.html", status_code=429, error="ui.login.rate_limited"
        )
    user = service.lock_user(db, auth.user.id)
    if user is None or not user.is_active:
        return back_to_login(db, auth.user.id)
    record = service.relock_session(db, auth.session, request.cookies.get(SESSION_COOKIE))
    if record is None or record.state != SessionState.PENDING_MFA.value:
        return stale_session()
    actor = auth.actor(request)
    policy = policy_of(request)
    if service.is_locked(user):
        return back_to_login(db, user.id)
    if service.verify_totp(user, data.code, keyring(request)):
        raw = service.complete_login(db, actor, record, user, "totp", policy)
        response = pages.redirect("/?welcome=1")
        pages.set_session_cookie(response, raw)
        return response
    if service.use_recovery_code(db, user, data.code):
        # A recovery code signs in once; a new TOTP must be enrolled before anything else.
        raw = service.complete_login(
            db, actor, record, user, "recovery_code", policy, state=SessionState.ENROLLMENT
        )
        service.begin_enrollment(record, keyring(request))
        response = pages.redirect("/account/mfa/enroll")
        pages.set_session_cookie(response, raw)
        return response
    fail(db, actor, user, "auth.mfa", "bad_code")
    if service.is_locked(user):
        return back_to_login(db, user.id)
    return pages.render(request, "login_mfa.html", status_code=401, error="ui.mfa.failed")


# --- one-time links


@router.get("/access/{token}")
def access_page(request: Request, db: DB, _: Public, token: str) -> Response:
    pages.ensure_prelogin_csrf(request)
    found, state = service.inspect_token(db, token, lock=False)
    if found is not None and state is not service.TokenState.VALID:
        # Opening an expired or used link is journalled for its user (SECURITY §3.1, item 4).
        # The page shows no form, so no POST follows; a GET changes nothing in the request's
        # transaction, the event goes in its own. It is not counted as a failure: only a
        # submitted credential is.
        user = db.get(User, found.user_id)
        login = user.login if user else "anonymous"
        user_id, kind = found.user_id, found.kind
        db.rollback()  # nothing to keep; frees the request's connection before the side write
        journal.write_separately(
            request.app.state.sessions,
            anonymous_actor(request, login),
            module="core",
            action="auth.token_used",
            outcome="failure",
            object_type="user",
            object_id=user_id,
            details={"reason": state.value, "kind": kind, "step": "opened"},
        )
        return pages.render(request, "access.html", status_code=404, invalid=True)
    if found is None or state is not service.TokenState.VALID:
        return pages.render(request, "access.html", status_code=404, invalid=True)
    return pages.render(request, "access.html", kind=found.kind, token=token)


@router.post("/access/{token}")
def access_submit(
    request: Request,
    db: DB,
    _w: WritePublic,
    _a: Public,
    quota: IpQuota,
    token: str,
    data: Annotated[AccessForm, Form()],
) -> Response:
    pages.ensure_prelogin_csrf(request)
    if not ip_quota_ok(request, db, quota):
        return pages.render(request, "access.html", status_code=429, invalid=True)
    found, state = service.inspect_token(db, token, lock=True)
    if found is None or state is not service.TokenState.VALID:
        # The answer is the same for every case; the journal keeps the reason, never the token.
        user = service.lock_user(db, found.user_id) if found is not None else None
        actor = anonymous_actor(request, user.login if user else "anonymous")
        if user is not None and state in (service.TokenState.EXPIRED, service.TokenState.USED):
            fail(db, actor, user, "auth.token_used", state.value)
        else:
            journal.write(
                db,
                actor,
                module="core",
                action="auth.token_used",
                outcome="failure",
                details={"reason": state.value},
            )
        return pages.render(request, "access.html", status_code=404, invalid=True)
    user = service.lock_user(db, found.user_id)
    assert user is not None
    actor = anonymous_actor(request, user.login)
    kind = TokenKind(found.kind)
    policy = policy_of(request)
    if service.is_locked(user):
        journal.write(
            db,
            actor,
            module="core",
            action="auth.token_used",
            outcome="failure",
            object_type="user",
            object_id=user.id,
            details={"reason": "locked"},
        )
        return pages.render(
            request,
            "access.html",
            status_code=401,
            kind=found.kind,
            token=token,
            errors=["ui.login.failed"],
        )

    if kind is TokenKind.MFA_ENROLLMENT:
        if not service.check_password(user, data.password):
            fail(db, actor, user, "auth.token_used", "bad_password")
            return pages.render(
                request,
                "access.html",
                status_code=401,
                kind=found.kind,
                token=token,
                errors=["ui.login.failed"],
            )
        service.consume_token(found)
        service.clear_second_factor(db, user)
        service.revoke_sessions(db, user.id)
    else:
        problems = password_errors(data.password, data.confirm, user.login)
        if problems:
            return pages.render(
                request,
                "access.html",
                status_code=422,
                kind=found.kind,
                token=token,
                errors=problems,
            )
        service.consume_token(found)
        service.set_password(db, user, data.password)
        service.revoke_sessions(db, user.id)
        journal.write(
            db,
            actor,
            module="core",
            action="auth.password_changed",
            object_type="user",
            object_id=user.id,
            details={"method": kind.value},
        )
    journal.write(
        db,
        actor,
        module="core",
        action="auth.token_used",
        object_type="user",
        object_id=user.id,
        details={"kind": kind.value},
    )

    if kind is TokenKind.PASSWORD_RESET:
        # The TOTP stays: the user signs in normally with the new password and the code.
        return pages.redirect("/login?notice=password_set")
    # Account setup or MFA reset: a new TOTP is enrolled now, before any other access.
    record, raw = service.start_session(
        db,
        user,
        SessionState.ENROLLMENT,
        client_ip(request),
        request.headers.get("user-agent"),
        policy,
    )
    service.begin_enrollment(record, keyring(request))
    response = pages.redirect("/account/mfa/enroll")
    pages.set_session_cookie(response, raw)
    return response


# --- enrolment


def enroll_view(
    request: Request, auth: AuthContext, status_code: int = 200, **extra: object
) -> Response:
    secret = service.pending_secret(auth.session, keyring(request))
    if secret is None:
        return pages.redirect("/account")
    uri = totp.provisioning_uri(secret, auth.login)
    return pages.render(
        request,
        "enroll.html",
        status_code=status_code,
        qr=totp.qr_data_uri(uri),
        secret=totp.grouped(secret),
        **extra,
    )


@router.get("/account/mfa/enroll")
def enroll_page(request: Request, auth: Enrollment) -> Response:
    return enroll_view(request, auth)


@router.post("/account/mfa/enroll")
def enroll_submit(
    request: Request,
    db: DB,
    _w: Write,
    quota: IpQuota,
    auth: Enrollment,
    data: Annotated[CodeForm, Form()],
) -> Response:
    # The code is a credential like any other: IP quota, lock, failure count (SECURITY §3).
    if not ip_quota_ok(request, db, quota):
        return enroll_view(request, auth, 429, error="ui.login.rate_limited")
    user = service.lock_user(db, auth.user.id)
    if user is None or not user.is_active:
        return back_to_login(db, auth.user.id)
    record = service.relock_session(db, auth.session, request.cookies.get(SESSION_COOKIE))
    if record is None:
        # A parallel request with the same cookie finished first: this one changes nothing.
        return stale_session()
    actor = auth.actor(request)
    if service.is_locked(user):
        journal.write(
            db,
            actor,
            module="core",
            action="auth.mfa",
            outcome="failure",
            object_type="user",
            object_id=user.id,
            details={"reason": "locked"},
        )
        return back_to_login(db, user.id)
    if service.pending_secret(record, keyring(request)) is None:
        return pages.redirect("/account")
    codes = service.confirm_enrollment(db, actor, record, user, data.code, keyring(request))
    if codes is None:
        fail(db, actor, user, "auth.mfa", "enrolment_code_mismatch")
        if service.is_locked(user):
            return back_to_login(db, user.id)
        return enroll_view(request, auth, 401, error="ui.mfa.failed")
    policy = policy_of(request)
    if record.state == SessionState.ENROLLMENT.value and record.mfa_at is None:
        # Account setup or MFA reset by link: the sign-in completes now.
        raw = service.complete_login(db, actor, record, user, "enrollment", policy)
    elif record.state == SessionState.ENROLLMENT.value:
        # Signed in with a recovery code: the session becomes a full one, with the full term.
        raw = service.rotate(record, SessionState.ACTIVE, policy, extend=True)
    else:
        # A factor change inside an active session: new token, same absolute expiry (§4).
        raw = service.rotate(record, SessionState.ACTIVE, policy, extend=False)
    response = pages.render(request, "recovery_codes.html", codes=codes)
    pages.set_session_cookie(response, raw)
    return response


# --- sign-out


@router.post("/logout")
def logout(
    request: Request, db: DB, _w: Write, auth: LoggedIn, _data: Annotated[EmptyForm, Form()]
) -> Response:
    auth.session.revoked_at = utc_now()
    journal.write(
        db,
        auth.actor(request),
        module="core",
        action="auth.logout",
        object_type="user",
        object_id=auth.user.id,
    )
    response = pages.redirect("/login")
    pages.clear_session_cookie(response)
    return response
