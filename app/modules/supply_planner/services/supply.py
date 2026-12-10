"""Incoming goods and the earliest possible arrival of a product in a warehouse (WP6 slice 8;
SUP-09, SUP-12, D-17, D-52, D-62).

- Manual inbounds and the manual stock of warehouses without Erply are set by planners
  (``supply_planner.edit``) as versions, journalled, queueing the recalculation of their pair.
- ``incoming`` places open purchase order lines and manual inbounds in the weeks of the horizon
  (``domain.receipts``).
- ``earliest_arrival`` — ``a_min``: ordering today, along the default route of the product's
  factory to the warehouse, by the stages' days and the factory's calendar. What is missing is
  named, never substituted: no factory, no default route, a stage without days, no calendar.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any, Final, cast

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.core.types import utc_now
from app.integrations.erply import read as erply_read
from app.modules.supply_planner.domain import calendar as calendar_domain
from app.modules.supply_planner.domain import receipts as domain
from app.modules.supply_planner.models import (
    ManualInbound,
    ManualInboundVersion,
    ManualStock,
    ManualStockVersion,
)
from app.modules.supply_planner.services import logistics, orders, plan, recalc, sku
from app.modules.supply_planner.services.versioning import Outcome, current_version, save_version

MAX_QUANTITY: Final = Decimal("1000000000")

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.inbound_saved": (
        "product_id",
        "warehouse_id",
        "day",
        "quantity",
        "active",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.stock_counted": (
        "product_id",
        "warehouse_id",
        "counted_on",
        "physical",
        "reserved",
        "origin",
        "reason",
        "created",
    ),
}


class InvalidValue(ValueError):
    """A refused value; the argument names it for the message."""


def current_inbounds(db: Session, product_id: int, warehouse_id: int) -> list[ManualInboundVersion]:
    return list(
        db.scalars(
            select(ManualInboundVersion)
            .where(
                ManualInboundVersion.valid_to.is_(None),
                ManualInboundVersion.product_id == product_id,
                ManualInboundVersion.warehouse_id == warehouse_id,
            )
            .order_by(ManualInboundVersion.day, ManualInboundVersion.manual_inbound_id)
        ).all()
    )


def save_inbound(
    db: Session,
    actor: Actor,
    inbound_id: int | None,
    product_id: int,
    warehouse_id: int,
    day: date,
    quantity: Decimal,
    active: bool,
    origin: Origin,
    reason: str,
) -> Outcome:
    if not quantity.is_finite() or not Decimal(0) < quantity <= MAX_QUANTITY:
        raise InvalidValue("quantity")
    if not plan.known_pair(db, product_id, warehouse_id):
        return "missing"
    warehouse = next(w for w in catalog_read.warehouses(db) if w.id == warehouse_id)
    if warehouse.source_system == "erply":
        # Erply warehouses get their incoming goods from Erply's purchase orders (SUP-09).
        raise InvalidValue("erply_warehouse")
    if inbound_id is not None:
        before = current_version(db, ManualInboundVersion, "manual_inbound_id", inbound_id)
        if before is None or (before.product_id, before.warehouse_id) != (product_id, warehouse_id):
            return "missing"
    outcome, _saved, _previous = save_version(
        db,
        actor,
        entity_model=ManualInbound,
        version_model=ManualInboundVersion,
        link="manual_inbound_id",
        entity_id=inbound_id,
        values={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "day": day,
            "quantity": quantity,
            "active": active,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.inbound_saved",
        object_type="manual_inbound",
        details={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "day": day.isoformat(),
            "quantity": format(quantity.normalize(), "f"),
            "active": active,
        },
    )
    if outcome == "saved":
        row = sku.current(db, product_id)
        scope = (
            recalc.Scope.of_pairs([(row.factory_id, warehouse_id)])
            if row is not None and row.factory_id is not None
            else recalc.Scope.all()
        )
        recalc.request(db, actor, scope, "inbound")
    return outcome


def incoming(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    first_week: date,
    horizon: int,
    as_of: date | None = None,
) -> list[domain.Incoming]:
    """Open order lines and manual inbounds of the pair in the weeks of the horizon, and the
    lines of its approved orders not yet linked to a PO (D-17).

    A receipt may be based on orders of several warehouses: what it brought is spread among ALL
    its open order lines of the product first, and only then the pair's lines are kept, so one
    receipt is never taken off the orders of two warehouses (review WP6)."""
    if warehouse.source_system != "erply":
        manual = [
            (m.day, m.quantity) for m in current_inbounds(db, product.id, warehouse.id) if m.active
        ]
        return domain.place(
            [],
            [],
            manual,
            first_week,
            horizon,
            as_of,
            orders.incoming(db, product.id, warehouse.id),
        )
    rows = erply_read.open_order_rows(db, product.external_id)
    own = {
        (r.document_id, r.stable_row_id)
        for r in rows
        if r.warehouse_external_id == warehouse.external_id
    }
    order_lines = [
        domain.OrderLine((r.document_id, r.stable_row_id), product.id, r.amount, r.delivery_date)
        for r in rows
    ]
    receipts = [
        domain.ReceivingLine(
            (r.document_id, r.stable_row_id), product.id, r.amount, r.base_documents
        )
        for r in erply_read.receiving_rows(db, product.external_id, {r.document_id for r in rows})
    ]
    placed = domain.place(order_lines, receipts, [], first_week, horizon, as_of)
    planned = domain.place(
        [], [], [], first_week, horizon, as_of, orders.incoming(db, product.id, warehouse.id)
    )
    return [i for i in placed if i.ref in own] + planned


# --- stock of a warehouse without Erply (D-69) -------------------------------------------------


def current_stock(db: Session, product_id: int, warehouse_id: int) -> ManualStockVersion | None:
    entity = db.scalars(
        select(ManualStock.id).where(
            ManualStock.product_id == product_id, ManualStock.warehouse_id == warehouse_id
        )
    ).first()
    if entity is None:
        return None
    found: ManualStockVersion | None = current_version(
        db, ManualStockVersion, "manual_stock_id", entity
    )
    return found


def save_stock(
    db: Session,
    actor: Actor,
    product_id: int,
    warehouse_id: int,
    counted_on: date,
    physical: Decimal,
    reserved: Decimal,
    origin: Origin,
    reason: str,
) -> Outcome:
    """The stock of a product in a warehouse without Erply, as counted (D-69): versions with the
    author, reason and origin class; never for a warehouse of Erply, whose stock Erply gives."""
    for value in (physical, reserved):
        if not value.is_finite() or not Decimal(0) <= value <= MAX_QUANTITY:
            raise InvalidValue("quantity")
    if not plan.known_pair(db, product_id, warehouse_id):
        return "missing"
    warehouse = next(w for w in catalog_read.warehouses(db) if w.id == warehouse_id)
    if warehouse.source_system == "erply":
        raise InvalidValue("erply_warehouse")
    # One entity per pair even for two first counts at once.
    db.execute(
        insert(ManualStock)
        .values(product_id=product_id, warehouse_id=warehouse_id, created_at=utc_now())
        .on_conflict_do_nothing(index_elements=["product_id", "warehouse_id"])
    )
    entity_id = db.scalars(
        select(ManualStock.id).where(
            ManualStock.product_id == product_id, ManualStock.warehouse_id == warehouse_id
        )
    ).one()
    outcome, _saved, _previous = save_version(
        db,
        actor,
        entity_model=ManualStock,
        version_model=ManualStockVersion,
        link="manual_stock_id",
        entity_id=entity_id,
        values={"counted_on": counted_on, "physical": physical, "reserved": reserved},
        origin=origin,
        reason=reason,
        action="supply_planner.stock_counted",
        object_type="manual_stock",
        details={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "counted_on": counted_on.isoformat(),
            "physical": format(physical.normalize(), "f"),
            "reserved": format(reserved.normalize(), "f"),
        },
    )
    if outcome == "saved":
        row = sku.current(db, product_id)
        scope = (
            recalc.Scope.of_pairs([(row.factory_id, warehouse_id)])
            if row is not None and row.factory_id is not None
            else recalc.Scope.all()
        )
        recalc.request(db, actor, scope, "manual_stock")
    return outcome


_LOOKUP: Final = object()


@dataclass(frozen=True)
class Arrival:
    day: date | None
    route_id: int | None
    missing: tuple[str, ...]  # what keeps a_min from being known


def route_inputs(
    db: Session, product_id: int, warehouse_id: int, factory_id: int | object | None = _LOOKUP
) -> "RouteInputs":
    """The default route of the product's factory to the warehouse, its stages and the factory's
    calendar; what is missing is named (D-52, D-68). ``factory_id`` — the product's effective
    factory if the caller has it (a run reads the defaults once); otherwise looked up."""
    factory = (
        sku.effective_of(db, product_id).factory_id
        if factory_id is _LOOKUP
        else cast("int | None", factory_id)
    )
    if factory is None:
        return RouteInputs(None, None, None, ("no_factory",))
    route = next(
        (
            r
            for r in logistics.current_routes(db)
            if r.factory_id == factory
            and r.warehouse_id == warehouse_id
            and r.is_default
            and r.active
        ),
        None,
    )
    if route is None:
        return RouteInputs(None, None, None, ("no_route",))
    lead = logistics.lead_time_of(route)
    missing = tuple(f"no_days:{stage}" for stage in lead.missing())
    stored = logistics.current_calendars(db).get(factory)
    calendar = logistics.calendar_of(stored)
    if calendar is None:
        missing += ("no_calendar",)
    return RouteInputs(
        route.route_id,
        lead,
        calendar,
        missing,
        {
            "route": {"version": route.id, "origin": route.origin},
            "calendar": {"version": stored.id, "origin": stored.origin} if stored else None,
        },
    )


@dataclass(frozen=True)
class RouteInputs:
    route_id: int | None
    lead: calendar_domain.LeadTime | None
    calendar: calendar_domain.FactoryCalendar | None
    missing: tuple[str, ...]
    # The versions and origin classes used (D-61): kept in the run's snapshot.
    sources: dict[str, Any] = field(default_factory=dict)


def earliest_arrival(db: Session, product_id: int, warehouse_id: int, today: date) -> Arrival:
    """``a_min`` as a day: ordering today on the pair's default route (D-52, D-68)."""
    found = route_inputs(db, product_id, warehouse_id)
    if found.missing:
        return Arrival(None, found.route_id, found.missing)
    assert found.lead is not None and found.calendar is not None
    try:
        return Arrival(
            calendar_domain.arrival(today, found.lead, found.calendar), found.route_id, ()
        )
    except calendar_domain.CalendarError:
        return Arrival(None, found.route_id, ("no_working_day",))
