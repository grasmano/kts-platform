"""The user's own account: last login, password, sessions, TOTP and recovery codes (D-54).

Re-confirmations (current password, current code) follow the sign-in rules: per-IP quota,
the user row locked, refused while the account is locked, every failure counted.
"""

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.audit import journal
from app.core.auth import service
from app.core.auth.deps import DB, AuthContext, LoggedIn, Write, policy_of
from app.core.auth.models import SessionState, User, UserSession
from app.core.types import utc_now
from app.core.web import pages
from app.core.web.auth_routes import IpQuota, fail, ip_quota_ok, keyring, password_errors
from app.core.web.forms import PasswordChangeForm, ReconfirmForm, SessionEndForm

router = APIRouter()


def account_page(
    request: Request, db: Session, auth: AuthContext, status_code: int = 200, **extra: object
) -> Response:
    sessions = service.active_sessions(db, auth.user.id, policy_of(request))
    previous_at, previous_ip, failures = service.last_login_view(auth.session)
    return pages.render(
        request,
        "account.html",
        status_code=status_code,
        sessions=sessions,
        current_session_id=auth.session.id,
        previous_at=previous_at,
        previous_ip=previous_ip,
        failures=failures,
        roles=service.role_keys_for(db, auth.user.id),
        **extra,
    )


@router.get("/account")
def account(request: Request, db: DB, auth: LoggedIn) -> Response:
    return account_page(request, db, auth)


def reconfirm_user(
    request: Request, db: Session, auth: AuthContext, quota: bool
) -> tuple[User | None, str | None]:
    """The locked user row, or the error to show (quota or lock)."""
    if not ip_quota_ok(request, db, quota):
        return None, "ui.login.rate_limited"
    user = service.lock_user(db, auth.user.id)
    if user is None or not user.is_active:
        return None, "ui.account.confirm_failed"
    if service.is_locked(user):
        journal.write(
            db,
            auth.actor(request),
            module="core",
            action="auth.mfa",
            outcome="failure",
            object_type="user",
            object_id=user.id,
            details={"reason": "locked"},
        )
        return None, "ui.account.locked"
    return user, None


@router.post("/account/password")
def change_password(
    request: Request,
    db: DB,
    _w: Write,
    quota: IpQuota,
    auth: LoggedIn,
    data: Annotated[PasswordChangeForm, Form()],
) -> Response:
    actor = auth.actor(request)
    user, error = reconfirm_user(request, db, auth, quota)
    if user is None:
        status = 429 if error == "ui.login.rate_limited" else 401
        return account_page(request, db, auth, status, password_errors=[error])
    if not service.check_password(user, data.current):
        fail(db, actor, user, "auth.password_changed", "current_password_wrong")
        return account_page(request, db, auth, 401, password_errors=["ui.account.current_wrong"])
    service.register_success(user)  # inside a signed-in session: the run of failures ends
    problems = password_errors(data.password, data.confirm, user.login)
    if problems:
        return account_page(request, db, auth, 422, password_errors=problems)
    service.set_password(db, user, data.password)
    ended = service.revoke_sessions(db, user.id, except_id=auth.session.id)
    # A new token for this browser too: a copy of the old cookie stops working (SECURITY §4).
    raw = service.rotate(auth.session, SessionState.ACTIVE, policy_of(request), extend=False)
    journal.write(
        db,
        actor,
        module="core",
        action="auth.password_changed",
        object_type="user",
        object_id=user.id,
        details={"method": "self"},
    )
    journal.write(
        db,
        actor,
        module="core",
        action="auth.session_ended",
        object_type="user",
        object_id=user.id,
        details={"scope": "others", "count": ended},
    )
    response = account_page(request, db, auth, notice="ui.account.password_changed")
    pages.set_session_cookie(response, raw)
    return response


@router.post("/account/sessions/end")
def end_sessions(
    request: Request,
    db: DB,
    _w: Write,
    auth: LoggedIn,
    data: Annotated[SessionEndForm, Form()],
) -> Response:
    if data.session_id == "others":
        count = service.revoke_sessions(db, auth.user.id, except_id=auth.session.id)
        scope = "others"
    else:
        target = int(data.session_id)
        own = {s.id for s in service.active_sessions(db, auth.user.id, policy_of(request))}
        # Only the user's own sessions, and not the current one (that is sign-out).
        if target not in own or target == auth.session.id:
            return account_page(request, db, auth, 404)
        record = db.get(UserSession, target)
        assert record is not None
        record.revoked_at = utc_now()
        count, scope = 1, "one"
    journal.write(
        db,
        auth.actor(request),
        module="core",
        action="auth.session_ended",
        object_type="user",
        object_id=auth.user.id,
        details={"scope": scope, "count": count},
    )
    return account_page(request, db, auth, notice="ui.account.sessions_ended")


def second_factor_confirmed(
    request: Request, db: Session, auth: AuthContext, quota: bool, password: str, code: str
) -> tuple[User | None, str | None]:
    user, error = reconfirm_user(request, db, auth, quota)
    if user is None:
        return None, error
    ok = service.check_password(user, password) and service.verify_totp(
        user, code, keyring(request)
    )
    if not ok:
        fail(db, auth.actor(request), user, "auth.mfa", "reconfirm_failed")
        return None, "ui.account.confirm_failed"
    service.register_success(user)
    return user, None


@router.post("/account/mfa/reenroll")
def reenroll(
    request: Request,
    db: DB,
    _w: Write,
    quota: IpQuota,
    auth: LoggedIn,
    data: Annotated[ReconfirmForm, Form()],
) -> Response:
    user, error = second_factor_confirmed(request, db, auth, quota, data.password, data.code)
    if user is None:
        return account_page(request, db, auth, 401, mfa_errors=[error])
    service.begin_enrollment(auth.session, keyring(request))
    return pages.redirect("/account/mfa/enroll")


@router.post("/account/mfa/codes")
def new_codes(
    request: Request,
    db: DB,
    _w: Write,
    quota: IpQuota,
    auth: LoggedIn,
    data: Annotated[ReconfirmForm, Form()],
) -> Response:
    user, error = second_factor_confirmed(request, db, auth, quota, data.password, data.code)
    if user is None:
        return account_page(request, db, auth, 401, mfa_errors=[error])
    codes = service.issue_recovery_codes(db, user)
    ended = service.revoke_sessions(db, user.id, except_id=auth.session.id)
    raw = service.rotate(auth.session, SessionState.ACTIVE, policy_of(request), extend=False)
    actor = auth.actor(request)
    journal.write(
        db,
        actor,
        module="core",
        action="auth.recovery_codes_issued",
        object_type="user",
        object_id=user.id,
        details={"count": len(codes)},
    )
    journal.write(
        db,
        actor,
        module="core",
        action="auth.session_ended",
        object_type="user",
        object_id=user.id,
        details={"scope": "others", "count": ended},
    )
    response = pages.render(request, "recovery_codes.html", codes=codes)
    pages.set_session_cookie(response, raw)
    return response
