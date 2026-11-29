"""Import orchestration: intake, duplicate protection, persistence, action journal.

Manual upload and folder processing both call these functions, so both take the same path
(R026).

One rule governs stored source files, and ``_release_file`` is its only implementation: a copy
stays in storage only while an import in a keeping status refers to it. Every other outcome, a
parser failure, a database failure or an operator decision, removes it. Source files hold
recipients' personal data, and a copy nobody uses is only a liability.
"""

import logging
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.journal import Actor
from app.modules.logistics_audit.audit import AuditAction, Outcome
from app.modules.logistics_audit.audit import record as audit_record
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import session_scope
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers import company_orders, dpd_invoice, intake
from app.modules.logistics_audit.locks import IMPORT as IMPORT_LOCK
from app.modules.logistics_audit.locks import exclusive
from app.modules.logistics_audit.models import (
    ChargeLine,
    ImportFile,
    ImportStatus,
    OrderRow,
    Product,
    Shipment,
    SourceType,
)

logger = logging.getLogger(__name__)

OBJECT_TYPE = "import_file"

# Imports and review decisions run one at a time, from the intake of the file to the commit,
# across every process on the data directory: the application and the folder command alike.
# Each step checks the database and then writes: the check for the same bytes (R027), for an
# earlier import of the same invoice (R028) and for a decision still pending. The driver starts
# a transaction only at the first write, so two of them at once would both pass the check.
# Releasing a stored copy is inside as well: an import of the same bytes must not find its copy
# deleted under it.

# Imports whose source file is kept. A superseded or rejected import keeps its rows for history,
# but its file is no longer used by anything.
FILE_KEEPING_STATUSES = (ImportStatus.IMPORTED.value, ImportStatus.PENDING_REVIEW.value)


@dataclass(frozen=True)
class ImportResult:
    import_file_id: int
    status: ImportStatus
    duplicate: bool
    shipments: int
    rows: int
    unknown_charges: int
    products: int = 0
    skipped_rows: int = 0


class ReviewDecision(StrEnum):
    REPLACE = "replace"
    KEEP_BOTH = "keep_both"
    REJECT = "reject"


def import_dpd_invoice(
    factory: sessionmaker[Session], settings: Settings, source: Path, original_name: str
) -> ImportResult:
    """Import one DPD invoice workbook, or raise AppError with nothing written but the journal."""
    with _import_lock(factory):
        return _import_dpd_invoice(factory, settings, source, original_name)


def _import_dpd_invoice(
    factory: sessionmaker[Session], settings: Settings, source: Path, original_name: str
) -> ImportResult:
    actor = settings.actor
    accepted = _accept(factory, settings, source, original_name, actor)
    if isinstance(accepted, ImportResult):
        return accepted
    # Any library can raise anything on a damaged workbook; it still counts as unreadable.
    with _rejecting(factory, settings, accepted.sha256, actor, ErrorCode.WORKBOOK_UNREADABLE):
        parsed = dpd_invoice.parse_invoice(accepted.path, settings)
    # A failure while saving is ours, not the file's.
    with _rejecting(factory, settings, accepted.sha256, actor, ErrorCode.INTERNAL):
        result = _persist(factory, accepted, parsed, actor)
    return result


def import_company_orders(
    factory: sessionmaker[Session], settings: Settings, source: Path, original_name: str
) -> ImportResult:
    """Import one daily order workbook (R016-R024i).

    Several files for one day are all imported, and an order repeated in another file is stored
    again (R017, R018). Only the same bytes twice are a no-op (R027).
    """
    with _import_lock(factory):
        return _import_company_orders(factory, settings, source, original_name)


def _import_company_orders(
    factory: sessionmaker[Session], settings: Settings, source: Path, original_name: str
) -> ImportResult:
    actor = settings.actor
    accepted = _accept(factory, settings, source, original_name, actor)
    if isinstance(accepted, ImportResult):
        return accepted
    with _rejecting(factory, settings, accepted.sha256, actor, ErrorCode.WORKBOOK_UNREADABLE):
        parsed = company_orders.parse_order_book(
            accepted.path, settings, accepted.original_name, date.today()
        )
    with _rejecting(factory, settings, accepted.sha256, actor, ErrorCode.INTERNAL):
        result = _persist_orders(factory, accepted, parsed, actor)
    return result


