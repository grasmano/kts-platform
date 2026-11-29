"""The actions behind the check screen's buttons (R108, R084, R026, R028).

"Check" runs one saved analysis over exactly the files the person chose: the invoices of the
chosen invoice files, against the orders of the chosen order files (owner, 28.09.2026). Folders
are not taken any more (S03). Only one analysis runs at a time: a second press while the first
works is refused, not queued.

A file the person adds goes through the one import every file takes (R026); the program tells an
invoice from an order file by the workbook itself (R108). Its declared length is checked before a
byte of the body is read, so an oversized upload never fills the disk (R031); a body without a
declared length is refused, as browsers always declare one. The upload is then written to a
private temporary file, because the import reads a path, never past one byte over the limit; the
import's own intake checks, hashes and stores its copy, and the temporary file is always removed.

File names appear only in what goes back to the operator's screen, never in the journal (R037).
"""

import re
import uuid
from collections import defaultdict
from collections.abc import Collection
from pathlib import Path
from typing import IO, Any

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.auth.service import reserve_action
from app.modules.logistics_audit.audit import AuditAction, Outcome
from app.modules.logistics_audit.audit import record as audit_record
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import session_scope
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers import intake
from app.modules.logistics_audit.importers.kind import detect_kind
from app.modules.logistics_audit.locks import ANALYSIS, attempt
from app.modules.logistics_audit.models import (
    ImportFile,
    ImportStatus,
    Shipment,
    SourceType,
)
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import (
    OBJECT_TYPE,
    ImportResult,
    import_company_orders,
    import_dpd_invoice,
    journal_rejection,
)

# One check at a time across every web process and the worker (audit R3).
ANALYSIS_LOCK = ANALYSIS
# Room for the multipart envelope around the file: boundaries, part headers, the kind field.
FORM_OVERHEAD_BYTES = 64 * 1024
# Uploads a person may send in a minute (CORE-03): one file per request, and a month's check is
# some 30 files dropped at once (22 daily order files and the invoices); twice that passes.
UPLOADS_PER_MINUTE = 60
UPLOAD_SCOPE = "logistics_audit.upload"
# A declared length: ASCII digits only ("²".isdigit() is true, int("²") fails).
DIGITS = re.compile(r"[0-9]{1,15}")
CHUNK_BYTES = 1024 * 1024
IMPORTERS = {
    SourceType.DPD_INVOICE: import_dpd_invoice,
    SourceType.COMPANY_ORDERS: import_company_orders,
}


def check(
    factory: sessionmaker[Session], settings: Settings, file_ids: Collection[int]
) -> dict[str, Any]:
    """The "Check" button: analyse exactly the chosen files (R108, R084).

    Every invoice of the chosen invoice files is judged, against orders of the chosen order files
    only. A new version of a loaded invoice may be chosen: the choice is the operator's decision,
    and the journal says so (R028, owner 28.09.2026). Two versions of one invoice in one check
    would count its shipments twice, so they are refused before anything is saved.
    """
    with attempt(factory, ANALYSIS_LOCK) as taken:
        if not taken:
            raise AppError(ErrorCode.ANALYSIS_BUSY)
        chosen = set(file_ids)
        with factory() as session:
            files = session.scalars(select(ImportFile).where(ImportFile.id.in_(chosen))).all()
            if len(files) != len(chosen):
                raise AppError(ErrorCode.FILE_NOT_LOADED)
            invoice_files = {
                item.id: item for item in files if item.source_type == SourceType.DPD_INVOICE
            }
            if not invoice_files:
                raise AppError(ErrorCode.NO_INVOICE_CHOSEN)
            owners: dict[str, set[int]] = defaultdict(set)
            for number, file_id in session.execute(
                select(Shipment.invoice_no, Shipment.import_file_id)
                .distinct()
                .where(Shipment.import_file_id.in_(invoice_files))
            ):
                owners[number].add(file_id)
            twice = sorted(number for number, ids in owners.items() if len(ids) > 1)
            if twice:
                # The files by their numbers, not the invoice number: Invoice_No is a cell of the
                # file and is only checked to be filled (SECURITY_BASELINE §1.4, review WP3).
                clashing = sorted({file_id for number in twice for file_id in owners[number]})
                raise AppError(ErrorCode.INVOICE_CHOSEN_TWICE, files=", ".join(map(str, clashing)))
            new_versions = sorted(
                file_id
                for file_id, item in invoice_files.items()
                if item.status == ImportStatus.PENDING_REVIEW
            )
        run_id = run_analysis(factory, settings, file_ids=sorted(chosen))
        with session_scope(factory) as session:
            for file_id in new_versions:
                audit_record(
                    session,
                    AuditAction.IMPORT_NEW_VERSION_CHECKED,
                    Outcome.SUCCESS,
                    settings.actor,
                    object_type=OBJECT_TYPE,
                    object_id=str(file_id),
                )
    return {"analysis_id": run_id, "invoices": sorted(owners)}


