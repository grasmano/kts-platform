"""Demand history by week (SUP-05, B01, B03, B05, B09, SP05, SP12, D-16). Expected values by hand;
4 January 2027 is a Monday."""

from datetime import date
from decimal import Decimal

import pytest

from app.modules.supply_planner.domain.demand import (
    Availability,
    LineClass,
    Outage,
    SalesLine,
    StockPeriod,
    classify,
    planning_stock,
    sales_in_days,
    week_of,
    weekly_history,
)

W1, W2, W3 = date(2027, 1, 4), date(2027, 1, 11), date(2027, 1, 18)
D = Decimal


def test_b01_sp12_every_channel_is_one_demand() -> None:
    """A retail chain bought 100, e-commerce 10, a B2B customer 5: one demand of 115 in the week;
    the customer or channel never decides (D-43), only the document type's class."""
    lines = [
        SalesLine(date(2027, 1, 5), D(100), "demand"),
        SalesLine(date(2027, 1, 6), D(10), "demand"),
        SalesLine(date(2027, 1, 10), D(5), "demand"),  # Sunday: still week 1
    ]
    (week,) = weekly_history(lines, W1, W1, [], [])
    assert (week.regular, week.one_off) == (D(115), D(0))


def test_b03_transfers_returns_and_unclassified_types_are_not_demand() -> None:
    lines = [
        SalesLine(date(2027, 1, 5), D(30), "transfer"),
        SalesLine(date(2027, 1, 5), D(4), "return"),
        SalesLine(date(2027, 1, 5), D(7), "internal"),
        SalesLine(date(2027, 1, 5), D(9), "ignore"),
        SalesLine(date(2027, 1, 5), D(11), None),
        SalesLine(date(2027, 1, 5), D(20), "demand"),
    ]
    assert [classify(x) for x in lines] == [
        LineClass.NOT_DEMAND,
        LineClass.RETURN,
        LineClass.NOT_DEMAND,
        LineClass.NOT_DEMAND,
        LineClass.NO_DATA,
        LineClass.REGULAR,
    ]
    (week,) = weekly_history(lines, W1, W1, [], [])
    # A return is neither demand nor subtracted from it (assumption until Q-04).
    assert (week.regular, week.one_off) == (D(20), D(0))


def test_b05_a_one_off_sale_is_kept_apart_from_regular_demand() -> None:
    lines = [
        SalesLine(date(2027, 1, 12), D(500), "demand", one_off=True),
        SalesLine(date(2027, 1, 13), D(25), "demand"),
    ]
    weeks = weekly_history(lines, W1, W2, [], [])
    assert [(w.week, w.regular, w.one_off) for w in weeks] == [
        (W1, D(0), D(0)),  # a week without sales is a week of zero demand
        (W2, D(25), D(500)),
    ]


def test_b09_a_week_without_the_product_and_unknown_weeks() -> None:
    """Stock read from 6 January: week 1 is unknown (counts as available, D-50); zero from 11 to
    18 January, so week 2 is without the product; 2 units from 18 January make week 3 available."""
    history = [
        StockPeriod(date(2027, 1, 6), date(2027, 1, 11), D(3)),
        StockPeriod(date(2027, 1, 11), date(2027, 1, 18), D(0)),
        StockPeriod(date(2027, 1, 18), None, D(2)),
    ]
    weeks = weekly_history([], W1, W3, history, [])
    assert [w.availability for w in weeks] == [
        Availability.UNKNOWN,
        Availability.WITHOUT,
        Availability.AVAILABLE,
    ]


def test_zero_for_part_of_a_week_keeps_the_week_and_a_manual_mark_covers_the_past() -> None:
    history = [
        StockPeriod(date(2027, 1, 4), date(2027, 1, 8), D(0)),
        StockPeriod(date(2027, 1, 8), None, D(5)),
    ]
    (partial,) = weekly_history([], W1, W1, history, [])
    assert partial.availability is Availability.AVAILABLE
    # Before the stock was read, a mark of the past covering the whole week makes it "without";
    # a mark of part of a week does not.
    marks = [
        Outage(date(2026, 12, 28), date(2027, 1, 3)),
        Outage(date(2027, 1, 11), date(2027, 1, 13)),
    ]
    weeks = weekly_history([], date(2026, 12, 28), W2, [StockPeriod(W2, None, D(1))], marks)
    assert [w.availability for w in weeks] == [
        Availability.WITHOUT,
        Availability.UNKNOWN,
        Availability.AVAILABLE,
    ]


def test_sp05_stock_for_planning_by_the_setting() -> None:
    assert planning_stock(D(500), D(300), "available") == D(200)
    assert planning_stock(D(500), D(300), "physical") == D(500)
    # Reserved above physical: already promised, negative available (ARCHITECTURE §9.2 f).
    assert planning_stock(D(100), D(150), "available") == D(-50)
    with pytest.raises(ValueError):
        planning_stock(D(1), D(0), "other")


def test_sales_for_the_last_days_count_regular_and_one_off_demand() -> None:
    as_of = date(2027, 3, 31)
    lines = [
        SalesLine(date(2027, 3, 31), D(1), "demand"),
        SalesLine(date(2027, 3, 2), D(10), "demand"),  # 29 days back: inside 30 days
        SalesLine(date(2027, 3, 1), D(100), "demand", one_off=True),  # 30 days back: outside
        SalesLine(date(2027, 1, 1), D(1000), "demand"),
        SalesLine(date(2027, 3, 30), D(7), "transfer"),
    ]
    assert sales_in_days(lines, as_of, 30) == D(11)
    assert sales_in_days(lines, as_of, 90) == D(1111)


def test_weeks_are_iso_weeks() -> None:
    assert week_of(date(2027, 1, 10)) == W1
    assert week_of(date(2027, 1, 1)) == date(2026, 12, 28)
    with pytest.raises(ValueError):
        weekly_history([], date(2027, 1, 5), W2, [], [])
