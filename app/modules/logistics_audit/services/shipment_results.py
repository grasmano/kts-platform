"""Reading the shipments of a saved analysis for the interface: the list and the card (R007, R086).

A shipment belongs to an analysis through its verdicts. Pickup requests have none, so they are in
no list and have no card (R015). The list filters on one verdict at a time: status, rule and
charge must all hold for the same verdict, which is how a group of the summary opens into its
shipments (R087). The card shows the shipment, its invoice lines, every verdict with its reason
written in the reader's language, and the order and product the verdicts used. The model keeps
no recipient name, street, city or contact (R021i), so none can reach the card.

Amounts leave as strings with two decimals; weights and measures as exact decimal strings, never
as binary floats (R002).
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Subquery, case, func, or_, select
from sqlalchemy.orm import Session

from app.modules.logistics_audit.config import Language
from app.modules.logistics_audit.db import FOLD_FUNCTION
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.models import (
    AnalysisRun,
    AuditResult,
    AuditRule,
    AuditStatus,
    ChargeLine,
    OrderRow,
    Product,
    ServiceKind,
    Shipment,
    TariffVersion,
)
from app.modules.logistics_audit.services.results import (
    PRICE_RULES,
    PROBLEM_STATUSES,
    UNCHECKED_STATUSES,
    money_text,
)
from app.modules.logistics_audit.services.weight_steps import weight_steps

# Verdicts on the whole shipment come first, in the order the analysis reasons: weight, limit,
# price, then what the weight discrepancy costs; verdicts on invoice lines follow their lines.
RULE_ORDER = {
    rule.value: index
    for index, rule in enumerate(
        (
            AuditRule.WEIGHT,
            AuditRule.TECHNICAL_LIMIT,
            AuditRule.BASE_PRICE,
            AuditRule.DISPUTED,
            AuditRule.SURCHARGE,
            AuditRule.LINE_PRICE,
            AuditRule.OTHER_CHARGE,
        )
    )
}
# Rules whose figures are money in PLN; the others weigh in kilograms.
MONEY_RULES = PRICE_RULES | {AuditRule.DISPUTED.value}


@dataclass(frozen=True)
class ShipmentFilter:
    """Conditions on one verdict; ``None`` leaves a condition out."""

    status: str | None = None
    rule: str | None = None
    # The invoice's own name of the judged line; only per-line verdicts have one.
    charge: str | None = None
    # A tab of the result (R110): shipments with a problem, most at stake first, or with a
    # verdict short of evidence.
    view: str | None = None
    # Search (R109): part of the consignment number, the customer reference or the article.
    q: str | None = None
    # A column chosen on the screen (R122) and its direction; ``None`` keeps the tab's own order.
    sort: "SortKey | None" = None
    descending: bool = False


# What one verdict says may have been paid too much (R110): an overcharge against a price list,
# or the price of DPD's heavier weight (R006); a shortfall in our favour is not at stake. One SQL
# expression for the list, its sum per shipment and the report's rows.
_POSITIVE = AuditResult.difference > Decimal(0)
STAKE = case(
    (
        AuditResult.rule.in_(PRICE_RULES)
        & (AuditResult.status == AuditStatus.OVERCHARGE.value)
        & _POSITIVE,
        AuditResult.difference,
    ),
    ((AuditResult.rule == AuditRule.DISPUTED.value) & _POSITIVE, AuditResult.difference),
    else_=None,
)

# The list's columns a person may sort by (R122); "at_stake" is the per-shipment sum below and
# "kind" follows the word the reader sees (``_kind_order``).
SORT_COLUMNS: dict[str, Any] = {
    "consignment": Shipment.consignment_no,
    "reference": Shipment.customer_ref,
    "date": Shipment.sending_date,
    "country": Shipment.destination_country,
    "weight": Shipment.dpd_weight,
    "total": Shipment.total_price,
}
SortKey = Literal[
    "consignment", "reference", "date", "kind", "country", "weight", "total", "at_stake"
]

PROBLEMS_VIEW = "problems"
UNCHECKED_VIEW = "unchecked"
VIEW_STATUSES = {PROBLEMS_VIEW: PROBLEM_STATUSES, UNCHECKED_VIEW: UNCHECKED_STATUSES}
LIKE_ESCAPE = "\\"


def list_shipments(
    session: Session,
    run_id: int,
    filters: ShipmentFilter,
    page: int,
    page_size: int | None,
    language: Language,
) -> dict[str, Any]:
    """One page of the analysis' shipments with a verdict matching ``filters``, in invoice order;
    the problems tab puts the shipments most at stake first, a chosen column overrides both
    (R122). Only the page is read; ``page_size`` ``None`` is the whole list (R120)."""
    _require_run(session, run_id)
    matching = select(AuditResult.shipment_id).where(AuditResult.analysis_run_id == run_id)
    if filters.status is not None:
        matching = matching.where(AuditResult.status == filters.status)
    if filters.rule is not None:
        matching = matching.where(AuditResult.rule == filters.rule)
    if filters.charge is not None:
        matching = matching.join(ChargeLine, AuditResult.charge_line_id == ChargeLine.id).where(
            ChargeLine.charge_type == filters.charge
        )
    if filters.view is not None:
        matching = matching.where(AuditResult.status.in_(VIEW_STATUSES[filters.view]))
    stakes = _stakes(run_id)
    chosen = (
        select(Shipment, stakes.c.stake)
        .outerjoin(stakes, stakes.c.shipment_id == Shipment.id)
        .where(Shipment.id.in_(matching))
    )
    # PostgreSQL lower() on the column, so the same lower() here (casefold would turn "ß" into
    # "ss" and miss what the database folds as "ß").
    needle = (filters.q or "").strip().lower()
    if needle:
        pattern = "%" + _escape_like(needle) + "%"
        chosen = chosen.where(
            or_(
                *(
                    getattr(func, FOLD_FUNCTION)(column).like(pattern, escape=LIKE_ESCAPE)
                    for column in (
                        Shipment.consignment_no,
                        Shipment.customer_ref,
                        Shipment.sku_token,
                    )
                )
            )
        )
    invoice_order = (Shipment.import_file_id, Shipment.source_row, Shipment.id)
    if filters.sort is not None:
        # The whole list is sorted, not the page shown; an empty value goes last either way and
        # equal values keep the invoice's order.
        if filters.sort == "at_stake":
            column = stakes.c.stake
        elif filters.sort == "kind":
            column = _kind_order(language)
        else:
            column = SORT_COLUMNS[filters.sort]
        ordered = column.desc() if filters.descending else column.asc()
        chosen = chosen.order_by(ordered.nulls_last(), *invoice_order)
    elif filters.view == PROBLEMS_VIEW:
        # Most at stake first; the rest keep the invoice's order.
        chosen = chosen.order_by(stakes.c.stake.desc().nulls_last(), *invoice_order)
    else:
        chosen = chosen.order_by(*invoice_order)
    total = session.scalar(select(func.count()).select_from(chosen.subquery())) or 0
    if page_size is not None:
        chosen = chosen.offset((page - 1) * page_size).limit(page_size)
    found = session.execute(chosen).tuples().all()
    page_ids = [shipment.id for shipment, _ in found]
    statuses: dict[int, set[str]] = defaultdict(set)
    if page_ids:
        for shipment_id, status in session.execute(
            select(AuditResult.shipment_id, AuditResult.status).where(
                AuditResult.analysis_run_id == run_id,
                AuditResult.shipment_id.in_(page_ids),
            )
        ):
            statuses[shipment_id].add(status)
    return {
        "total": total,
        "page": page,
        "page_size": page_size,
        "shipments": [
            {
                "id": item.id,
                "invoice_no": item.invoice_no,
                "consignment_no": item.consignment_no,
                "customer_ref": item.customer_ref,
                "service_kind": item.service_kind,
                "destination_country": item.destination_country,
                "sending_date": _day(item.sending_date),
                "dpd_weight": _exact(item.dpd_weight),
                "parcel_count": item.parcel_count,
                "total_price": money_text(item.total_price),
                "at_stake": money_text(stake) if stake is not None else None,
                "statuses": sorted(statuses[item.id]),
            }
            for item, stake in found
        ],
    }


def _kind_order(language: Language) -> Any:
    """The kinds of delivery in the order of the words shown in ``language``, not of their codes
    (review 4S-5): the column reads as it sorts."""
    kinds = sorted(
        ServiceKind, key=lambda kind: translate(f"ui.kind.{kind.value}", language).casefold()
    )
    return case({kind.value: rank for rank, kind in enumerate(kinds)}, value=Shipment.service_kind)


def _stakes(run_id: int) -> Subquery:
    """What each shipment of the analysis may have been overcharged, where anything (R110). In
    SQL, so that the list reads one page, not the whole analysis."""
    return (
        select(AuditResult.shipment_id, func.sum(STAKE).label("stake"))
        .where(AuditResult.analysis_run_id == run_id)
        .group_by(AuditResult.shipment_id)
        .subquery()
    )


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def shipment_card(
    session: Session, run_id: int, shipment_id: int, language: Language
) -> dict[str, Any]:
    """Everything the analysis knows about one shipment, reasons in ``language`` (R007)."""
    _require_run(session, run_id)
    rows = sorted(
        session.execute(
            select(AuditResult, ChargeLine)
            .outerjoin(ChargeLine, AuditResult.charge_line_id == ChargeLine.id)
            .where(AuditResult.analysis_run_id == run_id, AuditResult.shipment_id == shipment_id)
        ).tuples(),
        key=lambda row: (row[1].source_row if row[1] else -1, RULE_ORDER[row[0].rule]),
    )
    if not rows:
        raise AppError(ErrorCode.NOT_FOUND)
    shipment = session.get(Shipment, shipment_id)
    assert shipment is not None  # a verdict cannot outlive its shipment (ON DELETE CASCADE)
    version_ids = {result.tariff_version_id for result, _ in rows} - {None}
    versions = {
        version_id: label
        for version_id, label in session.execute(
            select(TariffVersion.id, TariffVersion.label).where(TariffVersion.id.in_(version_ids))
        )
    }
    # Every verdict that used an order or a product names the same one: the shipment's link.
    order_id = next((result.order_row_id for result, _ in rows if result.order_row_id), None)
    product_id = next((result.product_id for result, _ in rows if result.product_id), None)
    order = session.get(OrderRow, order_id) if order_id is not None else None
    product = session.get(Product, product_id) if product_id is not None else None
    by_rule = {result.rule: result for result, line in rows if line is None}
    # A line is marked when a verdict on it is a problem (R118): the same definition as the tabs.
    problem_lines = {
        result.charge_line_id for result, _ in rows if result.status in PROBLEM_STATUSES
    }
    return {
        "analysis_id": run_id,
        "shipment": _shipment(shipment),
        "charge_lines": [
            _line(line, line.id in problem_lines)
            for line in sorted(shipment.charge_lines, key=lambda x: x.source_row)
        ],
        "verdicts": [_verdict(result, line, versions, language) for result, line in rows],
        "weight_steps": weight_steps(
            session,
            by_rule.get(AuditRule.WEIGHT.value),
            by_rule.get(AuditRule.TECHNICAL_LIMIT.value),
        ),
        "order": _order(order) if order is not None else None,
        "product": _product(product) if product is not None else None,
    }


def _require_run(session: Session, run_id: int) -> None:
    if session.get(AnalysisRun, run_id) is None:
        raise AppError(ErrorCode.NOT_FOUND)


def _shipment(item: Shipment) -> dict[str, Any]:
    return {
        "id": item.id,
        "invoice_no": item.invoice_no,
        "consignment_no": item.consignment_no,
        "primary_consignment_no": item.primary_consignment_no,
        "client_id": item.client_id,
        "service_kind": item.service_kind,
        "service_date": _day(item.service_date),
        "sending_date": _day(item.sending_date),
        "origin_country": item.origin_country,
        "destination_country": item.destination_country,
        "dpd_weight": _exact(item.dpd_weight),
        "parcel_count": item.parcel_count,
        "header_price": money_text(item.header_price),
        "total_price": money_text(item.total_price),
        "customer_ref": item.customer_ref,
        "sku": item.sku_token,
        "content": item.content,
    }


def _line(line: ChargeLine, problem: bool) -> dict[str, Any]:
    return {
        "id": line.id,
        "charge_type": line.charge_type,
        "parcel": line.source_consignment_no,
        "scope": line.scope,
        "is_header": line.is_header,
        "is_known": line.is_known,
        "amount": money_text(line.amount),
        "currency": line.currency,
        "problem": problem,
    }


def _verdict(
    result: AuditResult, line: ChargeLine | None, versions: dict[int, str], language: Language
) -> dict[str, Any]:
    in_money = result.rule in MONEY_RULES
    figure = money_text if in_money else _exact
    return {
        "id": result.id,
        "rule": result.rule,
        "status": result.status,
        "reason": result.reason,
        "problem": result.status in PROBLEM_STATUSES,
        "text": translate(f"result.{result.rule}.{result.reason}", language, **result.params),
        "charge_line_id": result.charge_line_id,
        "charge": line.charge_type if line is not None else None,
        "unit": "PLN" if in_money else "kg",
        "expected": None if result.expected is None else figure(result.expected),
        "actual": None if result.actual is None else figure(result.actual),
        "difference": None if result.difference is None else figure(result.difference),
        "params": result.params,
        "tariff_version": versions.get(result.tariff_version_id)
        if result.tariff_version_id is not None
        else None,
        "order_row_id": result.order_row_id,
        "product_id": result.product_id,
    }


def _order(order: OrderRow) -> dict[str, Any]:
    return {
        "id": order.id,
        "file": order.import_file.original_name,
        "file_date": _day(order.import_file.file_date),
        "carrier": order.carrier,
        "customer_ref": order.customer_ref,
        "sku": order.sku,
        "ean": order.ean,
        "destination_country": order.destination_country,
        "postal_code": order.postal_code,
        "service_kind": order.service_kind,
        "parcel_weight": _exact(order.parcel_weight),
        "length_cm": _exact(order.length_cm),
        "width_cm": _exact(order.width_cm),
        "height_cm": _exact(order.height_cm),
        "dpd_guarantee": order.dpd_guarantee,
    }


def _product(product: Product) -> dict[str, Any]:
    return {
        "id": product.id,
        "file": product.import_file.original_name,
        "article_number": product.article_number,
        "ean": product.ean,
        "gross_weight": _exact(product.gross_weight),
        "length_cm": _exact(product.length_cm),
        "width_cm": _exact(product.width_cm),
        "height_cm": _exact(product.height_cm),
        "book_volumetric_weight": _exact(product.book_volumetric_weight),
        "implausible_dimensions": product.implausible_dimensions,
    }


def _exact(value: Decimal | None) -> str | None:
    """The stored value without trailing zeros and never in exponent form: 12.500000 -> 12.5."""
    return None if value is None else format(value.normalize(), "f")


def _day(value: date | None) -> str | None:
    return None if value is None else value.isoformat()