def _accept(
    factory: sessionmaker[Session],
    settings: Settings,
    source: Path,
    original_name: str,
    actor: Actor,
) -> intake.AcceptedFile | ImportResult:
    """Store a checked copy, or return the earlier import of the same bytes."""
    try:
        accepted = intake.accept(source, original_name, settings)
    except Exception as exc:
        # Intake removes its own partial copy; here the refusal is journaled, whatever it was.
        error = exc if isinstance(exc, AppError) else AppError(ErrorCode.INTERNAL)
        journal_rejection(factory, actor, error)
        if error is exc:
            raise
        raise error from exc

    duplicate = _existing_import(factory, accepted.sha256, actor)
    if duplicate is not None:
        # Intake has just stored the bytes again; keep them only if that import still needs them
        # (a file an operator rejected earlier must not come back into storage).
        _release_file(factory, settings, accepted.sha256)
        return duplicate
    return accepted


def resolve_review(
    factory: sessionmaker[Session],
    settings: Settings,
    import_file_id: int,
    decision: ReviewDecision,
) -> None:
    """Operator decision on a repeated invoice (R028)."""
    with _import_lock(factory):
        _resolve_review(factory, settings, import_file_id, decision)


def _resolve_review(
    factory: sessionmaker[Session],
    settings: Settings,
    import_file_id: int,
    decision: ReviewDecision,
) -> None:
    released: list[str] = []
    with session_scope(factory) as session:
        pending = session.get(ImportFile, import_file_id)
        if pending is None:
            raise AppError(ErrorCode.NOT_FOUND)
        if pending.status != ImportStatus.PENDING_REVIEW:
            raise AppError(ErrorCode.NOT_AWAITING_REVIEW)
        if decision is ReviewDecision.REJECT:
            pending.status = ImportStatus.REJECTED.value
            released.append(pending.sha256)
            action = AuditAction.IMPORT_REVIEW_REJECTED
        else:
            if decision is ReviewDecision.REPLACE:
                invoice_nos = {shipment.invoice_no for shipment in pending.shipments}
                earlier = active_imports_of(session, invoice_nos, exclude=pending.id)
                # Replacing retires whole earlier files. If one of them also holds invoices the
                # new file does not, replacing would silently drop those from analysis.
                uncovered = sorted(
                    {shipment.invoice_no for other in earlier for shipment in other.shipments}
                    - invoice_nos
                )
                if uncovered:
                    # How many, not which: invoice numbers are cells of the files (review WP3).
                    raise AppError(ErrorCode.REPLACE_WOULD_DROP, count=len(uncovered))
                for other in earlier:
                    other.status = ImportStatus.SUPERSEDED.value
                    released.append(other.sha256)
            pending.status = ImportStatus.IMPORTED.value
            action = (
                AuditAction.IMPORT_REVIEW_REPLACED
                if decision is ReviewDecision.REPLACE
                else AuditAction.IMPORT_REVIEW_KEPT_BOTH
            )
        audit_record(
            session,
            action,
            Outcome.SUCCESS,
            settings.actor,
            object_type=OBJECT_TYPE,
            object_id=str(pending.id),
        )
    # Only after the decision is committed: a failed commit must not cost the file.
    for sha256 in released:
        _release_file(factory, settings, sha256)


def _import_lock(factory: sessionmaker[Session]) -> AbstractContextManager[None]:
    return exclusive(factory, IMPORT_LOCK)


@contextmanager
def _rejecting(
    factory: sessionmaker[Session],
    settings: Settings,
    sha256: str,
    actor: Actor,
    fallback: ErrorCode,
) -> Iterator[None]:
    """Turn any failure into a catalogued refusal: release the file, journal, re-raise."""
    try:
        yield
    except Exception as exc:
        error = exc if isinstance(exc, AppError) else AppError(fallback)
        _release_file(factory, settings, sha256)
        journal_rejection(factory, actor, error)
        if error is exc:
            raise
        raise error from exc


