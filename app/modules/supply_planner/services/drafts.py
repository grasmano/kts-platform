"""Drafts of orders from the recommendations (WP7 slice 2; ORD-01, ORD-02, ORD-05, O01, O02, O05).

The current results with a quantity to order are grouped by factory x destination warehouse x
order week — the Monday of the week of the order deadline (ORD-01). A group without an order gets
a new draft: one line per product with the recommended quantity, what was needed before MOQ and
the multiple (the rounding is shown, ORD-02), the unavoidable deficit for reference (D-52), the
factory's default route to the warehouse, the default container type and the ETA of an order
placed on the group's earliest deadline.

Nothing existing is overwritten (ORD-05): a group that already has an order keeps it, and a
product already in a draft for the warehouse is not drafted again in another week (its deadline
moved). What the calculation recommends now against an order is shown as a deviation — a
suggestion the planner applies by an explicit action.
"""

import hashlib
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core import settings_store
from app.core.audit.journal import Actor
from app.modules.supply_planner.domain import calendar as cal
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.domain.demand import week_of
from app.modules.supply_planner.models import PlanningResult, RouteVersion
from app.modules.supply_planner.services import composition, logistics, orders, reference, sku
from app.modules.supply_planner.services import run as planning_run

ZERO: Final = Decimal(0)
# The places of an order line's numbers (SupplyOrderLine: StrictNumeric(18, 6)).
LINE_PLACES: Final = Decimal("0.000001")
LOCK_KEY: Final = int.from_bytes(
    hashlib.sha256(b"sp.orders.build").digest()[:8], "big", signed=True
)

Group = tuple[int, int, date]  # factory, warehouse, order week


@dataclass(frozen=True)
class Skipped:
    """A recommendation no draft could take, and why: no factory bound to the product, no
    deadline (no lead time or calendar), or the product already in a draft for the warehouse."""

    product_id: int
    warehouse_id: int
    reason: str
    order_id: int | None = None


@dataclass(frozen=True)
class Built:
    created: tuple[int, ...]
    kept: tuple[int, ...]  # orders of groups that already had one: not touched
    skipped: tuple[Skipped, ...]
    # Why nothing may have been built (owner, UAT of Gate 5: "0 drafts" said nothing more):
    # results of the current calculation with a quantity to order, and those it could not
    # calculate fully for missing data.
    recommended: int = 0
    incomplete: int = 0


@dataclass(frozen=True)
class Deviation:
    """What the calculation recommends now against a line of an order (ORD-05)."""

    product_id: int
    ordered: Decimal  # 0 — the product is not in the order
    recommended_now: Decimal
    difference: Decimal  # for a draft: now - ordered; for an incoming order: what is still needed


def recommendations(db: Session) -> list[PlanningResult]:
    """The current results with a quantity to order; a failed calculation recommends nothing."""
    return _to_order(planning_run.current_results(db))


def _to_order(results: Iterable[PlanningResult]) -> list[PlanningResult]:
    return [r for r in results if r.quantity > 0 and "calc_error" not in r.flags]


