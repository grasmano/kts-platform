"""Price-list versions: loading the CSV exchange format, putting a version into force, and
choosing the version in force on a day (R067-R071).

A version is loaded as a draft and put into force by a person (R071). Once loaded it never
changes: a corrected price list is a new file under a new label (R068).
"""

import logging
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.journal import Actor
from app.modules.logistics_audit.audit import AuditAction, Outcome
from app.modules.logistics_audit.audit import record as audit_record
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import session_scope
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers import tariff_csv
from app.modules.logistics_audit.models import TariffRule, TariffStatus, TariffVersion

logger = logging.getLogger(__name__)

OBJECT_TYPE = "tariff_version"


@dataclass(frozen=True)
class TariffLoadResult:
    version_id: int
    label: str
    rules: int
    # The same file was loaded before; nothing new was written.
    duplicate: bool


@dataclass(frozen=True)
class TariffSummary:
    version_id: int
    label: str
    service_kind: str
    valid_from: date
    status: str
    rules: int


def load_tariff(
    factory: sessionmaker[Session], settings: Settings, source: Path
) -> TariffLoadResult:
    """Load a price-list file as a draft, or raise AppError with nothing written but the journal."""
    actor = settings.actor
    try:
        parsed = tariff_csv.parse_tariff(source, settings)
        return _persist(factory, parsed, actor)
    except AppError as error:
        _journal_refusal(factory, actor, AuditAction.TARIFF_LOADED, error, None)
        raise
    except OSError as exc:
        unreadable = AppError(ErrorCode.TARIFF_UNREADABLE)
        _journal_refusal(factory, actor, AuditAction.TARIFF_LOADED, unreadable, None)
        raise unreadable from exc


def activate_tariff(
    factory: sessionmaker[Session], settings: Settings, version_id: int
) -> TariffVersion:
    """Put a draft into force (R071). Two versions in force may not share a start day (R068)."""
    actor = settings.actor
    try:
        with session_scope(factory) as session:
            version = session.get(TariffVersion, version_id)
            if version is None:
                raise AppError(ErrorCode.NOT_FOUND)
            if version.status != TariffStatus.DRAFT:
                raise AppError(ErrorCode.TARIFF_NOT_DRAFT, version=version_id)
            start = (version.carrier, version.service_kind, version.valid_from)
            rival = _in_force_from(session, *start)
            if rival is not None:
                raise _start_taken(rival)
            version.status = TariffStatus.ACTIVE.value
            try:
                session.flush()
            except IntegrityError:
                # Put into force at the same moment by someone else: the index refuses this one.
                session.rollback()
                rival = _in_force_from(session, *start)
                if rival is None:
                    raise
                raise _start_taken(rival) from None
            audit_record(
                session,
                AuditAction.TARIFF_ACTIVATED,
                Outcome.SUCCESS,
                actor,
                object_type=OBJECT_TYPE,
                object_id=str(version.id),
                details={"rules": len(version.rules)},
            )
            return version
    except AppError as error:
        _journal_refusal(factory, actor, AuditAction.TARIFF_ACTIVATED, error, version_id)
        raise


def _in_force_from(
    session: Session, carrier: str, service_kind: str, day: date
) -> TariffVersion | None:
    return session.scalars(
        select(TariffVersion)
        .where(TariffVersion.carrier == carrier)
        .where(TariffVersion.service_kind == service_kind)
        .where(TariffVersion.valid_from == day)
        .where(TariffVersion.status == TariffStatus.ACTIVE.value)
    ).first()


def _start_taken(rival: TariffVersion) -> AppError:
    return AppError(
        ErrorCode.TARIFF_START_TAKEN, label=rival.label, day=rival.valid_from.isoformat()
    )


def tariff_in_force(
    session: Session, carrier: str, service_kind: str, day: date
) -> TariffVersion | None:
    """The version in force on ``day``: the latest start on or before it, never "the newest"."""
    return session.scalars(
        select(TariffVersion)
        .where(TariffVersion.carrier == carrier)
        .where(TariffVersion.service_kind == service_kind)
        .where(TariffVersion.status == TariffStatus.ACTIVE.value)
        .where(TariffVersion.valid_from <= day)
        .order_by(TariffVersion.valid_from.desc())
        .limit(1)
    ).first()


def list_tariffs(factory: sessionmaker[Session]) -> list[TariffSummary]:
    with factory() as session:
        rows = session.execute(
            select(TariffVersion, func.count(TariffRule.id))
            .outerjoin(TariffRule)
            .group_by(TariffVersion.id)
            .order_by(TariffVersion.id)
        ).all()
        return [
            TariffSummary(
                version_id=version.id,
                label=version.label,
                service_kind=version.service_kind,
                valid_from=version.valid_from,
                status=version.status,
                rules=count,
            )
            for version, count in rows
        ]


def _persist(
    factory: sessionmaker[Session], parsed: tariff_csv.ParsedTariff, actor: Actor
) -> TariffLoadResult:
    header = parsed.header
    with session_scope(factory) as session:
        same_file = session.scalars(
            select(TariffVersion).where(TariffVersion.csv_sha256 == parsed.csv_sha256)
        ).first()
        if same_file is not None:
            return TariffLoadResult(
                version_id=same_file.id,
                label=same_file.label,
                rules=len(same_file.rules),
                duplicate=True,
            )
        taken = session.scalars(
            select(TariffVersion)
            .where(TariffVersion.carrier == header.carrier)
            .where(TariffVersion.service_kind == header.service_kind)
            .where(TariffVersion.label == header.label)
        ).first()
        if taken is not None:
            raise AppError(ErrorCode.TARIFF_LABEL_TAKEN, label=header.label)
        version = TariffVersion(
            carrier=header.carrier,
            service_kind=header.service_kind,
            label=header.label,
            valid_from=header.valid_from,
            status=TariffStatus.DRAFT.value,
            format_version=header.format_version,
            rounding=header.rounding.value,
            source_name=header.source_name,
            source_sha256=header.source_sha256,
            prepared_by=header.prepared_by,
            prepared_on=header.prepared_on,
            csv_sha256=parsed.csv_sha256,
            rules=[
                TariffRule(
                    charge_type=rule.charge_type,
                    basis=rule.basis.value,
                    scope=rule.scope.value,
                    weight_from=rule.weight_from,
                    weight_to=rule.weight_to,
                    base_price=rule.base_price,
                    discount_percent=rule.discount_percent,
                    list_price=rule.list_price,
                    currency=rule.currency,
                    country=rule.country,
                    source_row=rule.source_row,
                )
                for rule in parsed.rules
            ],
        )
        session.add(version)
        session.flush()
        audit_record(
            session,
            AuditAction.TARIFF_LOADED,
            Outcome.SUCCESS,
            actor,
            object_type=OBJECT_TYPE,
            object_id=str(version.id),
            details={"rules": len(parsed.rules)},
        )
        return TariffLoadResult(
            version_id=version.id, label=version.label, rules=len(parsed.rules), duplicate=False
        )


def _journal_refusal(
    factory: sessionmaker[Session],
    actor: Actor,
    action: AuditAction,
    error: AppError,
    version_id: int | None,
) -> None:
    with session_scope(factory) as session:
        audit_record(
            session,
            action,
            Outcome.REJECTED,
            actor,
            object_type=OBJECT_TYPE,
            object_id=None if version_id is None else str(version_id),
            details={"error_code": error.code.value},
        )
    logger.warning(f"{action.value}.rejected", extra={"error_code": error.code.value})
