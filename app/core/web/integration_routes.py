"""Integrations → <integration>: credentials and rights marks (D-64, D-59, SECURITY_BASELINE §6).

Every change — new credentials, removal, a rights mark — needs ``core.integrations`` and the
administrator's current password and TOTP code in the same form, under the rules of every
re-confirmation (D-54): the per-IP quota, the user row locked, the lockout, every failure counted.
The re-confirmation comes first, so the server never tries credentials for someone who is not
the administrator in person.

New credentials are tried before they are saved. The connection check runs after the
re-confirmation is committed, outside any lock (it waits on the network); a failed check changes
nothing and the working credentials stay. The password is never sent back: the form field is
always empty, the page shows only whether a password is set.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, Path, Request
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.audit import journal
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import CORE_INTEGRATIONS
from app.core.credentials import service as credentials
from app.core.credentials.models import RightsMark
from app.core.errors import AppError, ErrorCode, ErrorView, describe, request_language
from app.core.security.secret_box import SecretBox
from app.core.web import pages
from app.core.web.account_routes import second_factor_confirmed
from app.core.web.auth_routes import IpQuota
from app.core.web.forms import CredentialsForm, ReconfirmForm, RightsMarkForm, RunNowForm

router = APIRouter(prefix="/admin/integrations")

IntegrationsAdmin = Annotated[AuthContext, Depends(require(CORE_INTEGRATIONS))]
IntegrationKey = Annotated[str, Path(max_length=32, pattern=r"^[a-z_]+$")]


def secret_box(request: Request) -> SecretBox | None:
    box: SecretBox | None = getattr(request.app.state, "secret_box", None)
    return box


def page(
    request: Request,
    db: Session,
    item: credentials.Integration,
    status_code: int = 200,
    *,
    error: str | None = None,
    problem: ErrorView | None = None,
    notice: str | None = None,
) -> Response:
    return pages.render(
        request,
        "admin_integration.html",
        status_code=status_code,
        item=item,
        current=credentials.active(db, item.key),
        versions=credentials.recent(db, item.key),
        key_ready=secret_box(request) is not None,
        environment=request.app.state.settings.environment,
        marks=[mark.value for mark in RightsMark],
        datasets=item.status(db, environment_of(request), key_ids(request))
        if item.status is not None
        else [],
        problems=item.problems(db) if item.problems is not None else [],
        blocked=item.blocked(db, environment_of(request), key_ids(request))
        if item.blocked is not None
        else None,
        problem_header=(
            "ui.integrations.problem.product",
            "ui.integrations.problem.warehouse",
            "ui.integrations.problem.rows",
            "ui.integrations.problem.stock",
        ),
        error=error,
        problem=problem,
        notice=notice,
    )


def key_ids(request: Request) -> frozenset[str]:
    box = secret_box(request)
    return frozenset(box.keys) if box is not None else frozenset()


def environment_of(request: Request) -> Any:
    return request.app.state.settings.environment


def problem_view(request: Request, code: Any) -> ErrorView:
    return describe(code, request_language(request))


def known(key: str) -> credentials.Integration | None:
    return credentials.INTEGRATIONS.get(key)


def reconfirmed(
    request: Request, db: Session, auth: AuthContext, quota: bool, password: str, code: str
) -> tuple[bool, int, str | None]:
    """The administrator in person, or the status and message key of the refusal."""
    user, error = second_factor_confirmed(request, db, auth, quota, password, code)
    if user is None:
        return False, 429 if error == "ui.login.rate_limited" else 401, error
    return True, 200, None


@router.get("/{key}")
def integration_page(
    request: Request, db: DB, auth: IntegrationsAdmin, key: IntegrationKey
) -> Response:
    item = known(key)
    if item is None:
        return pages.render(request, "error.html", status_code=404, code="E1002")
    return page(request, db, item)


@router.post("/{key}/credentials")
def change_credentials(
    request: Request,
    db: DB,
    _w: Write,
    quota: IpQuota,
    auth: IntegrationsAdmin,
    key: IntegrationKey,
    data: Annotated[CredentialsForm, Form()],
) -> Response:
    item = known(key)
    if item is None:
        return pages.render(request, "error.html", status_code=404, code="E1002")
    box = secret_box(request)
    if box is None:
        # Nothing can be saved without the key: the administrator's attempt is not spent.
        problem = problem_view(request, ErrorCode.SECRET_KEY_UNAVAILABLE)
        return page(request, db, item, 503, problem=problem)
    candidate = credentials.Credentials(
        account=data.account.strip(), username=data.username.strip(), password=data.new_password
    )
    bound = item.bound_account(db) if item.bound_account is not None else None
    if bound is not None and bound != candidate.account:
        # Data of two accounts must not mix (review WP4); the attempt is not spent.
        return page(request, db, item, 409, problem=problem_view(request, item.account_change_code))
    ok, status, error = reconfirmed(request, db, auth, quota, data.password, data.code)
    if not ok:
        return page(request, db, item, status, error=error)
    # The re-confirmation is kept, and the user row released, before the network is waited on.
    db.commit()
    failed = credentials.check(item, candidate)
    actor = auth.actor(request)
    if failed is not None:
        credentials.record_check_failure(db, actor, item.key, failed)
        return page(request, db, item, 422, problem=problem_view(request, failed))
    try:
        credentials.replace(db, box, actor, item.key, candidate, item)
    except AppError as exc:
        # A run of the old account began while the connection was checked (review WP4).
        db.rollback()
        return page(request, db, item, 409, problem=problem_view(request, exc.code))
    return page(request, db, item, notice="ui.integrations.saved")


@router.post("/{key}/mark")
def change_mark(
    request: Request,
    db: DB,
    _w: Write,
    quota: IpQuota,
    auth: IntegrationsAdmin,
    key: IntegrationKey,
    data: Annotated[RightsMarkForm, Form()],
) -> Response:
    item = known(key)
    if item is None:
        return pages.render(request, "error.html", status_code=404, code="E1002")
    ok, status, error = reconfirmed(request, db, auth, quota, data.password, data.code)
    if not ok:
        return page(request, db, item, status, error=error)
    outcome = credentials.set_mark(
        db, auth.actor(request), item.key, RightsMark(data.mark), data.version
    )
    if outcome == "missing":
        return page(
            request, db, item, 409, problem=problem_view(request, ErrorCode.INTEGRATION_NOT_SET)
        )
    if outcome == "stale":
        # The credentials were replaced after the form was opened: the mark would land on a
        # version nobody checked (review WP4).
        return page(request, db, item, 409, error="ui.integrations.version_changed")
    return page(request, db, item, notice="ui.integrations.mark_saved")


@router.post("/{key}/remove")
def remove_credentials(
    request: Request,
    db: DB,
    _w: Write,
    quota: IpQuota,
    auth: IntegrationsAdmin,
    key: IntegrationKey,
    data: Annotated[ReconfirmForm, Form()],
) -> Response:
    item = known(key)
    if item is None:
        return pages.render(request, "error.html", status_code=404, code="E1002")
    ok, status, error = reconfirmed(request, db, auth, quota, data.password, data.code)
    if not ok:
        return page(request, db, item, status, error=error)
    if not credentials.remove(db, auth.actor(request), item.key):
        return page(
            request, db, item, 409, problem=problem_view(request, ErrorCode.INTEGRATION_NOT_SET)
        )
    return page(request, db, item, notice="ui.integrations.removed")


@router.post("/{key}/run")
def run_now(
    request: Request,
    db: DB,
    _w: Write,
    auth: IntegrationsAdmin,
    key: IntegrationKey,
    data: Annotated[RunNowForm, Form()],
) -> Response:
    """Queue a synchronisation of one data set now (D-64). A queued run of the same kind is
    reused, so repeated clicks give one run."""
    item = known(key)
    if item is None or item.run_now is None:
        return pages.render(request, "error.html", status_code=404, code="E1002")
    known_sets = (
        {row.dataset for row in item.status(db, environment_of(request), key_ids(request))}
        if item.status is not None
        else set()
    )
    if data.dataset not in known_sets:
        return pages.render(request, "error.html", status_code=404, code="E1002")
    job_id = item.run_now(db, data.dataset, auth.actor(request).login)
    journal.write(
        db,
        auth.actor(request),
        module="core",
        action="integrations.sync_requested",
        object_type="integration",
        object_id=item.key,
        details={"integration": item.key, "dataset": data.dataset, "job_id": job_id},
    )
    return page(request, db, item, notice="ui.integrations.run_queued")
