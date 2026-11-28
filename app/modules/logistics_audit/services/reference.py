"""The reference analysis and the comparison of two analyses, verdict by verdict (R072, R085).

A person marks an analysis they have checked as the reference: its verdicts are the expected
results of those real invoice lines. A later analysis — after a new price-list version, a new
rate, a new surcharge period — is compared with it, and every verdict that changed is listed with
what it was and what it is. The real lines stay in the local database; nothing of them goes into
the repository.

Verdicts are matched by what they judge: invoice number, consignment, rule and, for a line
verdict, the invoice line's own description and its place among lines of the same description.
Database ids are not used, so the comparison also holds across a new import of the same invoice.
"""

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.audit import AuditAction, Outcome
from app.modules.logistics_audit.audit import record as audit_record
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import session_scope
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.models import AnalysisRun, AuditResult, ChargeLine, Shipment

OBJECT_TYPE = "analysis_run"


@dataclass(frozen=True, order=True)
class VerdictKey:
    invoice_no: str
    consignment_no: str
    rule: str
    # The invoice line's description for a line verdict; None for a shipment verdict.
    line: str | None
    # Which of the shipment's lines with that description, counted from 1 in file order.
    occurrence: int


@dataclass(frozen=True)
class Verdict:
    status: str
    reason: str
    expected: Decimal | None


@dataclass(frozen=True)
class VerdictChange:
    key: VerdictKey
    # None: the verdict exists only in the other analysis.
    before: Verdict | None
    after: Verdict | None


@dataclass(frozen=True)
class RunComparison:
    base_run_id: int
    other_run_id: int
    changes: list[VerdictChange]
    unchanged: int
    # Labels of the price-list versions each analysis used.
    versions_before: list[str]
    versions_after: list[str]


def compare_runs(session: Session, base_run_id: int, other_run_id: int) -> RunComparison:
    """Every verdict that differs between two analyses, and how many stayed the same."""
    base = session.get(AnalysisRun, base_run_id)
    other = session.get(AnalysisRun, other_run_id)
    if base is None or other is None:
        raise AppError(ErrorCode.NOT_FOUND)
    before = _verdicts(session, base_run_id)
    after = _verdicts(session, other_run_id)
    changes = [
        VerdictChange(key, before.get(key), after.get(key))
        for key in sorted(before.keys() | after.keys())
        if before.get(key) != after.get(key)
    ]
    unchanged = sum(1 for key in before.keys() & after.keys() if before[key] == after[key])
    return RunComparison(
        base_run_id=base_run_id,
        other_run_id=other_run_id,
        changes=changes,
        unchanged=unchanged,
        versions_before=sorted(version.label for version in base.tariff_versions),
        versions_after=sorted(version.label for version in other.tariff_versions),
    )


def mark_reference(factory: sessionmaker[Session], settings: Settings, run_id: int) -> None:
    """Make an analysis the carrier's reference; the previous reference stops being one."""
    actor = settings.actor
    try:
        with session_scope(factory) as session:
            run = session.get(AnalysisRun, run_id)
            if run is None:
                raise AppError(ErrorCode.NOT_FOUND)
            # One reference per carrier: the old mark goes before the new one is set.
            session.execute(
                update(AnalysisRun)
                .where(AnalysisRun.carrier == run.carrier)
                .where(AnalysisRun.id != run.id)
                .values(is_reference=False)
            )
            session.flush()
            run.is_reference = True
            audit_record(
                session,
                AuditAction.ANALYSIS_REFERENCE_MARKED,
                Outcome.SUCCESS,
                actor,
                object_type=OBJECT_TYPE,
                object_id=str(run.id),
            )
    except AppError as error:
        with session_scope(factory) as session:
            audit_record(
                session,
                AuditAction.ANALYSIS_REFERENCE_MARKED,
                Outcome.REJECTED,
                actor,
                object_type=OBJECT_TYPE,
                object_id=str(run_id),
                details={"error_code": error.code.value},
            )
        raise


def compare_with_reference(session: Session, run_id: int) -> RunComparison | None:
    """The analysis compared with its carrier's reference, or None while there is none."""
    run = session.get(AnalysisRun, run_id)
    if run is None:
        raise AppError(ErrorCode.NOT_FOUND)
    reference = session.scalars(
        select(AnalysisRun)
        .where(AnalysisRun.carrier == run.carrier)
        .where(AnalysisRun.is_reference)
    ).first()
    if reference is None:
        return None
    return compare_runs(session, reference.id, run_id)


def _verdicts(session: Session, run_id: int) -> dict[VerdictKey, Verdict]:
    rows = session.execute(
        select(
            AuditResult, Shipment.invoice_no, Shipment.consignment_no, ChargeLine.raw_description
        )
        .join(Shipment, AuditResult.shipment_id == Shipment.id)
        .outerjoin(ChargeLine, AuditResult.charge_line_id == ChargeLine.id)
        .where(AuditResult.analysis_run_id == run_id)
        .order_by(Shipment.id, ChargeLine.source_row, AuditResult.rule)
    ).all()
    seen: Counter[tuple[str, str, str, str | None]] = Counter()
    verdicts = {}
    for result, invoice_no, consignment_no, line in rows:
        place = (invoice_no, consignment_no, result.rule, line)
        seen[place] += 1
        key = VerdictKey(invoice_no, consignment_no, result.rule, line, seen[place])
        verdicts[key] = Verdict(result.status, result.reason, result.expected)
    return verdicts
