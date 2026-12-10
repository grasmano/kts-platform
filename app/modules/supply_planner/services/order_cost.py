"""The cost of an order (WP7 slice 4; ORD-08, D-68, O11, T23): the goods at the line prices and
the freight of its containers, in the order's view and its export. Money — only for
``supply_planner.financials``; the caller decides who sees it.

- **Planned shipment day** — the day the goods leave the port of loading: the ETA minus the days
  after it on the order's route (sea, port and customs, to the warehouse, receiving). It is the
  inverse of how a draft's ETA is made, and it moves with the ETA (T19, T20, T23).
- **Freight** — the rate of the route and container type on that day for each container the
  layout uses, spread over the lines by the volume they take (Q-35). No date, route, container
  type, rate or volume — "no data" with its reason (``domain.freight.order_freight``).
- **Goods** — quantity x the product's own price, else Erply's price in the currency of the rule
  (D-70), converted to EUR at the set rates; the share of freight in the cost with freight — in EUR.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final, cast

from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.modules.supply_planner.domain import composition as composition_domain
from app.modules.supply_planner.domain import cost as cost_domain
from app.modules.supply_planner.domain import freight as freight_domain
from app.modules.supply_planner.models import RouteVersion
from app.modules.supply_planner.services import composition, orders, rates, rules, sku
from app.modules.supply_planner.services.versioning import current_version

ZERO: Final = Decimal(0)


@dataclass(frozen=True)
class LineCost:
    product: int
    volume: Decimal | None  # m³ the line takes
    goods: Decimal | None  # quantity x price, in ``currency``
    currency: str | None
    goods_eur: Decimal | None
    freight: Decimal | None  # its part of the order's freight, in the freight currency


@dataclass(frozen=True)
class OrderCost:
    shipment_day: date | None
    freight: freight_domain.OrderFreight
    freight_eur: Decimal | None
    goods_eur: Decimal | None  # every line priced in EUR, else None
    share: Decimal | None  # % of freight in the cost with freight
    lines: tuple[LineCost, ...]
    # Why the estimate covers only part of the order: "overflow" (what does not fit pays no
    # freight yet), "no_package" (a line cannot be laid) — review WP7.
    incomplete: tuple[str, ...] = ()


def _after_port(db: Session, route_id: int | None) -> int | None:
    if route_id is None:
        return None
    route = current_version(db, RouteVersion, "route_id", route_id)
    if route is None:
        return None
    after_port = (
        route.sea_days,
        route.port_customs_days,
        route.to_warehouse_days,
        route.receiving_days,
    )
    if any(days is None for days in after_port):
        return None
    return int(sum(d for d in after_port if d is not None))


def shipment_day(db: Session, order: orders.Order, eta: date | None = None) -> date | None:
    """The day the goods arriving on ``eta`` (the order's ETA if None) leave the port."""
    arrival = eta or order.state.eta
    days = _after_port(db, order.state.route)
    if arrival is None or days is None:
        return None
    return arrival - timedelta(days=days)


_UNSET: Final = object()


def cost(
    db: Session, order: orders.Order, laid: composition_domain.Layout | object | None = _UNSET
) -> OrderCost:
    """``laid`` — the layout already made for the order, None included ("no layout"): the
    freight, its units and the marks of an incomplete estimate then come from that one reading,
    never from a second one (review WP7 verify 2, 3)."""
    found = (
        composition.layout(db, order)
        if laid is _UNSET
        else cast("composition_domain.Layout | None", laid)
    )
    rows = {line.product: sku.current(db, line.product) for line in order.state.lines}
    # The unit volume as the layout takes it: the product's own, else Erply's (owner 10.12.2026).
    packages = {product: sku.effective_of(db, product).volume for product in rows}
    unit = {
        product: volume if volume is not None and volume > 0 else None
        for product, volume in packages.items()
    }
    # What each container carries, by the volume each part takes; a frozen container keeps the
    # volumes of its approval, and its own ETA gives its shipment day.
    carried: list[tuple[date | None, dict[int, Decimal]]] = []
    if order.state.boxes:
        for box in order.state.boxes:
            parts: dict[int, Decimal] = {}
            for (product, _quantity), volume in zip(box.parts, box.volumes, strict=False):
                parts[product] = parts.get(product, ZERO) + volume
            carried.append((shipment_day(db, order, box.eta), parts))
    elif found is not None:
        for container in found.containers:
            parts = {}
            for part in container.parts:
                volume = part.quantity * (unit.get(part.product) or ZERO)
                parts[part.product] = parts.get(part.product, ZERO) + volume
            carried.append((shipment_day(db, order), parts))
    volumes: dict[int, Decimal | None] = {}
    for _day, parts in carried:
        for product, volume in parts.items():
            volumes[product] = (volumes.get(product) or ZERO) + volume
    for line in order.state.lines:
        volumes.setdefault(line.product, None)
    incomplete: list[str] = []
    if found is not None and found.overflow:
        incomplete.append("overflow")
    if found is not None and (found.no_data or found.too_big):
        incomplete.append("no_package")
    day = shipment_day(db, order)
    active = [r for r in rates.current_rates(db) if r.active]
    freight = (
        freight_domain.containers_freight(
            rates.domain_rates_of(active), order.state.route, order.state.container_type, carried
        )
        if found is not None
        else freight_domain.OrderFreight(None, 0, None, None, {}, ("no_container",))
    )
    eur_rates = {c: v.eur_per_unit for c, v in rates.exchange_rates(db).items()}
    erply_currency = rules.current(db)["erply_price_currency"].value
    lines: list[LineCost] = []
    for line in order.state.lines:
        row = rows[line.product]
        own = (
            (row.purchase_price, row.currency)
            if row is not None and row.purchase_price is not None and row.currency
            else None
        )
        erply = catalog_read.purchase_price(db, line.product)
        estimate = cost_domain.estimate(
            line.quantity,
            own,
            (erply, erply_currency) if erply is not None and own is None else None,
            eur_rates,
            None,
        )
        lines.append(
            LineCost(
                line.product,
                volumes.get(line.product),
                estimate.amount,
                estimate.currency,
                estimate.eur,
                freight.per_line.get(line.product),
            )
        )
    goods_eur = (
        sum((x.goods_eur for x in lines if x.goods_eur is not None), ZERO)
        if lines and all(x.goods_eur is not None for x in lines)
        else None
    )
    freight_eur = (
        freight_domain.to_eur(freight.total, freight.currency, eur_rates)
        if freight.total is not None and freight.currency is not None
        else None
    )
    return OrderCost(
        day,
        freight,
        freight_eur,
        goods_eur,
        freight_domain.freight_share(goods_eur, freight_eur),
        tuple(lines),
        tuple(incomplete),
    )
