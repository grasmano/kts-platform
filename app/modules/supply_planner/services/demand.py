"""Demand marks and the demand history of a product in a warehouse (WP6 slice 4; SUP-04, SUP-05,
D-16, D-50, D-62).

Marks are set by planners (``supply_planner.edit``, D-62): a sales line marked one-off, and a past
period when the product was not there. Both are versions with origin class, reason and author,
journalled, and queue the recalculation of the pair they touch.

``history`` gathers for the pure ``domain.demand``: the lines from Erply with the class of their
document type (CAT-05) and the one-off marks, the stock history as business dates and the
outages. A stock period is turned into dates generously: a period that ends during a day covers
that day, so a week counts as without the product only when no part of it had stock.
"""

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Final
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.integrations.erply import read as erply_read
from app.modules.supply_planner.domain import demand as domain
from app.modules.supply_planner.models import (
    Outage,
    OutageVersion,
    SalesLineMark,
    SalesLineMarkVersion,
)
from app.modules.supply_planner.services import recalc, sku
from app.modules.supply_planner.services.versioning import Outcome, current_version, save_version

BUSINESS_TZ: Final = ZoneInfo("Europe/Tallinn")  # the business day of the platform
MAX_OUTAGE_DAYS: Final = 3 * 366

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.sales_line_marked": (
        "document_id",
        "stable_row_id",
        "one_off",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.outage_saved": (
        "product_id",
        "warehouse_id",
        "period_start",
        "period_end",
        "active",
        "origin",
        "reason",
        "created",
    ),
}


class InvalidValue(ValueError):
    """A refused value; the argument names it for the message."""


def _pair_scope(db: Session, product_id: int | None, warehouse_id: int | None) -> recalc.Scope:
    row = sku.current(db, product_id) if product_id is not None else None
    if row is not None and row.factory_id is not None and warehouse_id is not None:
        return recalc.Scope.of_pairs([(row.factory_id, warehouse_id)])
    return recalc.Scope.all()


def one_off_marks(db: Session) -> dict[tuple[int, int], bool]:
    """(document, stableRowID) -> marked one-off, for every current mark."""
    rows = db.execute(
        select(SalesLineMark.document_id, SalesLineMark.stable_row_id, SalesLineMarkVersion.one_off)
        .join(SalesLineMarkVersion, SalesLineMarkVersion.sales_line_mark_id == SalesLineMark.id)
        .where(SalesLineMarkVersion.valid_to.is_(None))
    ).all()
    return {(d, r): one_off for d, r, one_off in rows}


def mark_line(
    db: Session,
    actor: Actor,
    document_id: int,
    stable_row_id: int,
    one_off: bool,
    origin: Origin,
    reason: str,
) -> Outcome:
    """Mark a sales line one-off, or take the mark off (B05)."""
    if not erply_read.sales_row_exists(db, document_id, stable_row_id):
        return "missing"
    entity = db.scalars(
        select(SalesLineMark).where(
            SalesLineMark.document_id == document_id,
            SalesLineMark.stable_row_id == stable_row_id,
        )
    ).first()
    if entity is None:
        entity = SalesLineMark(document_id=document_id, stable_row_id=stable_row_id)
        db.add(entity)
        db.flush()
    outcome, _entity, _previous = save_version(
        db,
        actor,
        entity_model=SalesLineMark,
        version_model=SalesLineMarkVersion,
        link="sales_line_mark_id",
        entity_id=entity.id,
        values={"one_off": one_off},
        origin=origin,
        reason=reason,
        action="supply_planner.sales_line_marked",
        object_type="sales_line",
        details={"document_id": document_id, "stable_row_id": stable_row_id, "one_off": one_off},
    )
    if outcome == "saved":
        # The line's product is not looked up here: the mark may touch any pair.
        recalc.request(db, actor, recalc.Scope.all(), "sales_line_mark")
    return outcome


def current_outages(db: Session, product_id: int, warehouse_id: int) -> list[OutageVersion]:
    return list(
        db.scalars(
            select(OutageVersion)
            .where(
                OutageVersion.valid_to.is_(None),
                OutageVersion.product_id == product_id,
                OutageVersion.warehouse_id == warehouse_id,
            )
            .order_by(OutageVersion.period_start)
        ).all()
    )


