"""Approval of an order, checked on the server line by line (WP7 slice 5; ORD-04, D-49, D-61,
O09, O10). The rules are those of ``domain.approval``; this service gathers the facts as they are
now — the pair's current result, the rules' current status, the parameters, the route, the
freshness of the warehouse's data, the layout — so a rule confirmed or a parameter set since the
last run unblocks at once, and a mark that appeared blocks at once.

The right to approve (``supply_planner.approve``) is checked by the screen before calling here;
without it the screen answers 403 and journals the refusal (O09).
"""

from dataclasses import replace
from datetime import date

from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit.journal import Actor
from app.modules.supply_planner.domain import approval as domain
from app.modules.supply_planner.domain import orders as order_domain
from app.modules.supply_planner.models import FactoryVersion, RouteVersion
from app.modules.supply_planner.services import composition, logistics, orders, rules, sku
from app.modules.supply_planner.services import run as planning_run
from app.modules.supply_planner.services.versioning import Outcome, current_version


class Blocked(ValueError):
    """Approval refused: the order or some of its lines are not ready; ``readiness`` says why."""

    def __init__(self, readiness: domain.Readiness) -> None:
        super().__init__("blocked")
        self.readiness = readiness


def readiness(db: Session, order: orders.Order, today: date) -> domain.Readiness:
    warehouse = next((w for w in catalog_read.warehouses(db) if w.id == order.warehouse_id), None)
    stale = planning_run.context(db, today).stale_for(warehouse) if warehouse is not None else True
    states = rules.current(db)
    factory = current_version(db, FactoryVersion, "factory_id", order.factory_id)
    route = (
        current_version(db, RouteVersion, "route_id", order.state.route)
        if order.state.route is not None
        else None
    )
    has_lead = route is not None and not logistics.lead_time_of(route).missing()
    has_calendar = (
        logistics.calendar_of(logistics.current_calendars(db).get(order.factory_id)) is not None
    )
    found = composition.layout(db, order)
    too_big = set(found.too_big) if found is not None else set()
    facts: list[domain.LineFacts] = []
    for line in order.state.lines:
        result = planning_run.current_result(db, line.product, order.warehouse_id)
        row = sku.current(db, line.product)
        rule = sku.order_rule(row, factory)
        used = list((result.result or {}).get("rules_used", [])) if result is not None else []
        facts.append(
            domain.LineFacts(
                product=line.product,
                has_result=result is not None,
                flags=frozenset(result.flags) if result is not None else frozenset(),
                assumptions=tuple(rules.assumptions(states, used)),
                has_lead_time=has_lead,
                has_calendar=has_calendar,
                has_moq=rule.moq is not None,
                has_multiple=rule.multiple is not None,
                has_package=row is not None
                and row.pack_volume_m3 is not None
                and row.pack_volume_m3 > 0
                and row.pack_weight_kg is not None
                and row.pack_weight_kg > 0,
                stale=stale,
                fits=line.product not in too_big,
            )
        )
    return domain.readiness(facts, found is not None, found is not None and bool(found.overflow))


def approve(
    db: Session,
    actor: Actor,
    order_id: int,
    reason: str,
    today: date,
    expected_version: int | None = None,
) -> Outcome:
    """Approve the whole draft; refused with every reason while anything blocks (O10)."""
    order = orders.get(db, order_id)
    if order is None:
        return "missing"
    if order.state.status != order_domain.DRAFT:
        raise orders.InvalidValue("status")
    found = readiness(db, order, today)
    if not found.ready:
        raise Blocked(found)
    return orders.save(
        db,
        actor,
        order_id,
        replace(order.state, status=order_domain.APPROVED),
        "approve",
        reason,
        expected_version,
    )


def approve_ready(
    db: Session,
    actor: Actor,
    order_id: int,
    reason: str,
    today: date,
    expected_version: int | None = None,
) -> tuple[Outcome, int | None]:
    """One action (D-61): the blocked lines go to a new draft of the same group, the rest is
    approved. Refused when the order itself is blocked or no line is ready. (outcome, the new
    draft holding the blocked lines — None when nothing was blocked)."""
    order = orders.get(db, order_id)
    if order is None:
        return "missing", None
    if order.state.status != order_domain.DRAFT:
        raise orders.InvalidValue("status")
    found = readiness(db, order, today)
    blocked = set(found.blocked)
    ready = tuple(line for line in order.state.lines if line.product not in blocked)
    if found.order or not ready:
        raise Blocked(found)
    if not blocked:
        return approve(db, actor, order_id, reason, today, expected_version), None
    kept = replace(order.state, lines=ready)
    # The draft keeps only what is ready, then it is approved: two versions, both journalled.
    orders.save(db, actor, order_id, kept, "edit", reason, expected_version)
    moved = order_domain.State(
        order_domain.DRAFT,
        order.state.container_type,
        order.state.route,
        order.state.eta,
        tuple(line for line in order.state.lines if line.product in blocked),
    )
    moved = replace(moved, containers=composition.needed(db, order.factory_id, moved))
    new_id = orders.create(
        db, actor, order.factory_id, order.warehouse_id, order.order_week, moved, reason
    )
    after = orders.get(db, order_id)
    assert after is not None
    if not readiness(db, after, today).ready:
        raise Blocked(readiness(db, after, today))
    outcome = orders.save(
        db, actor, order_id, replace(after.state, status=order_domain.APPROVED), "approve", reason
    )
    return outcome, new_id
