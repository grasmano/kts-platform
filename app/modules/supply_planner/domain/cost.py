"""Estimated cost and the order dates of a recommendation (ARCHITECTURE §9.2 h, j; D-51, D-52,
D-68, SP10, SP14).

- Receipts count at the start of a week, so the earliest arrival week ``a_min`` is the first week
  whose Monday is not before the arrival day, and the order deadline is the latest order day that
  still arrives by the Monday of the order week ``a`` (D-70).
- Cost = quantity x purchase price (the product's parameter, otherwise Erply's ``purchasePrice``),
  with its source, in the purchase currency and in EUR when the rate is set; no price — "no
  price". Freight per unit by the default route and container type on the departure day; "with
  freight" = cost + freight per unit x quantity, only when both are in one currency.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from app.modules.supply_planner.domain.calendar import (
    FactoryCalendar,
    LeadTime,
    after_working_days,
    latest_order_date,
)
from app.modules.supply_planner.domain.freight import FreightPerUnit, to_eur


def arrival_week(arrival: date, first_week: date) -> int:
    """The first week index whose Monday is on or after ``arrival``."""
    days = (arrival - first_week).days
    return max(0, -(-days // 7))


def order_deadline(
    order_week: int, first_week: date, lead: LeadTime, calendar: FactoryCalendar
) -> date:
    return latest_order_date(first_week + timedelta(weeks=order_week), lead, calendar)


def departure_day(order_day: date, lead: LeadTime, calendar: FactoryCalendar) -> date:
    """The day the goods leave for the port of loading's ship: after the factory's stages and the
    way to the port — the day freight rates are read for."""
    assert lead.preparation is not None and lead.production is not None
    ready = after_working_days(calendar, order_day, lead.preparation)
    ready = after_working_days(calendar, ready, lead.production)
    return ready + timedelta(days=lead.to_port or 0)


@dataclass(frozen=True)
class Cost:
    amount: Decimal | None  # quantity x price, in ``currency``
    currency: str | None
    eur: Decimal | None
    price_source: str  # "product", "erply" or "none"
    freight_per_unit: Decimal | None
    freight_currency: str | None
    freight_total: Decimal | None
    with_freight: Decimal | None
    # "no_price", "no_rate", "no_volume", "no_container", "no_route", "no_eur_rate"
    missing: tuple[str, ...]


def estimate(
    quantity: Decimal,
    own_price: tuple[Decimal, str] | None,
    erply_price: tuple[Decimal, str] | None,
    eur_rates: Mapping[str, Decimal],
    freight: FreightPerUnit | None,
) -> Cost:
    missing: list[str] = []
    if own_price is not None:
        price, currency, source = own_price[0], own_price[1], "product"
    elif erply_price is not None:
        price, currency, source = erply_price[0], erply_price[1], "erply"
    else:
        price, currency, source = None, None, "none"
        missing.append("no_price")
    amount = None if price is None else price * quantity
    eur = None
    if amount is not None and currency is not None:
        eur = to_eur(amount, currency, eur_rates)
        if eur is None:
            missing.append("no_eur_rate")
    per_unit = freight.amount if freight is not None else None
    freight_currency = freight.currency if freight is not None else None
    if freight is None:
        missing.append("no_rate")
    elif freight.missing is not None:
        # "no_rate", "no_volume", "no_container", "no_route" (owner, UAT of Gate 5: a missing
        # default container type was shown as "no rate").
        missing.append(freight.missing)
    total = None if per_unit is None else per_unit * quantity
    combined = None
    if amount is not None and total is not None and freight_currency == currency:
        combined = amount + total
    return Cost(
        amount, currency, eur, source, per_unit, freight_currency, total, combined, tuple(missing)
    )
