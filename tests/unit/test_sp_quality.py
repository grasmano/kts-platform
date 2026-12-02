"""Forecast quality check (SUP-16, D-50, FQ01). Expected values by hand; 4 January 2027 is a
Monday and the reference week."""

from datetime import date, timedelta
from decimal import Decimal

from app.modules.supply_planner.domain.demand import Availability, DemandWeek
from app.modules.supply_planner.domain.quality import case, metrics, under_forecast

D = Decimal
REF = date(2027, 1, 4)
A, UNKNOWN = Availability.AVAILABLE, Availability.UNKNOWN


def weeks(before: list[int], after: list[int], availability: Availability = A) -> list[DemandWeek]:
    start = REF - timedelta(weeks=len(before))
    return [
        DemandWeek(start + timedelta(weeks=i), D(q), D(0), availability)
        for i, q in enumerate(before + after)
    ]


def test_a_case_compares_the_base_forecast_with_what_followed() -> None:
    """History 10 a week for 13 weeks -> H = 10; after r, 12 a week: Σ F over 4 weeks = 40, Σ A =
    48; WAPE 8/48, bias -8/48; the naive mean is also 10. Lead time 8 weeks: F 80 < A 96."""
    found = case("SKU-1 x Main", "Maker", weeks([10] * 13, [12] * 26), REF, 13, 8)
    assert found is not None
    assert (found.forecast[4], found.actual[4], found.naive[4]) == (D(40), D(48), D(40))
    m = metrics([found], 4)
    assert (m.wape, m.bias) == (D(8) / 48, D(-8) / 48)
    u = under_forecast([found])
    assert (u.share, u.units, u.percent) == (D(1), D(16), D(16) / 96)


def test_no_leak_of_the_future() -> None:
    """A huge week after the reference date changes the actuals, never the forecast."""
    calm = case("k", "g", weeks([10] * 13, [12] * 26), REF, 13, 8)
    spiky = case("k", "g", weeks([10] * 13, [5000] + [12] * 25), REF, 13, 8)
    assert calm is not None and spiky is not None
    assert calm.forecast == spiky.forecast and calm.actual != spiky.actual


def test_too_little_history_or_future_is_no_case() -> None:
    assert case("k", "g", weeks([10] * 12, [12] * 26), REF, 13, 8) is None
    assert case("k", "g", weeks([10] * 13, [12] * 25), REF, 13, 8) is None
    # Never sold before the reference date: no base forecast to check.
    assert case("k", "g", weeks([0] * 13, [12] * 26), REF, 13, 8) is None


def test_unknown_availability_with_zero_sales_is_marked() -> None:
    marked = case("k", "g", weeks([10] * 12 + [0], [12] * 26, UNKNOWN), REF, 13, 8)
    assert marked is not None and marked.unknown_availability
    clean = case("k", "g", weeks([10] * 13, [12] * 26, UNKNOWN), REF, 13, 8)
    assert clean is not None and not clean.unknown_availability