def save_outage(
    db: Session,
    actor: Actor,
    outage_id: int | None,
    product_id: int,
    warehouse_id: int,
    start: date,
    end: date,
    active: bool,
    origin: Origin,
    reason: str,
    today: date,
) -> Outcome:
    """A past period without the product (SUP-05): it may not reach into the future."""
    if end < start:
        raise InvalidValue("period")
    if end > today:
        raise InvalidValue("future")
    if (end - start).days > MAX_OUTAGE_DAYS:
        raise InvalidValue("length")
    if product_id not in {p.id for p in sku.module_products(db)} or warehouse_id not in {
        w.id for w in sku.planning_warehouses(db)
    }:
        return "missing"
    if outage_id is not None:
        before = current_version(db, OutageVersion, "outage_id", outage_id)
        if before is None or (before.product_id, before.warehouse_id) != (product_id, warehouse_id):
            return "missing"
    outcome, _entity, _previous = save_version(
        db,
        actor,
        entity_model=Outage,
        version_model=OutageVersion,
        link="outage_id",
        entity_id=outage_id,
        values={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "period_start": start,
            "period_end": end,
            "active": active,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.outage_saved",
        object_type="outage",
        details={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "period_start": start.isoformat(),
            "period_end": end.isoformat(),
            "active": active,
        },
    )
    if outcome == "saved":
        recalc.request(db, actor, _pair_scope(db, product_id, warehouse_id), "outage")
    return outcome


def business_day(moment: datetime) -> date:
    return moment.astimezone(BUSINESS_TZ).date()


def stock_periods(rows: list[erply_read.StockRow]) -> list[domain.StockPeriod]:
    """Stock history as business dates; a period ending during a day covers that day."""
    periods: list[domain.StockPeriod] = []
    for row in rows:
        start = business_day(row.valid_from)
        end: date | None = None
        if row.valid_to is not None:
            local = row.valid_to.astimezone(BUSINESS_TZ)
            end = local.date()
            if local.time() != datetime.min.time():
                end += timedelta(days=1)
        periods.append(domain.StockPeriod(start, end, row.physical))
    return periods


def history(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    first_week: date,
    last_week: date,
    linked: Mapping[tuple[int, int], Decimal] | None = None,
) -> list[domain.DemandWeek]:
    """The weekly demand history of a product in a warehouse (SUP-05). ``linked``: quantities of
    lines that went to confirmed needs (D-18) — one-off, never in ``H``."""
    return domain.weekly_history(
        sales_lines(db, product, warehouse, first_week, linked),
        first_week,
        last_week,
        stock_periods(erply_read.stock_history(db, product.id, warehouse.id)),
        [
            domain.Outage(o.period_start, o.period_end)
            for o in current_outages(db, product.id, warehouse.id)
            if o.active
        ],
    )


def first_demand_day(
    db: Session, product: catalog_read.ProductFacts, warehouse: catalog_read.WarehouseFacts
) -> date | None:
    """The first day the pair sold anything of the class "demand" (CAT-05): the start of its
    history when no sales start is set (D-70), however short the window read."""
    if warehouse.source_system != "erply":
        return None
    types = [t for t, c in catalog_read.document_classes(db).items() if c == "demand"]
    return erply_read.first_sale_date(db, product.external_id, warehouse.external_id, types)


def sales_lines(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    since: date,
    linked: Mapping[tuple[int, int], Decimal] | None = None,
) -> list[domain.SalesLine]:
    """Lines from Erply with their document type's class and the one-off marks; a line partly
    linked to a confirmed need is split into its regular and its one-off part (D-18). A warehouse
    without Erply has no Erply lines."""
    if warehouse.source_system != "erply":
        return []
    classes = catalog_read.document_classes(db)
    marks = one_off_marks(db)
    found: list[domain.SalesLine] = []
    for row in erply_read.sales_rows(db, product.external_id, warehouse.external_id, since):
        if row.doc_date is None:
            continue
        ref = (row.document_id, row.stable_row_id)
        doc_class = classes.get(row.doc_type)
        if marks.get(ref, False):
            found.append(domain.SalesLine(row.doc_date, row.amount, doc_class, True))
            continue
        part = min(row.amount, (linked or {}).get(ref, Decimal(0)))
        if part > 0:
            found.append(domain.SalesLine(row.doc_date, part, doc_class, True))
        if row.amount - part:
            found.append(domain.SalesLine(row.doc_date, row.amount - part, doc_class, False))
    return found
