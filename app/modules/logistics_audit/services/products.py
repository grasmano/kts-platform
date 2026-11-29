"""The "By product" tab: our weight of a product and the spread of DPD's weights (R113).

The owner (29.09.2026): the same large boiler is billed at different weights in different
shipments. A product is the article the weight check linked in the product master; its
shipments are gathered with our weight and DPD's side by side. Nothing is reckoned anew: our
weight is the weight verdict's expected one, the limit's conclusion the tab "Technical limit"'s
(``limit_conclusion``). Weights leave as strings with two decimals (R002).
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
    AuditStatus,
    ChargeLine,
    Product,
    Shipment,
)
from app.modules.logistics_audit.services.results import money_text
from app.modules.logistics_audit.services.weight_steps import limit_conclusion


def products_tab(session: Session, run_id: int) -> dict[str, Any]:
    if session.get(AnalysisRun, run_id) is None:
        raise AppError(ErrorCode.NOT_FOUND)
    judged = select(AuditResult.shipment_id).where(AuditResult.analysis_run_id == run_id)
    verdicts: dict[tuple[int, str], AuditResult] = {
        (result.shipment_id, result.rule): result
        for result in session.scalars(
            select(AuditResult).where(
                AuditResult.analysis_run_id == run_id,
                AuditResult.rule.in_([AuditRule.WEIGHT.value, AuditRule.TECHNICAL_LIMIT.value]),
            )
        )
    }
    product_ids = {
        result.product_id
        for (_, rule), result in verdicts.items()
        if rule == AuditRule.WEIGHT.value and result.product_id is not None
    }
    articles = {
        product_id: article
        for product_id, article in session.execute(
            select(Product.id, Product.article_number).where(Product.id.in_(product_ids))
        )
    }
    charged: dict[int, Decimal] = defaultdict(Decimal)
    for shipment_id, amount in session.execute(
        select(ChargeLine.shipment_id, ChargeLine.amount).where(
            ChargeLine.charge_type == TECHNICAL_LIMIT_CHARGE, ChargeLine.shipment_id.in_(judged)
        )
    ):
        charged[shipment_id] += amount
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    without_product = 0
    # In the invoice's order, so that equal items keep it whatever the database returns (D-57).
    invoice_order = (Shipment.import_file_id, Shipment.source_row, Shipment.id)
    for shipment in session.scalars(
        select(Shipment).where(Shipment.id.in_(judged)).order_by(*invoice_order)
    ):
        weight = verdicts.get((shipment.id, AuditRule.WEIGHT.value))
        article = articles.get(weight.product_id) if weight and weight.product_id else None
        if weight is None or article is None:
            without_product += 1
            continue
        limit = verdicts.get((shipment.id, AuditRule.TECHNICAL_LIMIT.value))
        grouped[article].append(_item(shipment, weight, limit, charged.get(shipment.id)))
    products = [_product(article, items) for article, items in grouped.items()]
    # The widest spread of DPD's weight first: that is where one product is billed unevenly.
    products.sort(key=lambda item: (-_spread(item), item["article"]))
    return {"products": products, "without_product": without_product}


def _spread(product: dict[str, Any]) -> Decimal:
    if product["dpd_max"] is None or product["dpd_min"] is None:
        return Decimal(0)
    return Decimal(product["dpd_max"]) - Decimal(product["dpd_min"])


def _item(
    shipment: Shipment, weight: AuditResult, limit: AuditResult | None, charged: Decimal | None
) -> dict[str, Any]:
    return {
        "shipment_id": shipment.id,
        "consignment_no": shipment.consignment_no,
        "sending_date": shipment.sending_date.isoformat() if shipment.sending_date else None,
        "service_kind": shipment.service_kind,
        "destination_country": shipment.destination_country,
        "dpd_weight": money_text(shipment.dpd_weight) if shipment.dpd_weight is not None else None,
        "expected": weight.params.get("expected"),
        "discrepancy": weight.status == AuditStatus.WEIGHT_DISCREPANCY.value,
        "limit_charged": money_text(charged) if charged is not None else None,
        "limit_conclusion": limit_conclusion(limit) if charged is not None else None,
    }


def _product(article: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    # DPD's heaviest first, side by side.
    items.sort(
        key=lambda item: (
            item["dpd_weight"] is None,
            -Decimal(item["dpd_weight"] or 0),
            item["consignment_no"],
        )
    )
    ours = [Decimal(item["expected"]) for item in items if item["expected"] is not None]
    dpd = [Decimal(item["dpd_weight"]) for item in items if item["dpd_weight"] is not None]
    return {
        "article": article,
        "shipments": len(items),
        "ours_min": money_text(min(ours)) if ours else None,
        "ours_max": money_text(max(ours)) if ours else None,
        "dpd_min": money_text(min(dpd)) if dpd else None,
        "dpd_avg": money_text(sum(dpd, Decimal(0)) / len(dpd)) if dpd else None,
        "dpd_max": money_text(max(dpd)) if dpd else None,
        "discrepancies": sum(1 for item in items if item["discrepancy"]),
        "limit_charged": sum(1 for item in items if item["limit_charged"] is not None),
        "limit_doubtful": sum(1 for item in items if item["limit_conclusion"] == "doubtful"),
        "shipments_list": items,
    }
