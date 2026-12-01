"""Credentials of integrations: registry, replacement after a connection check, rights marks,
key rotation (D-64, D-59, SECURITY_BASELINE §6).

An integration (Erply, later others) registers an ``Integration`` with a ``checker``: a function
that tries the connection with candidate credentials and answers ``None`` when it works or an
error code otherwise. The checker never raises the password or a server message onwards: an
exception inside it is reported as E1018 and only the exception class is logged.

The password never leaves this module except as ``Credentials`` handed to the integration's own
client (``decrypt_active``) or to its checker; ``Credentials`` keeps it out of ``repr``. The
journal records who, when, which version and the outcome, never a value: not the password, and
not the account or the user name either.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Final

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.auth.permissions import CORE_INTEGRATIONS
from app.core.config import Environment
from app.core.credentials.models import CredentialStatus, IntegrationCredential, RightsMark
from app.core.db import session_scope
from app.core.errors import AppError, ErrorCode
from app.core.security.secret_box import SecretBox
from app.core.settings_store import SettingsLink, add_link
from app.core.types import utc_now

logger = logging.getLogger(__name__)

# Upper bounds of the fields an administrator types (the form refuses longer values too).
ACCOUNT_MAX: Final = 64
USERNAME_MAX: Final = 128
PASSWORD_MAX: Final = 128


@dataclass(frozen=True)
class Credentials:
    account: str
    username: str
    password: str = field(repr=False)


# None: the connection works with these credentials; otherwise the error code to show (a core
# code or a code the integration registered with ``register_error_codes``).
Checker = Callable[[Credentials], StrEnum | None]


@dataclass(frozen=True)
class DatasetStatus:
    """State of one synchronised data set, for the integration's page (D-64, ERP-08)."""

    dataset: str
    title_key: str
    last_success_at: datetime | None
    last_attempt_at: datetime | None
    last_status: str | None
    last_error_code: str | None
    next_at: datetime | None
    stale: bool
    # 'queued' or 'running' while a run of the data set waits or works; then no next time.
    queue: str | None = None


@dataclass(frozen=True)
class Integration:
    key: str
    title_key: str
    account_label_key: str
    username_label_key: str
    checker: Checker
    # The integration's data sets and their state: (session, environment, key ids available).
    status: Callable[[Session, Environment, frozenset[str]], Sequence[DatasetStatus]] | None = None
    # Why the schedule cannot run, as a message key; None when it can.
    blocked: Callable[[Session, Environment, frozenset[str]], str | None] | None = None
    # The account the stored data came from, or None while there is none: new credentials for
    # another account are refused, the data of two accounts must not mix (review WP4).
    bound_account: Callable[[Session], str | None] | None = None
    # Problems of the synchronised data to show (E12): rows of text cells, no personal data.
    problems: Callable[[Session], Sequence[Sequence[str]]] | None = None
    # The code shown when new credentials name another account than the stored data.
    account_change_code: StrEnum = ErrorCode.INTEGRATION_CHECK_FAILED
    # Queue a run of a data set now: (session, data set, requested by) -> job id.
    run_now: Callable[[Session, str, str], int] | None = None


INTEGRATIONS: dict[str, Integration] = {}


def register_integration(item: Integration) -> None:
    """Make an integration known and link its page from the integrations section (D-63)."""
    known = INTEGRATIONS.get(item.key)
    if known is not None and known != item:
        raise ValueError(f"integration {item.key} is already registered differently")
    INTEGRATIONS[item.key] = item
    add_link(
        "integrations",
        SettingsLink(f"/admin/integrations/{item.key}", item.title_key, CORE_INTEGRATIONS),
    )


def active(db: Session, integration: str) -> IntegrationCredential | None:
    return db.scalars(
        select(IntegrationCredential).where(
            IntegrationCredential.integration == integration,
            IntegrationCredential.status == CredentialStatus.ACTIVE.value,
        )
    ).first()


def recent(db: Session, integration: str, limit: int = 10) -> list[IntegrationCredential]:
    return list(
        db.scalars(
            select(IntegrationCredential)
            .where(IntegrationCredential.integration == integration)
            .order_by(IntegrationCredential.version.desc())
            .limit(limit)
        ).all()
    )


def check(item: Integration, candidate: Credentials) -> StrEnum | None:
    """Run the integration's connection check; any failure inside it is E1018."""
    try:
        return item.checker(candidate)
    except Exception as exc:  # a checker failure must never escape with details
        logger.warning("integration.check_crashed", extra={"error_type": type(exc).__name__})
        return ErrorCode.INTEGRATION_CHECK_FAILED


def lock(db: Session, integration: str) -> None:
    """Serialise changes of one integration's credentials (transaction-scoped lock)."""
    db.execute(
        select(
            func.pg_advisory_xact_lock(func.hashtext("core.integration_credential:" + integration))
        )
    )


def _end(row: IntegrationCredential, status: CredentialStatus) -> None:
    row.status = status.value
    row.secret_enc = None
    row.key_id = None
    row.ended_at = utc_now()


def record_check_failure(db: Session, actor: Actor, integration: str, code: StrEnum) -> None:
    journal.write(
        db,
        actor,
        module="core",
        action="integrations.credentials_changed",
        outcome="failure",
        object_type="integration",
        object_id=integration,
        details={"integration": integration, "code": code.value},
    )


