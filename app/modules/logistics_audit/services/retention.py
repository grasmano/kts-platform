"""The loaded files, their deletion and the retention period (R097, R044).

The settings screen lists every loaded file: an invoice or an order file, the day it was loaded,
what it holds and the checks that used it. A file is deleted only by the person, after a
confirmation that names what goes with it: its shipments and invoice lines or its orders, every
check that used it, and the application's copy of it. The retention period is empty by
default; set, it marks the files loaded longer ago than that, which the person may then delete
in one action. Nothing is ever deleted by itself (owner, 30.09.2026). The journal records counts
and numbers, never a file name.

A check used a file when the file is among its inputs, or when one of its verdicts points into
the file — at a shipment, an order or a product of it. Checks from before inputs were kept
exactly are found that way too, so no verdict is left pointing at data that is gone.
"""

import logging
import re
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, func, select, union
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.audit import AuditAction, Outcome
from app.modules.logistics_audit.audit import record as audit_record
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import session_scope
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.intake import stored_path
from app.modules.logistics_audit.locks import IMPORT as IMPORT_LOCK
from app.modules.logistics_audit.locks import attempt, exclusive
from app.modules.logistics_audit.models import (
    AnalysisRun,
    AuditResult,
    ImportFile,
    OrderRow,
    Product,
    RowKind,
    Shipment,
    StoredSetting,
    analysis_input,
)
from app.modules.logistics_audit.services.imports import OBJECT_TYPE
from app.modules.logistics_audit.services.workflow import ANALYSIS_LOCK

RETENTION_KEY = "retention_days"
# A hundred years: longer is no period a person means.
MAX_RETENTION_DAYS = 36_500
WHOLE_DAYS = re.compile(r"[0-9]{1,6}")
# A stored copy: ``<sha256>.xlsx`` (intake.stored_path); temporary files are not touched.
STORED_NAME = re.compile(r"[0-9a-f]{64}\.xlsx")

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LoadedFile:
    id: int
    kind: str
    name: str
    imported_at: datetime
    # The day an order file covers; None for an invoice.
    day: str | None
    invoices: list[str]
    # Shipments without the pickup requests, as every screen counts them (R015).
    shipments: int
    orders: int
    analyses: list[int]
    expired: bool


@dataclass(frozen=True)
class Listing:
    retention_days: int | None
    files: list[LoadedFile]
    # When each check named in ``files`` ran.
    analyses: dict[int, datetime]


@dataclass(frozen=True)
class Deleted:
    files: int
    analyses: int
    shipments: int
    orders: int


def retention_days(session: Session) -> int | None:
    stored = session.get(StoredSetting, RETENTION_KEY)
    return int(stored.value) if stored is not None else None


def set_retention(factory: sessionmaker[Session], settings: Settings, text: str) -> int | None:
    """Keep the retention period in whole days; an empty text clears it."""
    value = text.strip()
    days: int | None = None
    if value:
        # ASCII digits only: "²".isdigit() is true and int("²") fails (review WP3).
        if not WHOLE_DAYS.fullmatch(value) or not 1 <= int(value) <= MAX_RETENTION_DAYS:
            raise AppError(ErrorCode.RETENTION_INVALID)
        days = int(value)
    with session_scope(factory) as session:
        stored = session.get(StoredSetting, RETENTION_KEY)
        if days is None:
            if stored is not None:
                session.delete(stored)
        elif stored is None:
            session.add(StoredSetting(key=RETENTION_KEY, value=str(days)))
        else:
            stored.value = str(days)
        audit_record(
            session,
            AuditAction.RETENTION_CLEARED if days is None else AuditAction.RETENTION_CHANGED,
            Outcome.SUCCESS,
            settings.actor,
            object_type="retention",
            details={} if days is None else {"days": days},
        )
    return days


def loaded_files(session: Session, now: datetime | None = None) -> Listing:
    """Every loaded file, the last loaded first."""
    days = retention_days(session)
    limit = (now or datetime.now(UTC)) - timedelta(days=days) if days is not None else None
    files = session.scalars(
        select(ImportFile).order_by(ImportFile.imported_at.desc(), ImportFile.id.desc())
    ).all()
    invoices: dict[int, set[str]] = defaultdict(set)
    shipments: dict[int, int] = defaultdict(int)
    for file_id, invoice_no, row_kind in session.execute(
        select(Shipment.import_file_id, Shipment.invoice_no, Shipment.row_kind)
    ):
        invoices[file_id].add(invoice_no)
        if row_kind != RowKind.COLLECTION_ORDER:
            shipments[file_id] += 1
    orders: dict[int, int] = {
        file_id: number
        for file_id, number in session.execute(
            select(OrderRow.import_file_id, func.count()).group_by(OrderRow.import_file_id)
        )
    }
    used = _checks_using(session, [item.id for item in files])
    performed: dict[int, datetime] = {
        run_id: moment
        for run_id, moment in session.execute(
            select(AnalysisRun.id, AnalysisRun.performed_at).where(
                AnalysisRun.id.in_({run for runs in used.values() for run in runs})
            )
        )
    }
    return Listing(
        days,
        [
            LoadedFile(
                id=item.id,
                kind=item.source_type,
                name=item.original_name,
                imported_at=item.imported_at,
                day=item.file_date.isoformat() if item.file_date else None,
                invoices=sorted(invoices[item.id]),
                shipments=shipments[item.id],
                orders=orders.get(item.id, 0),
                analyses=sorted(used[item.id]),
                expired=limit is not None and item.imported_at < limit,
            )
            for item in files
        ],
        performed,
    )


