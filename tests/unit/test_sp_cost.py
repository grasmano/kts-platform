"""Estimated cost and order dates (SP10, SP14, SP03, D-51, D-52). Expected values by hand; the
horizon starts on Monday 1 March 2027."""

from datetime import date
from decimal import Decimal

from app.modules.supply_planner.domain.calendar import Closure, FactoryCalendar, LeadTime
from app.modules.supply_planner.domain.cost import (
    arrival_week,
    departure_day,
    estimate,
    order_deadline,
)
from app.modules.supply_planner.domain.freight import FreightPerUnit, Rate

D = Decimal
FIRST = date(2027, 3, 1)
MON_FRI = FactoryCalendar(frozenset({1, 2, 3, 4, 5}))
LEAD = LeadTime(0, 10, 0, 30, 0, 0, 0)
RATE = Rate(1, 2, date(2027, 1, 1), None, D(3000), "EUR")


def test_arrival_counts_from_the_next_monday() -> None:
    assert arrival_week(date(2027, 3, 1), FIRST) == 0
    assert arrival_week(date(2027, 3, 3), FIRST) == 1  # Wednesday: usable from next Monday
    assert arrival_week(date(2027, 3, 8), FIRST) == 1
    assert arrival_week(date(2027, 2, 20), FIRST) == 0


def test_sp03_the_deadline_moves_earlier_by_a_closure() -> None:
    """Order week 3 (Monday 22 March): 10 working days + 30 sea days. Production must end by
    20 February (the sea stage starts on 20 February at the latest): ten working days 8-19
    February -> order on 8 February. With the factory closed 4-14 February: 15-19 February (5)
    and 1-3 February (3) and 28-29 January (2) -> order on 28 January."""
    assert order_deadline(3, FIRST, LEAD, MON_FRI) == date(2027, 2, 8)
    closed = FactoryCalendar(MON_FRI.weekdays, (Closure(date(2027, 2, 4), date(2027, 2, 14)),))
    assert order_deadline(3, FIRST, LEAD, closed) == date(2027, 1, 28)


def test_the_departure_day_reads_the_freight_rate() -> None:
    # Order Monday 1 March: ten working days 1-5 and 8-12 March, the next stage starts the day
    # after the last one — 13 March; no way to the port.
    assert departure_day(date(2027, 3, 1), LEAD, MON_FRI) == date(2027, 3, 13)


def test_sp10_sp14_cost_with_its_source_currency_eur_and_freight() -> None:
    """120 units at 731.25 CNY (the product's price), 0.13 EUR per CNY: 87 750 CNY, 11 407.50 EUR.
    Freight 6.00 EUR per unit: 720 EUR; "with freight" only in one currency — here not."""
    freight = FreightPerUnit(D("6.00"), "EUR", RATE, None)
    cost = estimate(D(120), (D("731.25"), "CNY"), (D(700), "EUR"), {"CNY": D("0.13")}, freight)
    assert (cost.amount, cost.currency, cost.price_source) == (D("87750.00"), "CNY", "product")
    assert cost.eur == D("11407.5000")
    assert (cost.freight_total, cost.with_freight) == (D("720.00"), None)
    in_eur = estimate(D(120), None, (D(100), "EUR"), {}, freight)
    assert (in_eur.price_source, in_eur.amount, in_eur.with_freight) == (
        "erply",
        D(12000),
        D("12720.00"),
    )


def test_no_price_and_no_rate_are_named() -> None:
    cost = estimate(D(10), None, None, {}, FreightPerUnit(None, None, None, "no_rate"))
    assert (cost.amount, cost.price_source, cost.missing) == (None, "none", ("no_price", "no_rate"))
    no_eur = estimate(D(10), (D(1), "USD"), None, {}, None)
    assert no_eur.missing == ("no_eur_rate", "no_rate")
