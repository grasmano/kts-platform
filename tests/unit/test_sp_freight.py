"""Freight per unit (SP14, SUP-17, T23). Expected values are calculated by hand."""

from datetime import date
from decimal import Decimal

import pytest

from app.modules.supply_planner.domain.freight import (
    Rate,
    freight_per_unit,
    overlaps,
    pick_rate,
    to_eur,
    with_freight,
)

ROUTE, FORTY = 1, 2
WINTER = Rate(ROUTE, FORTY, date(2027, 1, 1), date(2027, 3, 31), Decimal(3000), "EUR")
SPRING = Rate(ROUTE, FORTY, date(2027, 4, 1), None, Decimal(3600), "EUR")


def test_sp14_freight_per_unit_and_cost_with_freight() -> None:
    """SP14: 3 000 EUR for a 40' of 67 m3, package 0.134 m3 -> 3 000 x 0.134 / 67 = 6.00 EUR."""
    result = freight_per_unit(
        [WINTER, SPRING], ROUTE, FORTY, date(2027, 2, 15), Decimal("0.134"), Decimal(67)
    )
    assert result.missing is None and result.rate == WINTER
    assert result.amount == Decimal("6.00") and result.currency == "EUR"
    # 100 units at 120.00 EUR: goods 12 000.00, with freight 12 000.00 + 6.00 x 100 = 12 600.00.
    assert with_freight(Decimal("12000.00"), Decimal("6.00"), Decimal(100)) == Decimal("12600.00")


def test_t23_a_new_rate_for_its_period_changes_freight() -> None:
    """T23: from 1 April the rate is 3 600 -> 3 600 x 0.134 / 67 = 7.20 EUR."""
    result = freight_per_unit(
        [WINTER, SPRING], ROUTE, FORTY, date(2027, 4, 1), Decimal("0.134"), Decimal(67)
    )
    assert result.amount == Decimal("7.20") and result.rate == SPRING


def test_no_rate_or_no_volume_is_never_substituted() -> None:
    before = freight_per_unit([WINTER], ROUTE, FORTY, date(2026, 12, 31), Decimal(1), Decimal(67))
    assert (before.amount, before.missing) == (None, "no_rate")
    other_container = freight_per_unit([WINTER], ROUTE, 3, date(2027, 2, 1), Decimal(1), Decimal(1))
    assert other_container.missing == "no_rate"
    no_volume = freight_per_unit([WINTER], ROUTE, FORTY, date(2027, 2, 1), None, Decimal(67))
    assert (no_volume.amount, no_volume.missing) == (None, "no_volume")
    zero = freight_per_unit([WINTER], ROUTE, FORTY, date(2027, 2, 1), Decimal(1), Decimal(0))
    assert zero.missing == "no_volume"


def test_periods_overlap_by_any_shared_day() -> None:
    assert not overlaps(WINTER, SPRING)
    assert overlaps(WINTER, Rate(ROUTE, FORTY, date(2027, 3, 31), None, Decimal(1), "EUR"))
    assert not overlaps(WINTER, Rate(ROUTE, 3, date(2027, 1, 1), None, Decimal(1), "EUR"))
    with pytest.raises(ValueError):
        pick_rate([WINTER, WINTER], ROUTE, FORTY, date(2027, 1, 5))


def test_eur_only_with_a_set_rate() -> None:
    assert to_eur(Decimal(100), "EUR", {}) == Decimal(100)
    # 6 400 CNY at 0.13 EUR per CNY -> 832 EUR.
    assert to_eur(Decimal(6400), "CNY", {"CNY": Decimal("0.13")}) == Decimal("832.00")
    assert to_eur(Decimal(6400), "USD", {"CNY": Decimal("0.13")}) is None