def delete_files(
    factory: sessionmaker[Session], settings: Settings, file_ids: Collection[int]
) -> Deleted:
    """Delete the chosen files with everything that depends on them: their shipments and lines
    or orders and products, every check that used one of them, and the stored copies."""
    chosen = sorted(set(file_ids))
    if not chosen:
        raise AppError(ErrorCode.VALIDATION_FAILED)
    # No check may be saving verdicts that point into a file going away, and no import may be
    # half written.
    with attempt(factory, ANALYSIS_LOCK) as taken:
        if not taken:
            raise AppError(ErrorCode.ANALYSIS_BUSY)
        with exclusive(factory, IMPORT_LOCK):
            with session_scope(factory) as session:
                files = session.scalars(select(ImportFile).where(ImportFile.id.in_(chosen))).all()
                if len(files) != len(chosen):
                    raise AppError(ErrorCode.FILE_NOT_LOADED)
                listing = {
                    item.id: item for item in loaded_files(session).files if item.id in set(chosen)
                }
                used = _checks_using(session, chosen)
                checks = {run for runs in used.values() for run in runs}
                copies = [stored_path(settings, item.sha256) for item in files]
                # Checks first: their verdicts point at the files' rows.
                session.execute(delete(AnalysisRun).where(AnalysisRun.id.in_(checks)))
                session.execute(delete(ImportFile).where(ImportFile.id.in_(chosen)))
                for file_id in chosen:
                    item = listing[file_id]
                    audit_record(
                        session,
                        AuditAction.IMPORT_DELETED,
                        Outcome.SUCCESS,
                        settings.actor,
                        object_type=OBJECT_TYPE,
                        object_id=str(file_id),
                        details={
                            "shipments": item.shipments,
                            "orders": item.orders,
                            "analyses": len(used[file_id]),
                        },
                    )
            # The copies go once the database no longer names them. One that cannot be removed
            # now (a locked file, a disk error) is not lost from sight: every later deletion
            # removes the copies no file names any more (review WP3).
            for path in copies:
                _remove(path)
            remove_orphan_copies(factory, settings)
    return Deleted(
        files=len(chosen),
        analyses=len(checks),
        shipments=sum(listing[file_id].shipments for file_id in chosen),
        orders=sum(listing[file_id].orders for file_id in chosen),
    )


def remove_orphan_copies(factory: sessionmaker[Session], settings: Settings) -> int:
    """Remove the stored copies that no loaded file names; the caller holds the import lock, so
    no import is between writing its copy and saving its row. Returns how many were removed."""
    with factory() as session:
        named = set(session.scalars(select(ImportFile.sha256)))
    removed = 0
    try:
        if not settings.files_dir.is_dir():
            return 0
        for path in settings.files_dir.iterdir():
            if STORED_NAME.fullmatch(path.name) and path.stem not in named and _remove(path):
                removed += 1
    except OSError:
        # The deletion itself is done and journaled; the next one looks again (review WP3).
        logger.warning("retention.copies_not_listed")
    return removed


def _remove(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        # The next deletion tries again; the name is a hash, no personal data in the log.
        logger.warning("retention.copy_not_removed")
        return False
    return True


def _checks_using(session: Session, file_ids: Collection[int]) -> dict[int, set[int]]:
    """For each file, the checks that used it: by their inputs or by where a verdict points."""
    ids = list(file_ids)
    used: dict[int, set[int]] = defaultdict(set)
    if not ids:
        return used
    query = union(
        select(analysis_input.c.import_file_id, analysis_input.c.analysis_run_id).where(
            analysis_input.c.import_file_id.in_(ids)
        ),
        select(Shipment.import_file_id, AuditResult.analysis_run_id)
        .join(AuditResult, AuditResult.shipment_id == Shipment.id)
        .where(Shipment.import_file_id.in_(ids)),
        select(OrderRow.import_file_id, AuditResult.analysis_run_id)
        .join(AuditResult, AuditResult.order_row_id == OrderRow.id)
        .where(OrderRow.import_file_id.in_(ids)),
        select(Product.import_file_id, AuditResult.analysis_run_id)
        .join(AuditResult, AuditResult.product_id == Product.id)
        .where(Product.import_file_id.in_(ids)),
    )
    for file_id, run_id in session.execute(query):
        used[file_id].add(run_id)
    return used
