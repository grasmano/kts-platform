"""Comparison of the variants of a draft (WP7 slice 8; ORD-09, SUP-18, D-68, O12, T23, T24).

For a draft, side by side, with no single score and no automatic choice:

- ``recommended`` — the lines at the recommended quantities, in as many containers as they need;
- ``top_up`` — the free room of its containers filled with the lines of the next draft of the
  same factory and warehouse, by urgency (none — not available);
- ``postpone`` — the same lines one week later (ETA + 7 days);
- ``container`` — another active container type, as many containers as the lines need;
- ``route`` — another active route of the factory to the warehouse: the order placed on the
  same day arrives when that route brings it.

Each goes through the composition (``domain.composition``) and the variant metrics (SP15:
``domain.variant``) of every line on the snapshot of its pair's current result — the draft is not
a receipt there, the variant's quantity arrives in the week of its ETA — and the freight of the
order (``order_cost``): total, per unit, the fill of each container. Applying one rebuilds it on
the server and stores it as a new version of the draft, journalled; for ``top_up`` the next draft
gives up what was taken. Approval blocks (O10) are unchanged.
"""

from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit.journal import Actor
from app.modules.supply_planner.domain import calendar as cal
from app.modules.supply_planner.domain import composition as composition_domain
from app.modules.supply_planner.domain import cost as cost_domain
from app.modules.supply_planner.domain import orders as order_domain
from app.modules.supply_planner.domain import variant as variant_domain
from app.modules.supply_planner.domain.projection import Shortfall, Week
from app.modules.supply_planner.domain.receipts import week_index
from app.modules.supply_planner.models import RouteVersion
from app.modules.supply_planner.services import (
    composition,
    logistics,
    order_cost,
    orders,
    rates,
    reference,
    rules,
    sku,
)
from app.modules.supply_planner.services import run as planning_run
from app.modules.supply_planner.services.versioning import Outcome, current_version

ZERO: Final = Decimal(0)
KINDS: Final = ("recommended", "top_up", "postpone", "container", "route")


@dataclass(frozen=True)
class LineMetrics:
    product: int
    quantity: Decimal
    metrics: variant_domain.Metrics | None
    missing: str | None  # "no_result", "no_stock", "no_eta"


@dataclass(frozen=True)
class Variant:
    kind: str
    param: int | None  # the container type or route of the variant
    state: order_domain.State
    taken: dict[int, Decimal]  # from the next draft (top_up)
    next_order: int | None
    layout: composition_domain.Layout | None
    cost: order_cost.OrderCost
    per_unit: Decimal | None  # freight per unit, in the freight currency
    lines: tuple[LineMetrics, ...]
    totals: variant_domain.Totals
    missing: tuple[str, ...]
    holding_status: str | None = None  # the holding rate: "assumption", "manual", "confirmed"
    next_version: int | None = None  # the version of the next draft it was built on


def _as(order: orders.Order, state: order_domain.State) -> orders.Order:
    return orders.Order(
        order.id,
        order.number,
        order.factory_id,
        order.warehouse_id,
        order.order_week,
        order.version,
        state,
    )


def _unit_price_eur(db: Session, product: int) -> Decimal | None:
    row = sku.current(db, product)
    own = (
        (row.purchase_price, row.currency)
        if row is not None and row.purchase_price is not None and row.currency
        else None
    )
    erply = catalog_read.purchase_price(db, product)
    currency = rules.current(db)["erply_price_currency"].value
    eur_rates = {c: v.eur_per_unit for c, v in rates.exchange_rates(db).items()}
    found = cost_domain.estimate(
        Decimal(1),
        own,
        (erply, currency) if erply is not None and own is None else None,
        eur_rates,
        None,
    )
    return found.eur


def _line_metrics(
    db: Session, order: orders.Order, state: order_domain.State, holding: Decimal | None
) -> tuple[LineMetrics, ...]:
    found: list[LineMetrics] = []
    for line in state.lines:
        result = planning_run.current_result(db, line.product, order.warehouse_id)
        if result is None or "calc_error" in result.flags or not result.inputs:
            found.append(LineMetrics(line.product, line.quantity, None, "no_result"))
            continue
        if result.result.get("opening") is None:
            found.append(LineMetrics(line.product, line.quantity, None, "no_stock"))
            continue
        if state.eta is None:
            found.append(LineMetrics(line.product, line.quantity, None, "no_eta"))
            continue
        first = date.fromisoformat(str(result.inputs["first_week"]))
        weeks = [
            Week(
                Decimal(str(w["receipt"])),
                Decimal(str(w["need"])),
                Decimal(str(w["forecast"])),
                Decimal(str(w["reserve"])),
            )
            for w in result.result["weeks"]
        ]
        metrics = variant_domain.metrics(
            Decimal(str(result.result["opening"])),
            weeks,
            [variant_domain.Delivery(max(0, week_index(state.eta, first)), line.quantity)],
            [w.reserve for w in weeks],
            (
                Shortfall(str(result.inputs["rule_need"])),
                Shortfall(str(result.inputs["rule_forecast"])),
            ),
            _unit_price_eur(db, line.product),
            holding,
        )
        found.append(LineMetrics(line.product, line.quantity, metrics, None))
    return tuple(found)