def replace(
    db: Session,
    box: SecretBox,
    actor: Actor,
    integration: str,
    candidate: Credentials,
    item: Integration | None = None,
) -> IntegrationCredential:
    """Store credentials that already passed their check as the new active version; the previous
    version is superseded and loses its password. The rights mark starts again (D-59).

    With ``item``, the account is checked again under the lock that every synchronisation run
    takes at its start: credentials for another account are refused once data of the first one
    exists or a run is going, also if that run began while the connection was being checked."""
    lock(db, integration)
    if item is not None and item.bound_account is not None:
        bound = item.bound_account(db)
        if bound is not None and bound != candidate.account:
            raise AppError(item.account_change_code)
    previous = active(db, integration)
    latest = db.scalar(
        select(func.max(IntegrationCredential.version)).where(
            IntegrationCredential.integration == integration
        )
    )
    if previous is not None:
        _end(previous, CredentialStatus.SUPERSEDED)
        db.flush()  # the active slot is free before the new version takes it
    secret_enc, key_id = box.encrypt(candidate.password)
    now = utc_now()
    row = IntegrationCredential(
        integration=integration,
        version=(latest or 0) + 1,
        status=CredentialStatus.ACTIVE.value,
        account=candidate.account,
        username=candidate.username,
        secret_enc=secret_enc,
        key_id=key_id,
        created_at=now,
        created_by_user_id=actor.user_id,
        created_by_login=actor.login[:72],
        checked_at=now,
        rights_mark=RightsMark.NONE.value,
    )
    db.add(row)
    db.flush()
    journal.write(
        db,
        actor,
        module="core",
        action="integrations.credentials_changed",
        object_type="integration",
        object_id=integration,
        details={
            "integration": integration,
            "version": row.version,
            "account_changed": previous is None or previous.account != candidate.account,
            "username_changed": previous is None or previous.username != candidate.username,
            "previous_mark": previous.rights_mark if previous is not None else None,
        },
    )
    return row


def remove(db: Session, actor: Actor, integration: str) -> bool:
    lock(db, integration)
    row = active(db, integration)
    if row is None:
        return False
    _end(row, CredentialStatus.REMOVED)
    journal.write(
        db,
        actor,
        module="core",
        action="integrations.credentials_removed",
        object_type="integration",
        object_id=integration,
        details={"integration": integration, "version": row.version},
    )
    return True


def set_mark(
    db: Session, actor: Actor, integration: str, mark: RightsMark, expected_version: int
) -> str:
    """Set the rights mark of the version the administrator saw: "ok", "missing" when no
    version is active, "stale" when another version is active by now."""
    lock(db, integration)
    row = active(db, integration)
    if row is None:
        return "missing"
    if row.version != expected_version:
        return "stale"
    before = row.rights_mark
    row.rights_mark = mark.value
    row.rights_marked_at = utc_now()
    row.rights_marked_by_login = actor.login[:72]
    journal.write(
        db,
        actor,
        module="core",
        action="integrations.rights_marked",
        object_type="integration",
        object_id=integration,
        details={
            "integration": integration,
            "version": row.version,
            "before": before,
            "after": mark.value,
        },
    )
    return "ok"


def decrypt_active(db: Session, box: SecretBox | None, integration: str) -> Credentials:
    """The working credentials for the integration's client. E1019 when none are set, E1017 when
    the key is missing or does not match."""
    row = active(db, integration)
    if row is None:
        raise AppError(ErrorCode.INTEGRATION_NOT_SET)
    if box is None:
        raise AppError(ErrorCode.SECRET_KEY_UNAVAILABLE)
    assert row.secret_enc is not None and row.key_id is not None  # ck_..._secret_only_when_active
    return Credentials(row.account, row.username, box.decrypt(row.secret_enc, row.key_id))


def verify_all(factory: sessionmaker[Session], box: SecretBox) -> dict[str, int]:
    """Decrypt every stored password; only counts come out (SECURITY_BASELINE §14)."""
    counts = {"ok": 0, "failed": 0}
    with session_scope(factory) as db:
        rows = db.scalars(
            select(IntegrationCredential).where(IntegrationCredential.secret_enc.is_not(None))
        ).all()
        for row in rows:
            try:
                assert row.secret_enc is not None and row.key_id is not None
                box.decrypt(row.secret_enc, row.key_id)
                counts["ok"] += 1
            except AppError:
                counts["failed"] += 1
    return counts


def rotate_all(factory: sessionmaker[Session], box: SecretBox) -> dict[str, int]:
    """Re-encrypt every stored password with the current key, one short transaction per row
    under that integration's lock. A failure leaves the rows before it rotated; every key stays
    in the ring, so a rerun finishes the work."""
    counts = {"rotated": 0, "current": 0}
    with factory() as db:
        targets = db.execute(
            select(IntegrationCredential.id, IntegrationCredential.integration)
            .where(IntegrationCredential.secret_enc.is_not(None))
            .order_by(IntegrationCredential.id)
        ).all()
    for row_id, integration in targets:
        with session_scope(factory) as db:
            lock(db, integration)
            row = db.get(IntegrationCredential, row_id)
            if row is None or row.secret_enc is None or row.key_id is None:
                continue
            if row.key_id == box.current_id:
                counts["current"] += 1
                continue
            plain = box.decrypt(row.secret_enc, row.key_id)  # fails loudly
            row.secret_enc, row.key_id = box.encrypt(plain)
            counts["rotated"] += 1
    return counts
