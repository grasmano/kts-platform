"""Incoming goods by week (B06, SUP-09, Q-05, Q-06). Expected values by hand; the horizon starts
on Monday 1 March 2027."""

from datetime import date
from decimal import Decimal

from app.modules.supply_planner.domain.receipts import (
    OrderLine,
    ReceivingLine,
    by_week,
    open_quantities,
    place,
)

D = Decimal
FIRST = date(2027, 3, 1)


def test_b06_a_partial_delivery_leaves_the_rest_open() -> None:
    """Ordered 100 on line 1 (ETA 10 March) and 50 on line 2 (ETA 24 March); a waybill based on
    the order brought 120: line 1 is closed, line 2 has 30 open."""
    orders = [
        OrderLine((500, 1), 7, D(100), date(2027, 3, 10)),
        OrderLine((500, 2), 7, D(50), date(2027, 3, 24)),
    ]
    receipts = [ReceivingLine((600, 1), 7, D(120), (500,))]
    assert open_quantities(orders, receipts) == {(500, 1): D(0), (500, 2): D(30)}
    placed = place(orders, receipts, [], FIRST, 8)
    assert [(i.ref, i.week, i.quantity) for i in placed] == [((500, 2), 3, D(30))]


def test_a_receipt_of_another_product_or_order_does_not_count() -> None:
    orders = [OrderLine((500, 1), 7, D(100), date(2027, 3, 10))]
    receipts = [
        ReceivingLine((600, 1), 8, D(100), (500,)),  # another product
        ReceivingLine((601, 1), 7, D(100), (499,)),  # another order
    ]
    assert open_quantities(orders, receipts) == {(500, 1): D(100)}


def test_passed_and_missing_etas_and_manual_inbounds() -> None:
    orders = [
        OrderLine((500, 1), 7, D(40), date(2027, 2, 20)),  # ETA passed: week 0, flagged
        OrderLine((501, 1), 7, D(15), None),  # no ETA: not placed
        OrderLine((502, 1), 7, D(9), date(2028, 6, 1)),  # beyond the horizon
    ]
    placed = place(orders, [], [(date(2027, 3, 17), D(25))], FIRST, 8)
    assert [(i.ref, i.week, i.quantity, i.eta_passed, i.source) for i in placed] == [
        ((500, 1), 0, D(40), True, "po"),
        ((501, 1), None, D(15), False, "po"),
        (None, 2, D(25), False, "manual"),
    ]
    assert by_week(placed, 4) == [D(40), D(0), D(25), D(0)]
