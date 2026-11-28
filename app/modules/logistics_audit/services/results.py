"""Reading saved analyses for the interface: the list and the summary of one (R085, R087).

Amounts leave as strings with two decimals, never as binary floats (R002). The summary counts a
shipment once under every status it has, so a person sees both how many shipments need a look and
how many verdicts there are. Pickup requests are part of the invoice total but outside the audit
(R015): they have no verdicts and are not counted as shipments.

The disputed amount of the weight is split: DPD's heavier weight in DPD's favour, a lighter one in
ours; neither side is hidden (owner, 25.09.2026).
"""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.models import (
    AnalysisRun,
    AuditResult,
    AuditRule,
    AuditStatus,
    ChargeLine,
    Shipment,
    SourceType,
    analysis_invoice,
)

GROSZ = Decimal("0.01")
# Rules whose verdicts are money against a price list: their over- and undercharges add up.
PRICE_RULES = frozenset(
    {AuditRule.BASE_PRICE.value, AuditRule.LINE_PRICE.value, AuditRule.SURCHARGE.value}
)
# What the check's result calls a problem and what it calls unchecked: one definition for the
# screen's tabs and the Excel sheets (R110, R089). A problem is a suspected error in the invoice;
# unchecked is where evidence is short (R005).
PROBLEM_STATUSES = frozenset(
    {
        AuditStatus.OVERCHARGE.value,
        AuditStatus.UNDERCHARGE.value,
        AuditStatus.WEIGHT_DISCREPANCY.value,
        AuditStatus.UNKNOWN_CHARGE.value,
    }
)
UNCHECKED_STATUSES = frozenset(
    {
        AuditStatus.UNVERIFIABLE.value,
        AuditStatus.MISSING_DATA.value,
        AuditStatus.MISSING_TARIFF.value,
    }
)


def status_kind(status: str) -> str:
    if status in PROBLEM_STATUSES:
        return "problem"
    if status in UNCHECKED_STATUSES:
        return "unchecked"
    return "ok"


@dataclass(frozen=True)
class AnalysisRow:
    id: int
    performed_at: datetime
    is_reference: bool
    versions: list[str]
    shipments: int
    flagged: int


def list_analyses(session: Session) -> list[AnalysisRow]:
    """Every saved analysis, newest first."""
    runs = session.scalars(
        select(AnalysisRun).order_by(AnalysisRun.performed_at.desc(), AnalysisRun.id.desc())
    ).all()
    shipments: dict[int, set[int]] = defaultdict(set)
    flagged: dict[int, set[int]] = defaultdict(set)
    for run_id, shipment_id, status in session.execute(
        select(AuditResult.analysis_run_id, AuditResult.shipment_id, AuditResult.status)
    ):
        shipments[run_id].add(shipment_id)
        if status != AuditStatus.OK.value:
            flagged[run_id].add(shipment_id)
    return [
        AnalysisRow(
            id=run.id,
            performed_at=run.performed_at,
            is_reference=run.is_reference,
            versions=sorted(version.label for version in run.tariff_versions),
            shipments=len(shipments[run.id]),
            flagged=len(flagged[run.id]),
        )
        for run in runs
    ]


def analysis_summary(session: Session, run_id: int) -> dict[str, Any]:
    """The summary at the top of the main screen and the groups below it (R087)."""
    run = session.get(AnalysisRun, run_id)
    if run is None:
        raise AppError(ErrorCode.NOT_FOUND)
    invoice_files = [
        item.id for item in run.inputs if item.source_type == SourceType.DPD_INVOICE.value
    ]
    # Only the invoices the analysis judged: a file may hold others (R084).
    judged = select(analysis_invoice.c.invoice_no).where(
        analysis_invoice.c.analysis_run_id == run_id
    )
    totals: dict[str, Decimal] = defaultdict(Decimal)
    for invoice_no, total in session.execute(
        select(Shipment.invoice_no, Shipment.total_price).where(
            Shipment.import_file_id.in_(invoice_files), Shipment.invoice_no.in_(judged)
        )
    ):
        totals[invoice_no] += total

    rows = session.execute(
        select(AuditResult, ChargeLine.charge_type)
        .outerjoin(ChargeLine, AuditResult.charge_line_id == ChargeLine.id)
        .where(AuditResult.analysis_run_id == run_id)
    ).all()
    verdicts: Counter[str] = Counter()
    by_status: dict[str, set[int]] = defaultdict(set)
    groups: dict[tuple[str, str, str | None], list[int]] = defaultdict(list)
    overcharge = undercharge = dpd_favour = our_favour = Decimal(0)
    disputed_shipments: set[int] = set()
    problem_shipments: set[int] = set()
    for result, charge in rows:
        verdicts[result.status] += 1
        by_status[result.status].add(result.shipment_id)
        groups[(result.status, result.rule, charge)].append(result.shipment_id)
        if result.status in PROBLEM_STATUSES:
            problem_shipments.add(result.shipment_id)
        difference = result.difference
        if difference is None:
            continue
        if result.rule in PRICE_RULES:
            if result.status == AuditStatus.OVERCHARGE.value:
                overcharge += difference
            elif result.status == AuditStatus.UNDERCHARGE.value:
                undercharge -= difference
        elif result.rule == AuditRule.DISPUTED.value and difference != 0:
            disputed_shipments.add(result.shipment_id)
            if difference > 0:
                dpd_favour += difference
            else:
                our_favour -= difference
    return {
        "id": run.id,
        "performed_at": run.performed_at.isoformat(),
        "is_reference": run.is_reference,
        "versions": sorted(version.label for version in run.tariff_versions),
        "invoices": [
            {"invoice_no": number, "total": money_text(total)}
            for number, total in sorted(totals.items())
        ],
        "invoice_total": money_text(sum(totals.values(), Decimal(0))),
        "shipments": len({result.shipment_id for result, _ in rows}),
        "disputed_weight": {
            "dpd_favour": money_text(dpd_favour),
            "our_favour": money_text(our_favour),
            "shipments": len(disputed_shipments),
        },
        "price": {"overcharge": money_text(overcharge), "undercharge": money_text(undercharge)},
        # The four figures at the top of the result (R110): neither side is hidden.
        "problems": {
            "shipments": len(problem_shipments),
            "overpaid": money_text(overcharge + dpd_favour),
            "underpaid": money_text(undercharge + our_favour),
        },
        "shipments_by_status": {status: len(ids) for status, ids in by_status.items()},
        "verdicts_by_status": dict(verdicts),
        "groups": [
            {
                "status": status,
                "kind": status_kind(status),
                "rule": rule,
                "charge": charge,
                "verdicts": len(ids),
                "shipments": len(set(ids)),
            }
            for (status, rule, charge), ids in sorted(
                groups.items(), key=lambda item: (item[0][0], item[0][1], item[0][2] or "")
            )
        ],
    }


def analysis_row_json(row: AnalysisRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "performed_at": row.performed_at.isoformat(),
        "is_reference": row.is_reference,
        "versions": row.versions,
        "shipments": row.shipments,
        "flagged": row.flagged,
    }


def money_text(value: Decimal) -> str:
    return str(value.quantize(GROSZ, rounding=ROUND_HALF_UP))
