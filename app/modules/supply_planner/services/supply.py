"""Incoming goods and the earliest possible arrival of a product in a warehouse (WP6 slice 8;
SUP-09, SUP-12, D-17, D-52, D-62).

- Manual inbounds of warehouses without Erply are set by planners (``supply_planner.edit``) as
  versions, journalled, queueing the recalculation of their pair.
- ``incoming`` places open purchase order lines and manual inbounds in the weeks of the horizon
  (``domain.receipts``).
- ``earliest_arrival`` — ``a_min``: ordering today, along the default route of the product's
  factory to the warehouse, by the stages' days and the factory's calendar. What is missing is
  named, never substituted: no factory, no default route, a stage without days, no calendar.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.integrations.erply import read as erply_read
from app.modules.supply_planner.domain import calendar as calendar_domain
from app.modules.supply_planner.domain import receipts as domain
from app.modules.supply_planner.models import ManualInbound, ManualInboundVersion
from app.modules.supply_planner.services import logistics, plan, recalc, sku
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
    orders: list[domain.OrderLine] = []
    receipts: list[domain.ReceivingLine] = []
    if warehouse.source_system == "erply":
        rows = erply_read.open_order_rows(db, product.external_id, warehouse.external_id)
        orders = [
            domain.OrderLine(
                (r.document_id, r.stable_row_id), product.id, r.amount, r.delivery_date
            )
            for r in rows
        ]
        receipts = [
            domain.ReceivingLine(
                (r.document_id, r.stable_row_id), product.id, r.amount, r.base_documents
            )
            for r in erply_read.receiving_rows(
                db, product.external_id, {r.document_id for r in rows}
            )
        ]
    manual = [
        (m.day, m.quantity) for m in current_inbounds(db, product.id, warehouse.id) if m.active
    ]
    return domain.place(orders, receipts, manual, first_week, horizon, as_of)


@dataclass(frozen=True)
class Arrival:
    day: date | None
    route_id: int | None
    missing: tuple[str, ...]  # what keeps a_min from being known


def route_inputs(db: Session, product_id: int, warehouse_id: int) -> "RouteInputs":
    """The default route of the product's factory to the warehouse, its stages and the factory's
    calendar; what is missing is named (D-52, D-68)."""
    row = sku.current(db, product_id)
    if row is None or row.factory_id is None:
        return RouteInputs(None, None, None, ("no_factory",))
    route = next(
        (
            r
            for r in logistics.current_routes(db)
            if r.factory_id == row.factory_id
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
    calendar = logistics.calendar_of(logistics.current_calendars(db).get(row.factory_id))
    if calendar is None:
        missing += ("no_calendar",)
    return RouteInputs(route.route_id, lead, calendar, missing)


@dataclass(frozen=True)
class RouteInputs:
    route_id: int | None
    lead: calendar_domain.LeadTime | None
    calendar: calendar_domain.FactoryCalendar | None
    missing: tuple[str, ...]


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
