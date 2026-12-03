"""The freight of an order (WP7 slice 4; ORD-08, D-68, O11, T23). Expected values by hand."""

from datetime import date
from decimal import Decimal

from app.modules.supply_planner.domain.freight import Rate, freight_share, order_freight

D = Decimal
ROUTE, FORTY = 1, 2
WINTER = Rate(ROUTE, FORTY, date(2027, 1, 1), date(2027, 3, 31), D(3000), "EUR")
SPRING = Rate(ROUTE, FORTY, date(2027, 4, 1), None, D(3600), "EUR")


def test_o11_two_containers_spread_over_the_lines_by_volume() -> None:
    """O11: two 40' at 3 000 EUR on the shipment day — 6 000 EUR; the lines take 40 and 20 m³ —
    4 000 and 2 000 EUR."""
    found = order_freight(
        [WINTER, SPRING], ROUTE, FORTY, date(2027, 3, 10), 2, {7: D(40), 8: D(20)}
    )
    assert (found.total, found.currency, found.missing) == (D(6000), "EUR", ())
    assert found.per_line == {7: D(4000), 8: D(2000)}


def test_t23_the_rate_of_the_shipment_day() -> None:
    """T23: the same order shipped on 1 April takes the spring rate: 2 x 3 600 = 7 200."""
    found = order_freight([WINTER, SPRING], ROUTE, FORTY, date(2027, 4, 1), 2, {7: D(40)})
    assert found.total == D(7200) and found.rate == SPRING


def test_no_rate_no_volume_or_no_inputs_is_no_data() -> None:
    assert order_freight([WINTER], ROUTE, FORTY, date(2026, 12, 1), 1, {7: D(1)}).missing == (
        "no_rate",
    )
    unknown = order_freight([WINTER], ROUTE, FORTY, date(2027, 2, 1), 1, {7: D(1), 8: None})
    assert unknown.missing == ("no_volume",) and unknown.total == D(3000) and not unknown.per_line
    assert order_freight([WINTER], None, None, None, 1, {}).missing == (
        "no_date",
        "no_route",
        "no_container",
    )


def test_the_share_of_freight_in_the_cost() -> None:
    """Goods 14 000, freight 6 000: 6 000 / 20 000 = 30 %."""
    assert freight_share(D(14000), D(6000)) == D(30)
    assert freight_share(None, D(1)) is None and freight_share(D(0), D(0)) is None