def _route_eta(db: Session, order: orders.Order, route_id: int) -> date | None:
    """The ETA through another route of an order placed on the day the current route needs."""
    if order.state.eta is None or order.state.route is None:
        return None
    calendar = logistics.calendar_of(logistics.current_calendars(db).get(order.factory_id))
    current = current_version(db, RouteVersion, "route_id", order.state.route)
    other = current_version(db, RouteVersion, "route_id", route_id)
    if calendar is None or current is None or other is None:
        return None
    lead_now, lead_other = logistics.lead_time_of(current), logistics.lead_time_of(other)
    if lead_now.missing() or lead_other.missing():
        return None
    try:
        day = cal.latest_order_date(order.state.eta, lead_now, calendar)
        return cal.arrival(day, lead_other, calendar)
    except (cal.CalendarError, ValueError):
        return None


def _is_next(order: orders.Order, other: orders.Order) -> bool:
    return other.state.status == order_domain.DRAFT and (
        other.factory_id,
        other.warehouse_id,
        other.order_week,
    ) == (order.factory_id, order.warehouse_id, order.order_week + timedelta(weeks=1))


def _next_draft(db: Session, order: orders.Order) -> orders.Order | None:
    week = order.order_week + timedelta(weeks=1)
    for found, _version in orders.orders_of(db, [order_domain.DRAFT]):
        if (found.factory_id, found.warehouse_id, found.order_week) == (
            order.factory_id,
            order.warehouse_id,
            week,
        ):
            return orders.get(db, found.id)
    return None


def _candidates(db: Session, order: orders.Order) -> list[tuple[str, int | None]]:
    found: list[tuple[str, int | None]] = [
        ("recommended", None),
        ("top_up", None),
        ("postpone", None),
    ]
    for container in reference.current_container_types(db):
        if container.active and container.container_type_id != order.state.container_type:
            found.append(("container", container.container_type_id))
    for route in logistics.current_routes(db):
        if (
            route.active
            and (route.factory_id, route.warehouse_id) == (order.factory_id, order.warehouse_id)
            and route.route_id != order.state.route
        ):
            found.append(("route", route.route_id))
    return found


def _with_count(db: Session, order: orders.Order, state: order_domain.State) -> order_domain.State:
    return replace(state, containers=composition.needed(db, order.factory_id, state))


def _top_up(
    db: Session, order: orders.Order, state: order_domain.State, following: orders.Order
) -> tuple[order_domain.State, dict[int, Decimal]]:
    """The draft with what it takes from the next one (``domain.composition.top_up``)."""
    spec = composition.spec_of(db, state.container_type)
    assert spec is not None
    taken = composition_domain.top_up(
        composition.items_of(db, order.factory_id, state.lines),
        composition.items_of(db, following.factory_id, following.state.lines),
        spec,
        state.containers,
    )
    lines = {line.product: line for line in state.lines}
    for product, quantity in taken.items():
        if product in lines:
            lines[product] = replace(lines[product], quantity=lines[product].quantity + quantity)
        else:
            source = next(x for x in following.state.lines if x.product == product)
            lines[product] = order_domain.Line(product, quantity, result_id=source.result_id)
    own = [line.product for line in state.lines]
    merged = replace(
        state, lines=tuple(lines[p] for p in own + sorted(p for p in lines if p not in own))
    )
    return merged, taken