def _release_file(factory: sessionmaker[Session], settings: Settings, sha256: str) -> None:
    """Delete the stored copy unless an import in a keeping status still refers to it."""
    with factory() as session:
        kept = session.scalar(
            select(ImportFile.id)
            .where(ImportFile.sha256 == sha256)
            .where(ImportFile.status.in_(FILE_KEEPING_STATUSES))
        )
    if kept is None:
        intake.stored_path(settings, sha256).unlink(missing_ok=True)


def _existing_import(
    factory: sessionmaker[Session], sha256: str, actor: Actor
) -> ImportResult | None:
    with session_scope(factory) as session:
        existing = session.scalar(select(ImportFile).where(ImportFile.sha256 == sha256))
        if existing is None:
            return None
        audit_record(
            session,
            AuditAction.IMPORT_DUPLICATE,
            Outcome.SUCCESS,
            actor,
            object_type=OBJECT_TYPE,
            object_id=str(existing.id),
        )
        logger.info("import.duplicate", extra={"import_id": existing.id})
        return ImportResult(
            import_file_id=existing.id,
            status=ImportStatus(existing.status),
            duplicate=True,
            shipments=existing.shipment_count,
            rows=existing.row_count,
            unknown_charges=existing.unknown_charge_count,
            products=existing.product_count,
            skipped_rows=existing.skipped_row_count,
        )


def _persist(
    factory: sessionmaker[Session],
    accepted: intake.AcceptedFile,
    parsed: dpd_invoice.ParsedInvoice,
    actor: Actor,
) -> ImportResult:
    with session_scope(factory) as session:
        earlier = _earlier_import_of_same_invoice(session, parsed.invoice_nos)
        status = ImportStatus.PENDING_REVIEW if earlier is not None else ImportStatus.IMPORTED
        import_file = ImportFile(
            source_type=SourceType.DPD_INVOICE.value,
            carrier=dpd_invoice.CARRIER,
            original_name=accepted.original_name,
            sha256=accepted.sha256,
            size_bytes=accepted.size_bytes,
            status=status.value,
            row_count=parsed.row_count,
            shipment_count=len(parsed.shipments),
            unknown_charge_count=len(parsed.unknown_charge_types),
            duplicate_of_id=earlier,
        )
        import_file.shipments = [_shipment(item) for item in parsed.shipments]
        session.add(import_file)
        session.flush()
        action = (
            AuditAction.IMPORT_PENDING_REVIEW
            if status is ImportStatus.PENDING_REVIEW
            else AuditAction.IMPORT_ACCEPTED
        )
        audit_record(
            session,
            action,
            Outcome.SUCCESS,
            actor,
            object_type=OBJECT_TYPE,
            object_id=str(import_file.id),
            details={
                "shipments": len(parsed.shipments),
                "rows": parsed.row_count,
                "unknown_charges": len(parsed.unknown_charge_types),
            },
        )
        logger.info(
            "import.accepted",
            extra={"import_id": import_file.id, "count": len(parsed.shipments)},
        )
        return ImportResult(
            import_file_id=import_file.id,
            status=status,
            duplicate=False,
            shipments=len(parsed.shipments),
            rows=parsed.row_count,
            unknown_charges=len(parsed.unknown_charge_types),
        )


def active_imports_of(
    session: Session, invoice_nos: set[str] | frozenset[str], exclude: int | None = None
) -> list[ImportFile]:
    query = (
        select(ImportFile)
        .join(Shipment, Shipment.import_file_id == ImportFile.id)
        .where(Shipment.invoice_no.in_(invoice_nos))
        .where(ImportFile.status == ImportStatus.IMPORTED.value)
        .distinct()
    )
    if exclude is not None:
        query = query.where(ImportFile.id != exclude)
    return list(session.scalars(query))


def _earlier_import_of_same_invoice(session: Session, invoice_nos: frozenset[str]) -> int | None:
    matches = active_imports_of(session, invoice_nos)
    return min((item.id for item in matches), default=None)