def reserve_upload(factory: sessionmaker[Session], settings: Settings) -> None:
    """Count the upload against the person's minute (CORE-03), before anything reads its body;
    over the quota it is refused and journaled like any refused import."""
    actor = settings.actor
    subject = str(actor.user_id) if actor.user_id is not None else actor.login
    if not reserve_action(factory, UPLOAD_SCOPE, subject, UPLOADS_PER_MINUTE):
        error = AppError(ErrorCode.RATE_LIMITED)
        journal_rejection(factory, actor, error)
        raise error


def check_upload_length(
    factory: sessionmaker[Session], settings: Settings, content_length: str | None
) -> None:
    """Refuse an upload by its declared length, before its body is read (R031)."""
    if content_length is None or not DIGITS.fullmatch(content_length):
        raise AppError(ErrorCode.VALIDATION_FAILED)
    size = int(content_length)
    if size > settings.max_upload_bytes + FORM_OVERHEAD_BYTES:
        error = AppError(
            ErrorCode.FILE_TOO_LARGE,
            size_mb=intake.megabytes(size),
            limit_mb=intake.megabytes(settings.max_upload_bytes),
        )
        journal_rejection(factory, settings.actor, error)
        raise error


def import_upload(
    factory: sessionmaker[Session],
    settings: Settings,
    kind: SourceType | None,
    stream: IO[bytes],
    original_name: str,
) -> ImportResult:
    """Import one uploaded workbook through the same import as every file (R026).

    Without a kind the program tells an invoice from an order file itself (R108).
    """
    settings.files_dir.mkdir(parents=True, exist_ok=True)
    # Named by us, never by the uploader (R034); the size limit is the intake's (R031).
    temporary = settings.files_dir / f"{uuid.uuid4().hex}.upload"
    try:
        # One byte over the limit is enough for the intake to refuse the file by its size.
        remaining = settings.max_upload_bytes + 1
        with temporary.open("xb") as target:
            while remaining > 0 and (chunk := stream.read(min(CHUNK_BYTES, remaining))):
                target.write(chunk)
                remaining -= len(chunk)
        if kind is None:
            kind = _detected_kind(factory, settings, temporary)
        importer = IMPORTERS[kind]
        return importer(factory, settings, temporary, original_name)
    finally:
        temporary.unlink(missing_ok=True)


def _detected_kind(factory: sessionmaker[Session], settings: Settings, path: Path) -> SourceType:
    """The kind of an uploaded file; a refusal is journaled like any refused import (R042)."""
    try:
        return detect_kind(path, settings)
    except Exception as exc:
        # Any library can raise anything on a damaged workbook; it still counts as unreadable.
        error = exc if isinstance(exc, AppError) else AppError(ErrorCode.WORKBOOK_UNREADABLE)
        journal_rejection(factory, settings.actor, error)
        if error is exc:
            raise
        raise error from exc


def upload_json(factory: sessionmaker[Session], result: ImportResult) -> dict[str, Any]:
    """The answer to an upload: what the file is, and what the check screen shows beside it."""
    body = import_result_json(result)
    with factory() as session:
        item = session.get(ImportFile, result.import_file_id)
        if item is None:
            raise AppError(ErrorCode.NOT_FOUND)
        # The carrier the program recognised the file as (R115).
        body.update(kind=item.source_type, name=item.original_name, carrier=item.carrier)
        if item.source_type == SourceType.DPD_INVOICE:
            earlier = (
                session.get(ImportFile, item.duplicate_of_id) if item.duplicate_of_id else None
            )
            body["invoices"] = sorted(
                session.scalars(
                    select(distinct(Shipment.invoice_no)).where(Shipment.import_file_id == item.id)
                )
            )
            # The service period, so the screen can tell whether the order files cover it (R019).
            first, last = session.execute(
                select(func.min(Shipment.service_date), func.max(Shipment.service_date)).where(
                    Shipment.import_file_id == item.id
                )
            ).one()
            body["service_from"] = first.isoformat() if first else None
            body["service_to"] = last.isoformat() if last else None
            # A new version of an invoice loaded before: the screen names the earlier file.
            body["replaces"] = _import_file(earlier) if earlier is not None else None
        else:
            body.update(
                day=item.file_date.isoformat() if item.file_date else None,
                day_source=item.file_date_source,
                orders=item.row_count,
            )
    return body


def import_result_json(result: ImportResult) -> dict[str, Any]:
    return {
        "id": result.import_file_id,
        "status": result.status.value,
        "duplicate": result.duplicate,
        "shipments": result.shipments,
        "rows": result.rows,
        "unknown_charges": result.unknown_charges,
        "products": result.products,
        "skipped_rows": result.skipped_rows,
    }


def _import_file(item: ImportFile) -> dict[str, Any]:
    return {"id": item.id, "name": item.original_name, "imported_at": item.imported_at.isoformat()}
