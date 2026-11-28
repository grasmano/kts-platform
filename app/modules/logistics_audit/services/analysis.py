"""One analysis run over the active invoices: weight, technical limit, base price and the
surcharge lines (R085).

Every verdict of a run shares one saved analysis, which records the input files and the
price-list versions the prices were checked against (R009). The rules themselves live in
``weight_audit`` and ``tariff_audit``.
"""

from collections.abc import Collection

from sqlalchemy import insert, select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.audit import AuditAction, Outcome
from app.modules.logistics_audit.audit import record as audit_record
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import session_scope
from app.modules.logistics_audit.importers.dpd_invoice import CARRIER
from app.modules.logistics_audit.models import (
    ACTIVE_IMPORT_STATUSES,
    AnalysisRun,
    AuditStatus,
    ImportFile,
    Shipment,
    SourceType,
    TariffVersion,
    WeightProfile,
    analysis_invoice,
)
from app.modules.logistics_audit.services.disputed import disputed_result
from app.modules.logistics_audit.services.line_price import line_price_results
from app.modules.logistics_audit.services.linking import link_shipments
from app.modules.logistics_audit.services.other_charges import other_charge_results
from app.modules.logistics_audit.services.surcharges import load_reference, surcharge_results
from app.modules.logistics_audit.services.tariff_audit import base_price_result
from app.modules.logistics_audit.services.tolerances import load_tolerances, load_weight_tolerance
from app.modules.logistics_audit.services.weight_audit import (
    limit_result,
    profile_for,
    weight_result,
)

ACTIVE = [status.value for status in ACTIVE_IMPORT_STATUSES]


def run_analysis(
    factory: sessionmaker[Session],
    settings: Settings,
    invoice_nos: Collection[str] | None = None,
    file_ids: Collection[int] | None = None,
) -> int:
    """Audit every shipment of the active invoices, or of those numbered; return the saved
    analysis's id. Every active order file takes part: an order may belong to any invoice.

    With ``file_ids`` the analysis takes exactly those files (R108): every invoice of the chosen
    invoice files, and orders only from the chosen order files.
    """
    with session_scope(factory) as session:
        profiles = list(session.scalars(select(WeightProfile)))
        invoice_files = select(ImportFile).where(
            ImportFile.source_type == SourceType.DPD_INVOICE.value
        )
        order_files = select(ImportFile).where(
            ImportFile.source_type == SourceType.COMPANY_ORDERS.value
        )
        if file_ids is not None:
            invoice_files = invoice_files.where(ImportFile.id.in_(file_ids))
            order_files = order_files.where(ImportFile.id.in_(file_ids))
        else:
            invoice_files = invoice_files.where(ImportFile.status.in_(ACTIVE))
            order_files = order_files.where(ImportFile.status.in_(ACTIVE))
        if invoice_nos is not None:
            invoice_files = invoice_files.where(
                ImportFile.id.in_(
                    select(Shipment.import_file_id).where(Shipment.invoice_no.in_(invoice_nos))
                )
            )
        inputs = sorted(
            [*session.scalars(invoice_files), *session.scalars(order_files)],
            key=lambda item: item.id,
        )
        judged = (
            set(invoice_nos)
            if invoice_nos is not None
            else set(
                session.scalars(
                    select(Shipment.invoice_no)
                    .distinct()
                    .where(
                        Shipment.import_file_id.in_(invoice_files.with_only_columns(ImportFile.id))
                    )
                )
            )
        )
        run = AnalysisRun(carrier=CARRIER, actor=settings.actor.login, inputs=inputs)
        session.add(run)
        session.flush()
        if judged:
            session.execute(
                insert(analysis_invoice),
                [{"analysis_run_id": run.id, "invoice_no": number} for number in sorted(judged)],
            )
        # Loaded once and before any result: without a global threshold nothing is judged.
        tolerances = load_tolerances(session, CARRIER)
        weight_thresholds = load_weight_tolerance(session, CARRIER)
        surcharges = load_reference(session, CARRIER)
        links = link_shipments(session, settings, invoice_nos, file_ids)
        flagged: set[int] = set()
        versions: dict[int, TariffVersion] = {}
        for link in links:
            shipment = link.shipment
            profile = profile_for(profiles, shipment)
            weight, expected = weight_result(link, profile, settings, weight_thresholds)
            limit = limit_result(link, profile, expected)
            price, version = base_price_result(session, shipment, tolerances)
            priced_lines, line_version = line_price_results(session, shipment, tolerances)
            dispute, dispute_version = disputed_result(session, shipment, weight, expected, profile)
            for used in (version, line_version, dispute_version):
                if used is not None:
                    versions[used.id] = used
            for result in (
                weight,
                limit,
                price,
                dispute,
                *priced_lines,
                *surcharge_results(shipment, surcharges, tolerances),
                *other_charge_results(shipment),
            ):
                if result is None:
                    continue
                result.analysis_run_id = run.id
                result.shipment_id = shipment.id
                session.add(result)
                if result.status != AuditStatus.OK:
                    flagged.add(shipment.id)
        run.tariff_versions = [versions[key] for key in sorted(versions)]
        audit_record(
            session,
            AuditAction.ANALYSIS_COMPLETED,
            Outcome.SUCCESS,
            settings.actor,
            object_type="analysis_run",
            object_id=str(run.id),
            details={"shipments": len(links), "flagged": len(flagged)},
        )
        return run.id