def _shipment(item: dpd_invoice.ParsedShipment) -> Shipment:
    return Shipment(
        carrier=dpd_invoice.CARRIER,
        invoice_no=item.invoice_no,
        consignment_no=item.consignment_no,
        primary_consignment_no=item.primary_consignment_no,
        client_id=item.client_id,
        payer_no=item.payer_no,
        service_date=item.service_date,
        sending_date=item.sending_date,
        origin_country=item.origin_country,
        destination_country=item.destination_country,
        service_kind=item.service_kind.value,
        row_kind=item.row_kind.value,
        dpd_weight=item.dpd_weight,
        parcel_count=item.parcel_count,
        header_price=item.header_price,
        total_price=item.total_price,
        customer_ref=item.customer_ref,
        sku_token=item.sku_token,
        content=item.content,
        source_row=item.source_row,
        charge_lines=[
            ChargeLine(
                charge_type=line.charge_type,
                raw_description=line.raw_description,
                source_consignment_no=line.source_consignment_no,
                scope=line.scope.value,
                is_header=line.is_header,
                is_known=line.is_known,
                amount=line.amount,
                currency="PLN",
                source_row=line.source_row,
            )
            for line in item.lines
        ],
    )


def journal_rejection(factory: sessionmaker[Session], actor: Actor, exc: AppError) -> None:
    with session_scope(factory) as session:
        audit_record(
            session,
            AuditAction.IMPORT_REJECTED,
            Outcome.REJECTED,
            actor,
            object_type=OBJECT_TYPE,
            details={"error_code": exc.code.value},
        )
    logger.warning("import.rejected", extra={"error_code": exc.code.value})


def _persist_orders(
    factory: sessionmaker[Session],
    accepted: intake.AcceptedFile,
    parsed: company_orders.ParsedOrderBook,
    actor: Actor,
) -> ImportResult:
    with session_scope(factory) as session:
        import_file = ImportFile(
            source_type=SourceType.COMPANY_ORDERS.value,
            carrier=company_orders.CARRIER,
            original_name=accepted.original_name,
            sha256=accepted.sha256,
            size_bytes=accepted.size_bytes,
            status=ImportStatus.IMPORTED.value,
            row_count=len(parsed.orders),
            file_date=parsed.day,
            file_date_source=parsed.day_source.value,
            product_count=len(parsed.products),
            skipped_row_count=parsed.skipped_rows,
        )
        import_file.products = [
            Product(
                article_number=item.article_number,
                ean=item.ean,
                length_cm=item.length_cm,
                width_cm=item.width_cm,
                height_cm=item.height_cm,
                gross_weight=item.gross_weight,
                book_volumetric_weight=item.book_volumetric_weight,
                volumetric_matches_book=item.volumetric_matches_book,
                implausible_dimensions=item.implausible_dimensions,
                source_row=item.source_row,
            )
            for item in parsed.products
        ]
        import_file.orders = [
            OrderRow(
                carrier=item.carrier,
                customer_ref=item.customer_ref,
                sku=item.sku,
                ean=item.ean,
                destination_country=item.destination_country,
                postal_code=item.postal_code,
                service_kind=item.service_kind.value,
                parcel_weight=item.parcel_weight,
                length_cm=item.length_cm,
                width_cm=item.width_cm,
                height_cm=item.height_cm,
                dpd_guarantee=item.dpd_guarantee,
                source_row=item.source_row,
            )
            for item in parsed.orders
        ]
        session.add(import_file)
        session.flush()
        audit_record(
            session,
            AuditAction.IMPORT_ORDERS_ACCEPTED,
            Outcome.SUCCESS,
            actor,
            object_type=OBJECT_TYPE,
            object_id=str(import_file.id),
            details={
                "day": parsed.day.isoformat(),
                "orders": len(parsed.orders),
                "products": len(parsed.products),
                "flagged_products": parsed.flagged_products,
                "skipped_rows": parsed.skipped_rows,
            },
        )
        logger.info(
            "import.accepted",
            extra={"import_id": import_file.id, "count": len(parsed.orders)},
        )
        return ImportResult(
            import_file_id=import_file.id,
            status=ImportStatus.IMPORTED,
            duplicate=False,
            shipments=0,
            rows=len(parsed.orders),
            unknown_charges=0,
            products=len(parsed.products),
            skipped_rows=parsed.skipped_rows,
        )
