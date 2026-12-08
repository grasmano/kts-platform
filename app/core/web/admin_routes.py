"""Administration: users and roles, journal, settings, technical errors (SECURITY §3-§5, §11).

Every route needs its own core permission; the settings screen opens with the permission of any
of its sections and shows only those sections, and a change is checked against the permission of
the setting's own section (D-63). The administrator never sees or sets a password:
new users and password resets get a one-time link (D-54); MFA resets get an enrolment link and
cannot be applied to oneself (§3.1). Names of people are not copied into the journal: a change
of a display name is recorded as "changed" (SECURITY §11.1, personal data).
"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Form, Path, Query, Request
from fastapi.responses import Response
from sqlalchemy import Select, select

from app.core import settings_store
from app.core.audit import journal
from app.core.audit.models import AuditLog
from app.core.auth import service
from app.core.auth.deps import DB, AuthContext, Forbidden, Write, policy_of, require, require_any
from app.core.auth.models import AuthToken, TokenKind, User
from app.core.auth.permissions import CORE_AUDIT_LOG, CORE_INTEGRATIONS, CORE_USERS
from app.core.files import xlsx_bytes
from app.core.jobs.models import JobRun, JobStatus
from app.core.settings_store import InvalidSettingValue, change
from app.core.types import utc_now
from app.core.web import pages
from app.core.web.forms import (
    AuditExportForm,
    EmptyForm,
    NewUserForm,
    ReasonForm,
    RolesForm,
    SettingForm,
    UserForm,
)
from app.core.web.pages import BUSINESS_TZ

router = APIRouter(prefix="/admin")

UsersAdmin = Annotated[AuthContext, Depends(require(CORE_USERS))]
AuditReader = Annotated[AuthContext, Depends(require(CORE_AUDIT_LOG))]
SettingsArea = Annotated[
    AuthContext, Depends(require_any("settings", settings_store.area_permissions))
]
IntegrationsAdmin = Annotated[AuthContext, Depends(require(CORE_INTEGRATIONS))]

AUDIT_PAGE: Final = 100
AUDIT_EXPORT_LIMIT: Final = 5000
OUTCOMES: Final = ("success", "failure", "denied")


def link_for(request: Request, raw_token: str) -> str:
    origin = request.app.state.settings.public_origin.rstrip("/")
    return f"{origin}/access/{raw_token}"


def not_found(request: Request) -> Response:
    return pages.render(request, "error.html", status_code=404, code="E1002")


# --- users


@router.get("/users")
def users(request: Request, db: DB, auth: UsersAdmin) -> Response:
    rows = db.scalars(select(User).order_by(User.login)).all()
    roles = {user.id: service.role_keys_for(db, user.id) for user in rows}
    return pages.render(
        request,
        "admin_users.html",
        users=rows,
        roles=roles,
        locked={u.id: service.is_locked(u) for u in rows},
    )


@router.get("/users/new")
def new_user_page(request: Request, db: DB, auth: UsersAdmin) -> Response:
    return pages.render(request, "admin_user_new.html", all_roles=service.all_roles(db))


@router.post("/users")
def create_user(
    request: Request,
    db: DB,
    _w: Write,
    auth: UsersAdmin,
    data: Annotated[NewUserForm, Form()],
) -> Response:
    def again(status: int, error: str) -> Response:
        return pages.render(
            request,
            "admin_user_new.html",
            status_code=status,
            all_roles=service.all_roles(db),
            error=error,
        )

    try:
        login_value = service.normalise_login(data.login)
    except service.InvalidLogin:
        return again(422, "ui.admin.login_invalid")
    if db.scalars(select(User).where(User.login == login_value)).first():
        return again(409, "ui.admin.login_taken")
    try:
        user, raw = service.create_user(
            db, auth.actor(request), login_value, data.display_name, data.roles
        )
    except service.UnknownRole:
        return again(422, "ui.admin.role_unknown")
    return pages.render(
        request,
        "admin_link.html",
        user=user,
        link=link_for(request, raw),
        kind=TokenKind.ACCOUNT_SETUP.value,
    )


def user_card(
    request: Request, db: Any, user: User, status_code: int = 200, **extra: Any
) -> Response:
    pending = db.scalars(
        select(AuthToken).where(
            AuthToken.user_id == user.id,
            AuthToken.used_at.is_(None),
            AuthToken.expires_at > utc_now(),
        )
    ).all()
    return pages.render(
        request,
        "admin_user.html",
        status_code=status_code,
        user=user,
        user_roles=service.role_keys_for(db, user.id),
        all_roles=service.all_roles(db),
        sessions=service.active_sessions(db, user.id, policy_of(request)),
        locked=service.is_locked(user),
        pending_tokens=pending,
        **extra,
    )


@router.get("/users/{user_id}")
def user_page(request: Request, db: DB, auth: UsersAdmin, user_id: int) -> Response:
    user = db.get(User, user_id)
    if user is None:
        return not_found(request)
    return user_card(request, db, user)


@router.post("/users/{user_id}")
def update_user(
    request: Request,
    db: DB,
    _w: Write,
    auth: UsersAdmin,
    user_id: int,
    data: Annotated[UserForm, Form()],
) -> Response:
    user = db.get(User, user_id)
    if user is None:
        return not_found(request)
    try:
        login_value = service.normalise_login(data.login)
    except service.InvalidLogin:
        return user_card(request, db, user, 422, error="ui.admin.login_invalid")
    taken = db.scalars(select(User).where(User.login == login_value, User.id != user.id)).first()
    if taken:
        return user_card(request, db, user, 409, error="ui.admin.login_taken")
    active = data.is_active == "on"
    if user.id == auth.user.id and not active:
        return user_card(request, db, user, 422, error="ui.admin.cannot_deactivate_self")
    display_name = data.display_name.strip()
    changed = []
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    if user.login != login_value:
        changed.append("login")
        before["login"], after["login"] = user.login, login_value
    if user.display_name != display_name:
        changed.append("display_name")  # the name itself is personal data: not journalled
    if user.is_active != active:
        changed.append("is_active")
        before["is_active"], after["is_active"] = user.is_active, active
    if changed:
        user.login, user.display_name, user.is_active = login_value, display_name, active
        user.updated_at = utc_now()
        if not active:
            service.revoke_sessions(db, user.id)
        journal.write(
            db,
            auth.actor(request),
            module="core",
            action="users.updated",
            object_type="user",
            object_id=user.id,
            details={"changed": changed, "before": before, "after": after},
        )
    return user_card(request, db, user, notice="ui.admin.saved")


@router.post("/users/{user_id}/roles")
def update_roles(
    request: Request,
    db: DB,
    _w: Write,
    auth: UsersAdmin,
    user_id: int,
    data: Annotated[RolesForm, Form()],
) -> Response:
    user = db.get(User, user_id)
    if user is None:
        return not_found(request)
    try:
        service.set_roles(db, auth.actor(request), user, data.roles)
    except service.UnknownRole:
        return user_card(request, db, user, 422, error="ui.admin.role_unknown")
    return user_card(request, db, user, notice="ui.admin.saved")


@router.post("/users/{user_id}/password-reset")
def password_reset(
    request: Request,
    db: DB,
    _w: Write,
    auth: UsersAdmin,
    user_id: int,
    data: Annotated[ReasonForm, Form()],
) -> Response:
    user = service.lock_for_token_change(db, user_id)
    if user is None or not user.is_active:
        return not_found(request)
    raw = service.issue_token(db, auth.actor(request), user, TokenKind.PASSWORD_RESET, data.reason)
    service.revoke_sessions(db, user.id)
    return pages.render(
        request,
        "admin_link.html",
        user=user,
        link=link_for(request, raw),
        kind=TokenKind.PASSWORD_RESET.value,
    )


@router.post("/users/{user_id}/mfa-reset")
def mfa_reset(
    request: Request,
    db: DB,
    _w: Write,
    auth: UsersAdmin,
    user_id: int,
    data: Annotated[ReasonForm, Form()],
) -> Response:
    user = service.lock_for_token_change(db, user_id)
    if user is None or not user.is_active:
        return not_found(request)
    actor = auth.actor(request)
    if user.id == auth.user.id:
        # One's own second factor is reset by another administrator or the server CLI (§3.1).
        journal.write(
            db,
            actor,
            module="core",
            action="auth.access_denied",
            outcome="denied",
            object_type="user",
            object_id=user.id,
            details={"reason": "own_mfa_reset", "method": request.method},
        )
        return user_card(request, db, user, 403, error="ui.admin.cannot_reset_own_mfa")
    service.clear_second_factor(db, user)
    service.revoke_sessions(db, user.id)
    journal.write(
        db,
        actor,
        module="core",
        action="auth.mfa",
        object_type="user",
        object_id=user.id,
        details={"reason": "admin_reset", "method": "reset"},
    )
    raw = service.issue_token(db, actor, user, TokenKind.MFA_ENROLLMENT, data.reason)
    return pages.render(
        request,
        "admin_link.html",
        user=user,
        link=link_for(request, raw),
        kind=TokenKind.MFA_ENROLLMENT.value,
    )


@router.post("/users/{user_id}/unlock")
def unlock(
    request: Request,
    db: DB,
    _w: Write,
    auth: UsersAdmin,
    user_id: int,
    _data: Annotated[EmptyForm, Form()],
) -> Response:
    user = db.get(User, user_id)
    if user is None:
        return not_found(request)
    service.unlock(db, auth.actor(request), user)
    return user_card(request, db, user, notice="ui.admin.saved")


@router.post("/users/{user_id}/sessions/end")
def end_user_sessions(
    request: Request,
    db: DB,
    _w: Write,
    auth: UsersAdmin,
    user_id: int,
    _data: Annotated[EmptyForm, Form()],
) -> Response:
    user = db.get(User, user_id)
    if user is None:
        return not_found(request)
    count = service.revoke_sessions(db, user.id)
    journal.write(
        db,
        auth.actor(request),
        module="core",
        action="auth.session_ended",
        object_type="user",
        object_id=user.id,
        details={"scope": "all", "count": count},
    )
    return user_card(request, db, user, notice="ui.admin.sessions_ended")


# --- journal


class BadDate(ValueError):
    pass


def parse_date(value: str | None) -> date | None:
    """An ISO date from a filter field. Empty: no filter. Impossible: an error, never a wider
    selection."""
    if not value:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise BadDate(value) from exc
    if parsed.year < 2000 or parsed >= date.max - timedelta(days=1):
        raise BadDate(value)
    return parsed


def local_day_start(day: date) -> datetime:
    """Midnight in Europe/Tallinn, in UTC: the journal shows Tallinn time, filters follow it."""
    return datetime.combine(day, time.min, BUSINESS_TZ).astimezone(UTC)


def audit_query(
    login: str | None,
    module: str | None,
    action: str | None,
    outcome: str | None,
    date_from: date | None,
    date_to: date | None,
) -> Select[tuple[AuditLog]]:
    query = select(AuditLog)
    if login:
        query = query.where(AuditLog.actor_login == login.strip().lower())
    if module:
        query = query.where(AuditLog.module == module)
    if action:
        query = query.where(AuditLog.action == action)
    if outcome in OUTCOMES:
        query = query.where(AuditLog.outcome == outcome)
    if date_from:
        query = query.where(AuditLog.occurred_at >= local_day_start(date_from))
    if date_to:
        query = query.where(AuditLog.occurred_at < local_day_start(date_to + timedelta(days=1)))
    return query.order_by(AuditLog.occurred_at.desc(), AuditLog.id.desc())


AuditLogin = Annotated[str, Query(max_length=64)]
AuditModule = Annotated[str, Query(max_length=32, pattern=r"^[a-z_]*$")]
AuditAction = Annotated[str, Query(max_length=64, pattern=r"^[a-z_.]*$")]
AuditOutcome = Annotated[str, Query(max_length=8, pattern=r"^(|success|failure|denied)$")]
AuditDate = Annotated[str, Query(max_length=10, pattern=r"^(|\d{4}-\d{2}-\d{2})$")]
AuditPage = Annotated[int, Query(ge=1, le=10_000)]


def filters_of(**values: str) -> dict[str, str]:
    return {
        k: values.get(k, "")
        for k in ("login", "module", "action", "outcome", "date_from", "date_to")
    }


@router.get("/audit")
def audit(
    request: Request,
    db: DB,
    auth: AuditReader,
    login: AuditLogin = "",
    module: AuditModule = "",
    action: AuditAction = "",
    outcome: AuditOutcome = "",
    date_from: AuditDate = "",
    date_to: AuditDate = "",
    page: AuditPage = 1,
) -> Response:
    filters = filters_of(
        login=login,
        module=module,
        action=action,
        outcome=outcome,
        date_from=date_from,
        date_to=date_to,
    )
    try:
        start, end = parse_date(date_from), parse_date(date_to)
    except BadDate:
        return pages.render(
            request,
            "admin_audit.html",
            status_code=422,
            rows=[],
            has_next=False,
            page=1,
            filters=filters,
            error="ui.audit.bad_date",
        )
    query = audit_query(login, module, action, outcome, start, end)
    rows = db.scalars(query.offset((page - 1) * AUDIT_PAGE).limit(AUDIT_PAGE + 1)).all()
    return pages.render(
        request,
        "admin_audit.html",
        rows=rows[:AUDIT_PAGE],
        has_next=len(rows) > AUDIT_PAGE,
        page=page,
        filters=filters,
    )


@router.post("/audit/export")
def audit_export(
    request: Request,
    db: DB,
    _w: Write,
    auth: AuditReader,
    data: Annotated[AuditExportForm, Form()],
) -> Response:
    filters = filters_of(**data.model_dump(exclude={"csrf_token"}))

    def refuse(status: int, error: str) -> Response:
        return pages.render(
            request,
            "admin_audit.html",
            status_code=status,
            rows=[],
            has_next=False,
            page=1,
            filters=filters,
            error=error,
        )

    try:
        start, end = parse_date(data.date_from), parse_date(data.date_to)
    except BadDate:
        return refuse(422, "ui.audit.bad_date")
    query = audit_query(data.login, data.module, data.action, data.outcome, start, end)
    rows = db.scalars(query.limit(AUDIT_EXPORT_LIMIT + 1)).all()
    if len(rows) > AUDIT_EXPORT_LIMIT:
        # Never a silently truncated audit extract: narrow the period or export in parts.
        return refuse(422, "ui.audit.too_many")
    header = [
        "occurred_at_utc",
        "login",
        "user_id",
        "module",
        "action",
        "outcome",
        "object_type",
        "object_id",
        "ip",
        "request_id",
        "details",
    ]
    data_rows = [
        [
            r.occurred_at.isoformat(),
            r.actor_login,
            r.actor_user_id,
            r.module,
            r.action,
            r.outcome,
            r.object_type,
            r.object_id,
            r.ip,
            r.request_id,
            str(r.details),
        ]
        for r in rows
    ]
    journal.write(
        db,
        auth.actor(request),
        module="core",
        action="audit.exported",
        details={"rows": len(data_rows), "filters": filters},
    )
    body = xlsx_bytes(header, data_rows, "audit_log")
    return Response(
        body,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": 'attachment; filename="audit_log.xlsx"',
            "Cache-Control": "no-store",
        },
    )


# --- settings


def settings_view(
    request: Request,
    db: Any,
    auth: AuthContext,
    section_key: str | None = None,
    status_code: int = 200,
    error: str | None = None,
) -> Response:
    """One section of the settings on its own page, with the other sections the person may act
    in as tabs (owner, UAT of Gate 5: a page per section, so a section can be shown or not by its
    rights). The settings screen itself opens the first of them: an overview was a needless
    step."""
    sections = settings_store.visible_sections(db, auth.permissions)
    if section_key is None:
        if not sections:
            raise Forbidden("settings", auth.actor(request))
        return pages.redirect(f"/admin/settings/{sections[0].section.key}")
    section = settings_store.SECTIONS.get(section_key)
    if section is None:
        return not_found(request)
    current = next((view for view in sections if view.section.key == section_key), None)
    if current is None:
        raise Forbidden(settings_store.section_permission(section), auth.actor(request))
    if status_code == 200 and not current.items and len(current.links) == 1:
        # Nothing to change here and one screen to go to: that screen, without a page between
        # (owner, UAT of Gate 5).
        return pages.redirect(current.links[0].path)
    return pages.render(
        request,
        "admin_settings.html",
        status_code=status_code,
        sections=sections,
        current=current,
        error=error,
    )


@router.get("/settings")
def settings_page(request: Request, db: DB, auth: SettingsArea) -> Response:
    return settings_view(request, db, auth)


@router.get("/settings/{section}")
def settings_section_page(
    request: Request,
    db: DB,
    auth: SettingsArea,
    section: Annotated[str, Path(max_length=64, pattern=r"^[a-z_]+$")],
) -> Response:
    return settings_view(request, db, auth, section)


@router.post("/settings/{key}")
def settings_change(
    request: Request,
    db: DB,
    _w: Write,
    auth: SettingsArea,
    key: Annotated[str, Path(max_length=64, pattern=r"^[a-z_.]+$")],
    data: Annotated[SettingForm, Form()],
) -> Response:
    item = settings_store.DEFINITIONS.get(key)
    if item is None:
        return not_found(request)
    permission = settings_store.change_permission(item)
    if not auth.has(permission):
        raise Forbidden(permission, auth.actor(request))
    try:
        changed = change(db, auth.actor(request), key, data.value, data.comment)
    except InvalidSettingValue:
        return settings_view(request, db, auth, item.section, 422, "ui.settings.invalid")
    if changed:
        db.commit()
        provider = getattr(request.app.state, "default_language_provider", None)
        if provider is not None and hasattr(provider, "invalidate"):
            provider.invalidate()
    return pages.redirect(f"/admin/settings/{item.section}")


# --- errors


@router.get("/errors")
def errors_page(request: Request, db: DB, auth: IntegrationsAdmin) -> Response:
    failed = db.scalars(
        select(JobRun)
        .where(JobRun.status == JobStatus.FAILED.value)
        .order_by(JobRun.finished_at.desc().nulls_last(), JobRun.id.desc())
        .limit(100)
    ).all()
    return pages.render(request, "admin_errors.html", jobs=failed)