def build(
    db: Session,
    order: orders.Order,
    kind: str,
    param: int | None,
    following: orders.Order | None = None,
    search_next: bool = True,
) -> Variant:
    """One variant of the draft, rebuilt from the current data. Every variant but "as
    recommended" keeps the draft's own quantities (review WP7)."""
    if order.state.status != order_domain.DRAFT:
        raise orders.InvalidValue("not_editable")
    current = replace(order.state, boxes=())
    taken: dict[int, Decimal] = {}
    next_order: int | None = None
    next_version: int | None = None
    missing: list[str] = []
    if kind == "recommended":
        state = _with_count(
            db,
            order,
            replace(
                current,
                lines=tuple(
                    replace(line, quantity=line.recommended) if line.recommended else line
                    for line in current.lines
                ),
            ),
        )
    elif kind == "top_up":
        state = _with_count(db, order, current)
        # Applying passes the next draft read under the lock — or none, and then none is taken:
        # a draft that appears meanwhile is never used unlocked (review WP7 verify 2).
        if following is None and search_next:
            following = _next_draft(db, order)
        if following is None:
            missing.append("no_next_draft")
        elif composition.spec_of(db, state.container_type) is None:
            missing.append("no_container")
        else:
            next_order, next_version = following.id, following.version.id
            state, taken = _top_up(db, order, state, following)
    elif kind == "postpone":
        state = replace(current, eta=current.eta + timedelta(weeks=1) if current.eta else None)
    elif kind == "container":
        state = _with_count(db, order, replace(current, container_type=param))
    elif kind == "route":
        if param is None:
            raise orders.InvalidValue("route")
        eta = _route_eta(db, order, param)
        if eta is None:
            missing.append("no_route_days")
        state = replace(current, route=param, eta=eta)
    else:
        raise orders.InvalidValue("variant")
    shown = _as(order, state)
    layout = composition.layout(db, shown)
    cost = order_cost.cost(db, shown, layout)
    # Per unit of what the containers carry: what overflows pays no freight (review WP7 verify).
    units = (
        sum((part.quantity for c in layout.containers for part in c.parts), ZERO)
        if layout is not None
        else ZERO
    )
    per_unit = cost.freight.total / units if cost.freight.total is not None and units > 0 else None
    holding_row = rates.holding_rate(db)
    holding = holding_row.percent_a_year if holding_row is not None else None
    lines = _line_metrics(db, order, state, holding)
    return Variant(
        kind,
        param,
        state,
        taken,
        next_order,
        layout,
        cost,
        per_unit,
        lines,
        variant_domain.totals([x.metrics for x in lines]),
        tuple(missing),
        # The class of the rate the sum is made of (review WP7 verify): its version's origin.
        holding_row.origin if holding_row is not None else None,
        next_version,
    )


def variants(db: Session, order: orders.Order) -> list[Variant]:
    return [build(db, order, kind, param) for kind, param in _candidates(db, order)]


def apply(
    db: Session,
    actor: Actor,
    order_id: int,
    kind: str,
    param: int | None,
    reason: str,
    expected_version: int | None = None,
) -> Outcome:
    """The chosen variant as a new version of the draft (and of the next draft it took from).
    Both drafts are locked before the variant is rebuilt, and both are saved against the versions
    it was built on: an edit made meanwhile refuses the variant (review WP7)."""
    order = orders.get(db, order_id)
    if order is None:
        return "missing"
    following = _next_draft(db, order) if kind == "top_up" else None
    orders.lock(db, [order_id] + ([following.id] if following is not None else []))
    order = orders.get(db, order_id)
    if order is None:
        return "missing"
    if expected_version is not None and order.version.id != expected_version:
        raise orders.InvalidValue("stale")
    if kind == "top_up":
        # The next draft is the one locked, read again by its id: if it is no longer that
        # week's draft — or one appeared while none was locked — the variant is stale; another
        # draft is never locked out of the order of ids (review WP7 verify).
        again = orders.get(db, following.id) if following is not None else None
        if (following is None and _next_draft(db, order) is not None) or (
            following is not None and (again is None or not _is_next(order, again))
        ):
            raise orders.InvalidValue("stale")
        following = again
    if (kind, param) not in _candidates(db, order):
        raise orders.InvalidValue("variant")
    chosen = build(db, order, kind, param, following, search_next=False)
    if chosen.missing:
        raise orders.InvalidValue(chosen.missing[0])
    outcome = orders.save(
        db, actor, order_id, chosen.state, "variant", reason, order.version.id, variant=kind
    )
    if chosen.taken and chosen.next_order is not None:
        donor = orders.get(db, chosen.next_order)
        assert donor is not None
        left = tuple(
            replace(line, quantity=line.quantity - chosen.taken.get(line.product, ZERO))
            for line in donor.state.lines
            if line.quantity - chosen.taken.get(line.product, ZERO) > 0
        )
        if left:
            orders.save(
                db,
                actor,
                donor.id,
                _with_count(db, donor, replace(donor.state, lines=left)),
                "variant",
                reason,
                chosen.next_version,
                variant=kind,
            )
        else:
            orders.save(
                db,
                actor,
                donor.id,
                replace(donor.state, status=order_domain.CANCELLED),
                "cancel",
                reason,
                chosen.next_version,
            )
    return outcome
