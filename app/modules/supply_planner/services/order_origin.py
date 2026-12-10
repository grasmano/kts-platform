"""The origin class of what each order line rests on (D-61: visible "in the order line and the
XLSX"; review WP7): MOQ, the multiple, the route's days and the package — each a manual setting,
confirmed by KTS or no data; the package also "erply" — taken from Erply, an assumption (Q-27,
owner 10.12.2026) — and the business rules of the line's calculation that are still
assumptions. Read as they are now, beside the line."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from sqlalchemy.orm import Session

from app.modules.supply_planner.models import FactoryVersion, RouteVersion, SkuVersion
from app.modules.supply_planner.services import logistics, orders, rules, sku
from app.modules.supply_planner.services import run as planning_run
from app.modules.supply_planner.services.versioning import current_version

NO_DATA: Final = "no_data"


@dataclass(frozen=True)
class LineOrigin:
    moq: str  # "manual", "confirmed" or "no_data"
    multiple: str
    lead_time: str
    package: str  # also "erply"
    assumptions: tuple[str, ...]  # rule codes of the line's calculation still assumptions
    moq_value: Decimal | None = None  # the values themselves (ORD-02)
    multiple_value: Decimal | None = None


def origins(db: Session, order: orders.Order) -> dict[int, LineOrigin]:
    factory = current_version(db, FactoryVersion, "factory_id", order.factory_id)
    route = (
        current_version(db, RouteVersion, "route_id", order.state.route)
        if order.state.route is not None
        else None
    )
    # A route whose stage has no days gives no lead time: "no data", whatever its class.
    lead = (
        route.origin
        if route is not None and not logistics.lead_time_of(route).missing()
        else NO_DATA
    )
    states = rules.current(db)
    found: dict[int, LineOrigin] = {}
    for line in order.state.lines:
        row = sku.current(db, line.product)
        rule = sku.order_rule(row, factory)
        package = sku.effective_of(db, line.product).package_class

        def of(source: str, row: SkuVersion | None = row) -> str:
            chosen = row if source == "product" else factory if source == "factory" else None
            return chosen.origin if chosen is not None else NO_DATA

        result = planning_run.current_result(db, line.product, order.warehouse_id)
        used = list((result.result or {}).get("rules_used", [])) if result is not None else []
        found[line.product] = LineOrigin(
            of(rule.moq_source) if rule.moq is not None else NO_DATA,
            of(rule.multiple_source) if rule.multiple is not None else NO_DATA,
            lead,
            NO_DATA
            if package == "none"
            else "erply"
            if package == "erply"
            else row.origin
            if row is not None
            else NO_DATA,
            tuple(rules.assumptions(states, used)),
            rule.moq,
            rule.multiple,
        )
    return found
