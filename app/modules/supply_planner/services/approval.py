"""Approval of an order, checked on the server line by line (WP7 slice 5; ORD-04, D-49, D-61,
O09, O10). The rules are those of ``domain.approval``; this service gathers the facts as they are
now — the pair's current result, the rules' current status, the parameters, the route, the
freshness of the warehouse's data, the layout — so a rule confirmed or a parameter set since the
last run unblocks at once, and a mark that appeared blocks at once.

The right to approve (``supply_planner.approve``) is checked by the screen before calling here;
without it the screen answers 403 and journals the refusal (O09).
"""

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit.journal import Actor
from app.modules.supply_planner.domain import approval as domain
from app.modules.supply_planner.domain import composition as composition_domain
from app.modules.supply_planner.domain import orders as order_domain
from app.modules.supply_planner.models import ContainerTypeVersion, FactoryVersion, RouteVersion
from app.modules.supply_planner.services import composition, logistics, orders, rules, sku
from app.modules.supply_planner.services import run as planning_run
from app.modules.supply_planner.services.versioning import Outcome, current_version


class Blocked(ValueError):
    """Approval refused: the order or some of its lines are not ready; ``readiness`` says why."""

    def __init__(self, readiness: domain.Readiness) -> None:
        super().__init__("blocked")
        self.readiness = readiness


def constraints_of(db: Session, container_type_id: int | None) -> str | None:
    """The container type's constraints as typed (free text, Q-27); None — none set."""
    if container_type_id is None:
        return None
    found = current_version(db, ContainerTypeVersion, "container_type_id", container_type_id)
    text = (found.constraints or "").strip() if found is not None else ""
    return text or None


def _meets(quantity: Decimal, moq: Decimal | None, multiple: Decimal | None) -> tuple[bool, bool]:
    """(not below MOQ, a whole number of multiples); an unknown rule is "no MOQ" or "no
    multiple" instead (O02)."""
    meets_moq = moq is None or quantity >= moq
    meets_multiple = multiple is None or multiple <= 0 or quantity % multiple == 0
    return meets_moq, meets_multiple


@dataclass(frozen=True)
class Prepared:
    """The layout judged — and, if ready, frozen as it is (review WP7 verify: one reading of the
    references for both)."""

    spec: composition_domain.Spec | None
    items: list[composition_domain.Item]
    layout: composition_domain.Layout | None


def prepare(db: Session, order: orders.Order) -> Prepared:
    spec = composition.spec_of(db, order.state.container_type)
    items = composition.items_of(db, order.factory_id, order.state.lines)
    if order.state.boxes:
        return Prepared(spec, items, composition.frozen_layout(order.state.boxes))
    laid = (
        composition_domain.compose(items, spec, order.state.containers)
        if spec is not None
        else None
    )
    return Prepared(spec, items, laid)


def readiness(
    db: Session,
    order: orders.Order,
    today: date,
    constraints_seen: str | None = None,
    prepared: Prepared | None = None,
) -> domain.Readiness:
    """``constraints_seen`` — the constraints text the approver confirmed as checked: it counts
    only while it is the container type's text now (review WP7 verify)."""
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
    prepared = prepared or prepare(db, order)
    found = prepared.layout
    too_big = set(found.too_big) if found is not None else set()
    packaged = {
        item.product
        for item in prepared.items
        if item.unit_volume is not None
        and item.unit_volume > 0
        and item.unit_weight is not None
        and item.unit_weight > 0
    }
    facts: list[domain.LineFacts] = []
    for line in order.state.lines:
        result = planning_run.current_result(db, line.product, order.warehouse_id)
        row = sku.current(db, line.product)
        rule = sku.order_rule(row, factory)
        stored = (result.result or {}) if result is not None else {}
        used = list(stored.get("rules_used", []))
        meets_moq, meets_multiple = _meets(line.quantity, rule.moq, rule.multiple)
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
                # The package as the layout judged it — one reading for the check and the
                # freeze (review WP7 verify 2).
                has_package=line.product in packaged,
                stale=stale,
                fits=line.product not in too_big,
                incomplete=tuple(str(x) for x in stored.get("incomplete", [])),
                meets_moq=meets_moq,
                meets_multiple=meets_multiple,
            )
        )
    return domain.readiness(
        facts,
        found is not None,
        found is not None and bool(found.overflow),
        _unchecked(constraints_of(db, order.state.container_type), constraints_seen),
    )


def _unchecked(constraints: str | None, seen: str | None) -> bool:
    return constraints is not None and (seen or "").strip() != constraints


def approve(
    db: Session,
    actor: Actor,
    order_id: int,
    reason: str,
    today: date,
    expected_version: int | None = None,
    constraints_seen: str | None = None,
) -> Outcome:
    """Approve the whole draft; refused with every reason while anything blocks (O10). The
    layout frozen is the one judged ready."""
    order = orders.get(db, order_id)
    if order is None:
        return "missing"
    if order.state.status != order_domain.DRAFT:
        raise orders.InvalidValue("status")
    prepared = prepare(db, order)
    found = readiness(db, order, today, constraints_seen, prepared)
    if not found.ready:
        raise Blocked(found)
    return orders.save(
        db,
        actor,
        order_id,
        _approved(order.state, prepared),
        "approve",
        reason,
        expected_version,
    )


def _approved(state: order_domain.State, prepared: Prepared) -> order_domain.State:
    """The approved state with the layout judged ready frozen (ORD-05)."""
    assert prepared.spec is not None and prepared.layout is not None  # a ready order has both
    return replace(
        state,
        status=order_domain.APPROVED,
        boxes=composition.freeze(prepared.layout, prepared.spec, prepared.items),
    )


def approve_ready(
    db: Session,
    actor: Actor,
    order_id: int,
    reason: str,
    today: date,
    expected_version: int | None = None,
    constraints_seen: str | None = None,
) -> tuple[Outcome, int | None]:
    """One action (D-61): the blocked lines go to a new draft of the same group, the rest is
    approved. The order's own conditions — container, overflow, constraints — are judged on the
    lines that stay: lines that fit once the blocked ones are out are approved (review WP7).
    Refused when no line is ready or what stays is not ready. (outcome, the new draft holding the
    blocked lines — None when nothing was blocked)."""
    order = orders.get(db, order_id)
    if order is None:
        return "missing", None
    if order.state.status != order_domain.DRAFT:
        raise orders.InvalidValue("status")
    found = readiness(db, order, today, constraints_seen)
    blocked = set(found.blocked)
    ready = tuple(line for line in order.state.lines if line.product not in blocked)
    if not ready:
        raise Blocked(found)
    if not blocked:
        return (
            approve(db, actor, order_id, reason, today, expected_version, constraints_seen),
            None,
        )
    kept = replace(order.state, lines=ready)
    staying_order = orders.with_state(order, kept)
    prepared = prepare(db, staying_order)
    staying = readiness(db, staying_order, today, constraints_seen, prepared)
    if not staying.ready:
        raise Blocked(staying)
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
    outcome = orders.save(db, actor, order_id, _approved(kept, prepared), "approve", reason)
    return outcome, new_id
