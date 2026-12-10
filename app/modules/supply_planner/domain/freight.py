"""Freight per unit and costs (SUP-17, D-51, D-68, Q-34, Q-35).

A rate is valid for a route x container type over a period (both ends included; an open end — until
further notice). Per unit, at a full container and by volume (Q-35, an assumption until KTS
answers): rate x package volume / usable volume of the container. No rate on the day, no package
volume or no container volume — no value: nothing is substituted ("no rate", "no data").

Amounts stay exact ``Decimal``; rounding is for display only.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

EUR: Final = "EUR"


@dataclass(frozen=True)
class Rate:
    route_id: int
    container_type_id: int
    start: date
    end: date | None
    amount: Decimal
    currency: str

    def covers(self, day: date) -> bool:
        return self.start <= day and (self.end is None or day <= self.end)


@dataclass(frozen=True)
class FreightPerUnit:
    """The result with its reason when there is none: "no_rate", "no_volume", or what was not
    there to look a rate up with: "no_container" (no default container type), "no_route"."""

    amount: Decimal | None
    currency: str | None
    rate: Rate | None
    missing: str | None


def overlaps(a: Rate, b: Rate) -> bool:
    """Whether two periods of the same route and container type share a day."""
    if (a.route_id, a.container_type_id) != (b.route_id, b.container_type_id):
        return False
    a_end = a.end or date.max
    b_end = b.end or date.max
    return a.start <= b_end and b.start <= a_end


def pick_rate(
    rates: Iterable[Rate], route_id: int, container_type_id: int, day: date
) -> Rate | None:
    """The rate of the route and container type valid on ``day``; periods never overlap (the
    reference refuses it), so there is at most one."""
    found = [
        r
        for r in rates
        if r.route_id == route_id and r.container_type_id == container_type_id and r.covers(day)
    ]
    if len(found) > 1:
        raise ValueError("overlapping rates")
    return found[0] if found else None


def freight_per_unit(
    rates: Iterable[Rate],
    route_id: int,
    container_type_id: int,
    day: date,
    package_volume: Decimal | None,
    container_volume: Decimal | None,
) -> FreightPerUnit:
    rate = pick_rate(rates, route_id, container_type_id, day)
    if rate is None:
        return FreightPerUnit(None, None, None, "no_rate")
    if not package_volume or package_volume <= 0 or not container_volume or container_volume <= 0:
        return FreightPerUnit(None, rate.currency, rate, "no_volume")
    return FreightPerUnit(
        rate.amount * package_volume / container_volume, rate.currency, rate, None
    )


def to_eur(amount: Decimal, currency: str, eur_per_unit: Mapping[str, Decimal]) -> Decimal | None:
    """The amount in EUR when the currency's rate to EUR is set (D-51); EUR as it is."""
    if currency == EUR:
        return amount
    rate = eur_per_unit.get(currency)
    return None if rate is None else amount * rate


def with_freight(goods_cost: Decimal, per_unit: Decimal, quantity: Decimal) -> Decimal:
    """Cost "with freight" (D-68): the goods plus freight per unit x quantity, same currency."""
    return goods_cost + per_unit * quantity


@dataclass(frozen=True)
class OrderFreight:
    """The freight of an order (ORD-08, D-68): each container at the rate of the route and
    container type on the planned shipment day; the total spread over the lines by the volume
    they take (Q-35, an assumption until KTS answers). ``missing`` names why a value is absent:
    "no_date", "no_route", "no_container", "no_rate", "no_volume"; nothing is substituted."""

    rate: Rate | None
    containers: int
    total: Decimal | None
    currency: str | None
    per_line: Mapping[int, Decimal]  # product -> its part of the total
    missing: tuple[str, ...]
    per_container: tuple[Decimal, ...] = ()  # each container's rate, in its order


def order_freight(
    rates: Iterable[Rate],
    route_id: int | None,
    container_type_id: int | None,
    day: date | None,
    containers: int,
    volumes: Mapping[int, Decimal | None],
) -> OrderFreight:
    """``volumes`` — the volume each line takes (units x unit volume); None — unknown."""
    missing = tuple(
        name
        for name, absent in (
            ("no_date", day is None),
            ("no_route", route_id is None),
            ("no_container", container_type_id is None),
        )
        if absent
    )
    if missing:
        return OrderFreight(None, containers, None, None, {}, missing)
    assert route_id is not None and container_type_id is not None and day is not None
    rate = pick_rate(rates, route_id, container_type_id, day)
    if rate is None:
        return OrderFreight(None, containers, None, None, {}, ("no_rate",))
    total = rate.amount * containers
    known = [v for v in volumes.values() if v is not None and v > 0]
    if len(known) != len(volumes) or not known:
        return OrderFreight(rate, containers, total, rate.currency, {}, ("no_volume",))
    whole = sum(known, Decimal(0))
    per_line = {product: total * volume / whole for product, volume in volumes.items() if volume}
    return OrderFreight(rate, containers, total, rate.currency, per_line, ())


def freight_share(goods: Decimal | None, freight: Decimal | None) -> Decimal | None:
    """The share of freight in the cost with freight, in %: freight / (goods + freight); both in
    one currency. None — either unknown, or no cost at all."""
    if goods is None or freight is None or goods + freight <= 0:
        return None
    return freight * 100 / (goods + freight)


def containers_freight(
    rates: Iterable[Rate],
    route_id: int | None,
    container_type_id: int | None,
    containers: Sequence[tuple[date | None, Mapping[int, Decimal]]],
) -> OrderFreight:
    """The freight of each container at the rate of its own shipment day; the total spread over
    the lines by the volume they take in the containers (Q-35, O11): a part left out of every
    container — overflow — takes no room and pays nothing (review WP7). ``containers`` —
    (shipment day, product -> volume carried)."""
    missing: list[str] = []
    if route_id is None:
        missing.append("no_route")
    if container_type_id is None:
        missing.append("no_container")
    if any(day is None for day, _parts in containers):
        missing.append("no_date")
    if missing:
        return OrderFreight(None, len(containers), None, None, {}, tuple(missing))
    assert route_id is not None and container_type_id is not None
    total = Decimal(0)
    currency: str | None = None
    first: Rate | None = None
    carried: dict[int, Decimal] = {}
    amounts: list[Decimal] = []
    for day, parts in containers:
        assert day is not None
        rate = pick_rate(rates, route_id, container_type_id, day)
        if rate is None or (currency is not None and rate.currency != currency):
            return OrderFreight(None, len(containers), None, None, {}, ("no_rate",))
        first = first or rate
        currency = rate.currency
        total += rate.amount
        amounts.append(rate.amount)
        for product, volume in parts.items():
            carried[product] = carried.get(product, Decimal(0)) + volume
    whole = sum(carried.values(), Decimal(0))
    if whole <= 0:
        return OrderFreight(
            first, len(containers), total, currency, {}, ("no_volume",), tuple(amounts)
        )
    per_line = {product: total * volume / whole for product, volume in carried.items() if volume}
    return OrderFreight(first, len(containers), total, currency, per_line, (), tuple(amounts))
