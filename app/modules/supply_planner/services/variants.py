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
            [variant_domain.Delivery(cost_domain.arrival_week(state.eta, first), line.quantity)],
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


def build(db: Session, order: orders.Order, kind: str, param: int | None) -> Variant:
    """One variant of the draft, rebuilt from the current data."""
    if order.state.status != order_domain.DRAFT:
        raise orders.InvalidValue("not_editable")
    base = replace(
        order.state,
        lines=tuple(
            replace(line, quantity=line.recommended) if line.recommended else line
            for line in order.state.lines
        ),
    )
    taken: dict[int, Decimal] = {}
    next_order: int | None = None
    missing: list[str] = []
    if kind == "recommended":
        state = _with_count(db, order, base)
    elif kind == "top_up":
        state = _with_count(db, order, base)
        following = _next_draft(db, order)
        spec = composition.spec_of(db, state.container_type)
        if following is None:
            missing.append("no_next_draft")
        elif spec is None:
            missing.append("no_container")
        else:
            next_order = following.id
            items = composition.items_of(db, order.factory_id, state.lines)
            extras = composition.items_of(db, following.factory_id, following.state.lines)
            laid = composition_domain.compose(items, spec, state.containers)
            taken = composition_domain.fill_free(laid, items, extras, spec)
            merged = {line.product: line for line in state.lines}
            for product, quantity in taken.items():
                if product in merged:
                    merged[product] = replace(
                        merged[product], quantity=merged[product].quantity + quantity
                    )
                else:
                    source = next(x for x in following.state.lines if x.product == product)
                    merged[product] = order_domain.Line(
                        product, quantity, result_id=source.result_id
                    )
            order_of = [line.product for line in state.lines]
            state = replace(
                state,
                lines=tuple(
                    merged[p] for p in order_of + sorted(p for p in merged if p not in order_of)
                ),
            )
    elif kind == "postpone":
        state = _with_count(
            db, order, replace(base, eta=base.eta + timedelta(weeks=1) if base.eta else None)
        )
    elif kind == "container":
        state = _with_count(db, order, replace(base, container_type=param))
    elif kind == "route":
        if param is None:
            raise orders.InvalidValue("route")
        eta = _route_eta(db, order, param)
        if eta is None:
            missing.append("no_route_days")
        state = _with_count(db, order, replace(base, route=param, eta=eta))
    else:
        raise orders.InvalidValue("variant")
    shown = _as(order, state)
    layout = composition.layout(db, shown)
    cost = order_cost.cost(db, shown)
    units = sum((line.quantity for line in state.lines), ZERO)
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
        variant_domain.totals([x.metrics for x in lines if x.metrics is not None]),
        tuple(missing),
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
    """The chosen variant as a new version of the draft (and of the next draft it took from)."""
    order = orders.get(db, order_id)
    if order is None:
        return "missing"
    if (kind, param) not in _candidates(db, order):
        raise orders.InvalidValue("variant")
    chosen = build(db, order, kind, param)
    if chosen.missing:
        raise orders.InvalidValue(chosen.missing[0])
    outcome = orders.save(
        db, actor, order_id, chosen.state, "variant", reason, expected_version, variant=kind
    )
    if chosen.taken and chosen.next_order is not None:
        following = orders.get(db, chosen.next_order)
        assert following is not None
        left = tuple(
            replace(line, quantity=line.quantity - chosen.taken.get(line.product, ZERO))
            for line in following.state.lines
            if line.quantity - chosen.taken.get(line.product, ZERO) > 0
        )
        if left:
            orders.save(
                db,
                actor,
                following.id,
                _with_count(db, following, replace(following.state, lines=left)),
                "variant",
                reason,
                variant=kind,
            )
        else:
            orders.save(
                db,
                actor,
                following.id,
                replace(following.state, status=order_domain.CANCELLED),
                "cancel",
                reason,
            )
    return outcome
