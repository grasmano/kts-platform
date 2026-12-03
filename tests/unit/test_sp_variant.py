"""Metrics of a delivery variant (SP15, T24, SUP-18). Every expected value by hand."""

from decimal import Decimal

from app.modules.supply_planner.domain.projection import Shortfall, Week
from app.modules.supply_planner.domain.variant import Delivery, metrics

D = Decimal
DEF = Shortfall.DEFERRED
WEEKS = [Week(D(0), D(0), D(20), D(0)) for _ in range(6)]
RESERVE = [D(10)] * 6


def test_sp15_metrics_of_a_hypothetical_delivery() -> None:
    """Stock 0, demand 20 a week, reserve 10, 100 arriving in week 1, price 100 EUR, 26 % a year.
    J = -20, 60, 40, 20, 0, -20: the first shortage is week 0, the largest unmet 20. Surplus at
    arrival 60 - 10 = 50 units = 2.5 weeks (20 + 20 + 10 of 20). Excess over the reserve from
    week 1: 50 + 30 + 10 + 0 + 0 = 90 unit-weeks -> 9 000 EUR-weeks, peak 5 000 EUR; holding
    9 000 x 26 % / 52 = 45 EUR."""
    found = metrics(D(0), WEEKS, [Delivery(1, D(100))], RESERVE, (DEF, DEF), D(100), D(26))
    assert (found.arrival_week, found.first_shortage, found.shortage) == (1, 0, D(20))
    assert (found.surplus, found.surplus_weeks) == (D(50), D("2.5"))
    assert (found.capital_weeks, found.peak_capital, found.holding_cost) == (
        D(9000),
        D(5000),
        D(45),
    )


def test_t24_a_bigger_cheaper_delivery_shows_its_surplus_and_capital() -> None:
    """The same week with 200: J = -20, 160, 140, 120, 100, 80 -> no shortage after arrival;
    surplus 150 = 7.5 weeks of demand, but only 4 weeks remain: the cover counts what is there.
    Excess 150 + 130 + 110 + 90 + 70 = 550 unit-weeks."""
    found = metrics(D(0), WEEKS, [Delivery(1, D(200))], RESERVE, (DEF, DEF), D(100), D(26))
    assert found.surplus == D(150) and found.surplus_weeks == D(4)
    assert found.capital_weeks == D(55000)


def test_no_price_no_capital_and_no_rate_no_holding_cost() -> None:
    no_price = metrics(D(0), WEEKS, [Delivery(1, D(100))], RESERVE, (DEF, DEF), None, D(26))
    assert (no_price.capital_weeks, no_price.holding_cost) == (None, None)
    no_rate = metrics(D(0), WEEKS, [Delivery(1, D(100))], RESERVE, (DEF, DEF), D(100), None)
    assert (no_rate.capital_weeks, no_rate.holding_cost) == (D(9000), None)


def test_no_delivery_in_the_horizon() -> None:
    found = metrics(D(0), WEEKS, [Delivery(9, D(100))], RESERVE, (DEF, DEF), D(1), D(1))
    assert (found.arrival_week, found.surplus, found.first_shortage) == (None, D(0), 0)


def test_totals_take_the_earliest_weeks_and_sum_the_rest() -> None:
    """Two lines: arrivals 8 and 9, first shortage none and 10, shortages 0 and 5, capital 100 and
    50; a money sum with one line unpriced is unknown."""
    from app.modules.supply_planner.domain.variant import Metrics, totals

    a = Metrics(8, None, Decimal(0), Decimal(10), Decimal(1), Decimal(100), Decimal(20), Decimal(1))
    b = Metrics(9, 10, Decimal(5), Decimal(3), Decimal(1), Decimal(50), Decimal(10), None)
    found = totals([a, b])
    assert (found.arrival_week, found.first_shortage, found.shortage, found.surplus) == (
        8,
        10,
        Decimal(5),
        Decimal(13),
    )
    assert (found.capital_weeks, found.holding_cost) == (Decimal(150), None)
