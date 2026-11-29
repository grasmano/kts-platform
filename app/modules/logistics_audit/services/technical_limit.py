"""The "Technical limit" tab: is each charge for exceeding the technical limit well founded (R112)?

The customer's main question (owner, 29.09.2026). The analysis already holds the answer: the
technical-limit verdict knows whether the customer's own weight crosses the limit
(``company_weight_over_limit``), and the weight verdict how that weight was reached — gross,
volumetric from the box and the divisor. This gathers them per charged shipment:

- ``unfounded``: not even DPD's own weight crosses the limit, yet the charge is there;
- ``doubtful``: DPD's weight crosses it, the customer's does not (R006, D27);
- ``no_data``: the customer's weight is unknown — no article, or none in the master;
- ``unverifiable``: several parcels, whose single weights the invoice does not give (R062);
- ``founded``: the customer's weight crosses the limit too.

Doubtful charges come first, the most expensive on top. Amounts leave as strings (R002).
"""

from collections import defaultdict
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.dpd_invoice import TECHNICAL_LIMIT_CHARGE
from app.modules.logistics_audit.models import (
    AnalysisRun,
    AuditResult,
    AuditRule,
    ChargeLine,
    Product,
    Shipment,
)
from app.modules.logistics_audit.services.results import money_text
from app.modules.logistics_audit.services.weight_steps import (
    box_sides,
    limit_conclusion,
    measured_box,
)

# The order of the tab: what needs a look first.
CONCLUSIONS = ("unfounded", "doubtful", "no_data", "unverifiable", "founded")


def technical_limit_tab(session: Session, run_id: int) -> dict[str, Any]:
    if session.get(AnalysisRun, run_id) is None:
        raise AppError(ErrorCode.NOT_FOUND)
    judged = select(AuditResult.shipment_id).where(AuditResult.analysis_run_id == run_id)
    charged: dict[int, Decimal] = defaultdict(Decimal)
    for shipment_id, amount in session.execute(
        select(ChargeLine.shipment_id, ChargeLine.amount).where(
            ChargeLine.charge_type == TECHNICAL_LIMIT_CHARGE,
            ChargeLine.shipment_id.in_(judged),
        )
    ):
        charged[shipment_id] += amount
    verdicts: dict[tuple[int, str], AuditResult] = {
        (result.shipment_id, result.rule): result
        for result in session.scalars(
            select(AuditResult).where(
                AuditResult.analysis_run_id == run_id,
                AuditResult.shipment_id.in_(charged),
                AuditResult.rule.in_([AuditRule.WEIGHT.value, AuditRule.TECHNICAL_LIMIT.value]),
            )
        )
    }
    # Equal conclusions and amounts keep the invoice's order: PostgreSQL returns rows in no order
    # of its own, SQLite gave them by insertion (parity, D-57).
    shipments = session.scalars(
        select(Shipment)
        .where(Shipment.id.in_(charged))
        .order_by(Shipment.import_file_id, Shipment.source_row, Shipment.id)
    ).all()
    rows = []
    for shipment in shipments:
        weight = verdicts.get((shipment.id, AuditRule.WEIGHT.value))
        limit = verdicts.get((shipment.id, AuditRule.TECHNICAL_LIMIT.value))
        rows.append(_row(session, shipment, charged[shipment.id], weight, limit))
    rows.sort(key=lambda row: (CONCLUSIONS.index(row["conclusion"]), -Decimal(row["charged"])))
    # Apart: a charge without basis stands whatever our weight, a doubtful one by our weight only.
    unfounded = [row for row in rows if row["conclusion"] == "unfounded"]
    doubtful = [row for row in rows if row["conclusion"] == "doubtful"]
    return {
        "summary": {
            "charged": len(rows),
            "charged_amount": money_text(sum(charged.values(), Decimal(0))),
            "unfounded": len(unfounded),
            "unfounded_amount": _total(unfounded),
            "doubtful": len(doubtful),
            "doubtful_amount": _total(doubtful),
            "no_data": sum(1 for row in rows if row["conclusion"] == "no_data"),
            "unverifiable": sum(1 for row in rows if row["conclusion"] == "unverifiable"),
            "founded": sum(1 for row in rows if row["conclusion"] == "founded"),
        },
        "rows": rows,
    }


def _total(rows: list[dict[str, Any]]) -> str:
    return money_text(sum((Decimal(row["charged"]) for row in rows), Decimal(0)))


def _row(
    session: Session,
    shipment: Shipment,
    charged: Decimal,
    weight: AuditResult | None,
    limit: AuditResult | None,
) -> dict[str, Any]:
    params = weight.params if weight is not None else {}
    limit_params = limit.params if limit is not None else {}
    return {
        "shipment_id": shipment.id,
        "invoice_no": shipment.invoice_no,
        "consignment_no": shipment.consignment_no,
        "customer_ref": shipment.customer_ref,
        "sending_date": shipment.sending_date.isoformat() if shipment.sending_date else None,
        "destination_country": shipment.destination_country,
        "article": _article(session, weight),
        "dimensions": _dimensions(session, weight),
        "gross": params.get("gross"),
        "volumetric": params.get("volumetric"),
        "divisor": params.get("divisor"),
        "expected": params.get("expected"),
        "dpd_weight": money_text(shipment.dpd_weight) if shipment.dpd_weight is not None else None,
        "limit": limit_params.get("limit"),
        "charged": money_text(charged),
        "conclusion": limit_conclusion(limit),
    }


def _article(session: Session, weight: AuditResult | None) -> str | None:
    if weight is None:
        return None
    if weight.product_id is not None:
        found = session.get(Product, weight.product_id)
        if found is not None:
            return found.article_number
    article = weight.params.get("article")
    return article if isinstance(article, str) else None


def _dimensions(session: Session, weight: AuditResult | None) -> list[str] | None:
    """The box the customer's weight was reckoned on — the same one the weight audit took."""
    found = measured_box(session, weight)
    return box_sides(found[1]) if found is not None else None