def _decimal(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _stored(value: Decimal | None) -> Decimal | None:
    """A number of the calculation to the six places an order line stores, half up (owner, UAT
    of Gate 5: needed 24.111… could not be stored and the draft failed). Only the line's
    reference values pass here — needed and the unavoidable deficit; the full value stays in the
    result the line names (result_id), and the order quantity is stored as calculated."""
    return None if value is None else value.quantize(LINE_PLACES, rounding=ROUND_HALF_UP)


def _line(result: PlanningResult) -> domain.Line:
    found = result.result or {}
    return domain.Line(
        product=result.product_id,
        quantity=result.quantity,
        needed=_stored(_decimal(found.get("needed"))),
        recommended=result.quantity,
        unavoidable=_stored(_decimal(found.get("unavoidable"))) or ZERO,
        result_id=result.id,
    )


def _open_orders(db: Session) -> list[orders.Order]:
    alive = [s for s in domain.STATUSES if s not in (domain.RECEIVED, domain.CANCELLED)]
    found = []
    for order, _version in orders.orders_of(db, alive):
        current = orders.get(db, order.id)
        if current is not None:
            found.append(current)
    return found


def _eta(db: Session, factory_id: int, warehouse_id: int, deadline: date) -> date | None:
    route = _default_route(db, factory_id, warehouse_id)
    calendar = logistics.calendar_of(logistics.current_calendars(db).get(factory_id))
    if route is None or calendar is None:
        return None
    lead = logistics.lead_time_of(route)
    if lead.missing():
        return None
    try:
        return cal.arrival(deadline, lead, calendar)
    except (cal.CalendarError, ValueError):
        return None


def _default_route(db: Session, factory_id: int, warehouse_id: int) -> RouteVersion | None:
    return next(
        (
            r
            for r in logistics.current_routes(db)
            if (r.factory_id, r.warehouse_id) == (factory_id, warehouse_id)
            and r.is_default
            and r.active
        ),
        None,
    )


def _container_type(db: Session) -> int | None:
    chosen = int(settings_store.current(db, "supply_planner.default_container_type")) or None
    if chosen is None:
        return None
    active = {c.container_type_id for c in reference.current_container_types(db) if c.active}
    return chosen if chosen in active else None


def build(db: Session, actor: Actor, reason: str) -> Built:
    """Drafts for the groups of the current recommendations that have no order yet. Two builds at
    once go one after the other: never two drafts of one group."""
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK_KEY})
    factories = {p: found.factory_id for p, found in sku.effective_all(db).items()}
    existing = _open_orders(db)
    by_group: dict[Group, int] = {}
    in_draft: dict[tuple[int, int], int] = {}
    for order in existing:
        by_group.setdefault((order.factory_id, order.warehouse_id, order.order_week), order.id)
        if order.state.status == domain.DRAFT:
            for line in order.state.lines:
                in_draft.setdefault((line.product, order.warehouse_id), order.id)
    groups: dict[Group, list[PlanningResult]] = defaultdict(list)
    skipped: list[Skipped] = []
    kept: set[int] = set()
    current = planning_run.current_results(db)
    to_order = _to_order(current)
    incomplete = sum(1 for r in current if "incomplete" in r.flags)
    for result in to_order:
        pair = (result.product_id, result.warehouse_id)
        factory = factories.get(result.product_id)
        if factory is None:
            skipped.append(Skipped(*pair, "no_factory"))
            continue
        if result.deadline is None:
            skipped.append(Skipped(*pair, "no_deadline"))
            continue
        if pair in in_draft:
            skipped.append(Skipped(*pair, "in_draft", in_draft[pair]))
            continue
        group = (factory, result.warehouse_id, week_of(result.deadline))
        if group in by_group:
            kept.add(by_group[group])
            continue
        groups[group].append(result)
    created: list[int] = []
    container = _container_type(db)
    for (factory, warehouse, week), results in sorted(groups.items()):
        results.sort(key=lambda r: r.product_id)
        route = _default_route(db, factory, warehouse)
        first_deadline = min(r.deadline for r in results if r.deadline is not None)
        state = domain.State(
            domain.DRAFT,
            container,
            route.route_id if route is not None else None,
            _eta(db, factory, warehouse, first_deadline),
            tuple(_line(r) for r in results),
        )
        # As many containers as the lines need: an overflow later is answered explicitly.
        state = replace(state, containers=composition.needed(db, factory, state))
        created.append(orders.create(db, actor, factory, warehouse, week, state, reason))
    return Built(tuple(created), tuple(sorted(kept)), tuple(skipped), len(to_order), incomplete)


def deviations(db: Session, order: orders.Order) -> list[Deviation]:
    """What the calculation recommends now against the order (ORD-05), product by product.

    A draft is not a receipt yet: its line is compared with the recommendation of the product in
    the warehouse whatever its week (a draft holds the product). An approved, ordered or shipped
    order is a receipt of the calculation (D-17): whatever is recommended now in its group is
    needed on top of it. A received or cancelled order has none."""
    if order.state.status in (domain.RECEIVED, domain.CANCELLED):
        return []
    factories = {p: found.factory_id for p, found in sku.effective_all(db).items()}
    now: dict[int, Decimal] = {}
    for result in recommendations(db):
        if result.warehouse_id != order.warehouse_id:
            continue
        if factories.get(result.product_id) != order.factory_id:
            continue
        if order.state.status != domain.DRAFT and (
            result.deadline is None or week_of(result.deadline) != order.order_week
        ):
            continue
        now[result.product_id] = result.quantity
    ordered = {line.product: line.quantity for line in order.state.lines}
    found: list[Deviation] = []
    products: Iterable[int] = sorted(set(ordered) | set(now))
    for product in products:
        have = ordered.get(product, ZERO)
        recommended = now.get(product, ZERO)
        difference = recommended - have if order.state.status == domain.DRAFT else recommended
        if difference != 0:
            found.append(Deviation(product, have, recommended, difference))
    return found
