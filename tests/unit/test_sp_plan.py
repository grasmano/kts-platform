"""Manual plan tools (SUP-06, B13). Expected values by hand; 4 January 2027 is a Monday."""

from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.modules.supply_planner.domain.plan import (
    from_start,
    month_of_week,
    scaled,
    set_range,
    spread_by_months,
    spread_even,
    within,
)

W1 = date(2027, 1, 4)
D = Decimal


def test_an_annual_volume_spread_evenly_sums_exactly() -> None:
    plan = spread_even(D(5200), W1)
    assert len(plan) == 52 and set(plan.values()) == {D(100)}
    # 1 000 / 52 = 19.230769… -> 19.230769 in 51 weeks, the last takes the remainder.
    odd = spread_even(D(1000), W1)
    assert sum(odd.values()) == D(1000)
    assert odd[W1] == D("19.230769")
    assert odd[W1 + timedelta(weeks=51)] == D(1000) - 51 * D("19.230769")


def test_monthly_shares_go_to_the_weeks_of_each_month() -> None:
    """Only January (4 weeks of 2027 by their Thursday: 4, 11, 18, 25 January) and February
    (1, 8, 15, 22 February) have shares, 60 % and 40 %: 1 200 -> 180 a week in January, 120 in
    February, nothing in the other months."""
    shares = [D("0.6"), D("0.4")] + [D(0)] * 10
    plan = spread_by_months(D(1200), W1, shares)
    january = [W1 + timedelta(weeks=i) for i in range(4)]
    february = [W1 + timedelta(weeks=i) for i in range(4, 8)]
    assert [plan[w] for w in january] == [D(180)] * 4
    assert [plan[w] for w in february] == [D(120)] * 4
    assert sum(plan.values()) == D(1200)
    assert month_of_week(date(2027, 3, 29)) == 4  # its Thursday is 1 April


def test_wrong_shares_are_refused() -> None:
    with pytest.raises(ValueError):
        spread_by_months(D(1), W1, [D("0.5")] * 12)
    with pytest.raises(ValueError):
        spread_by_months(D(1), W1, [D(1)] + [D(0)] * 10)


def test_nothing_before_the_sales_start() -> None:
    plan = spread_even(D(5200), W1)
    started = from_start(plan, date(2027, 1, 13))  # Wednesday of week 2
    assert started[W1] == D(0) and started[W1 + timedelta(weeks=1)] == D(100)


def test_b13_an_analog_times_a_coefficient() -> None:
    """A new product without history: the analog's profile times 0.6, a year later."""
    profile = {W1: D(50), W1 + timedelta(weeks=1): D("12.5")}
    copy = scaled(profile, D("0.6"), shift_weeks=52)
    assert copy == {W1 + timedelta(weeks=52): D(30), W1 + timedelta(weeks=53): D("7.5")}


def test_a_range_is_set_and_the_horizon_is_complete() -> None:
    plan = set_range({}, W1 + timedelta(weeks=2), W1 + timedelta(weeks=3), D(40))
    full = within(plan, W1, 6)
    assert list(full.values()) == [D(0), D(0), D(40), D(40), D(0), D(0)]
    with pytest.raises(ValueError):
        set_range({}, W1 + timedelta(weeks=3), W1, D(1))
    with pytest.raises(ValueError):
        set_range({}, W1, W1, D(-1))
