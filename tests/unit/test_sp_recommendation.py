"""Quantity by the weekly trajectory (SP13 (1)-(4), (6), (6a), B10, SP07, D-52). Every expected
value is the acceptance scenario's hand calculation; weeks are indexes from 0."""

from decimal import Decimal

from app.modules.supply_planner.domain.projection import Shortfall, Week, project
from app.modules.supply_planner.domain.recommendation import Recommendation, recommend

D = Decimal
DEF, LOST = Shortfall.DEFERRED, Shortfall.LOST


def run(
    forecast: list[int],
    receipts: dict[int, int] | None = None,
    needs: dict[int, int] | None = None,
    *,
    opening: int = 0,
    a_min: int | None = 0,
    window: int = 2,
    moq: int | None = 1,
    multiple: int | None = 1,
    rules: tuple[Shortfall, Shortfall] = (DEF, DEF),
    reserve: int | None = 0,
) -> Recommendation:
    weeks = [
        Week(D((receipts or {}).get(t, 0)), D((needs or {}).get(t, 0)), D(f), D(0))
        for t, f in enumerate(forecast)
    ]
    balances = project(D(opening), weeks, *rules)
    return recommend(
        D(opening),
        [b.balance for b in balances],
        [w.receipt for w in weeks],
        [w.need + w.forecast for w in weeks],
        None if reserve is None else [D(reserve)] * len(weeks),
        a_min,
        window,
        None if moq is None else D(moq),
        None if multiple is None else D(multiple),
    )


def test_sp13_1_a_later_receipt_in_the_window_lowers_the_quantity() -> None:
    """Stock 0, demand 30 + 30, 30 arriving at the start of week 1: 30, not 60."""
    result = run([30, 30], {1: 30})
    assert (result.order_week, result.quantity) == (0, D(30))


def test_sp13_2_a_three_week_window() -> None:
    """Demand 30 x 3, 60 arriving in week 2: J' = -30, -60, -30 -> 60, not 90."""
    result = run([30, 30, 30], {2: 60}, window=3)
    assert result.quantity == D(60)


def test_sp13_3_b10_moq_then_multiple_with_the_surplus_shown() -> None:
    result = run([30, 30], {1: 30}, moq=100, multiple=24)
    assert (result.needed, result.quantity, result.surplus) == (D(30), D(120), D(90))
    codes = [s.code for s in result.steps]
    assert codes[-3:] == ["moq", "multiple", "surplus"]


def test_sp13_4_the_review_example() -> None:
    """Stock 0 until a_min = 1: 30 lost or deferred, 10 more needed in week 1. Lost: order 10;
    deferred: order 40."""
    lost = run([30, 10], a_min=1, window=1, rules=(DEF, LOST))
    deferred = run([30, 10], a_min=1, window=1, rules=(DEF, DEF))
    assert (lost.order_week, lost.quantity) == (1, D(10))
    assert (deferred.order_week, deferred.quantity) == (1, D(40))


def test_sp13_6_e_lost_f_deferred() -> None:
    """E = 20 lost and F = 30 deferred before arrival, 10 more in week 1: order 40, not 60."""
    result = run([30, 10], needs={0: 20}, a_min=1, window=1, rules=(LOST, DEF))
    assert result.quantity == D(40)


def test_sp13_6a_an_empty_window_after_the_loss() -> None:
    """30 lost in week 0, a_min = 1, nothing needed in weeks 1-2, 10 in week 3: order week 3,
    10 to order."""
    result = run([30, 0, 0, 10], a_min=1, window=1, rules=(LOST, LOST))
    assert (result.order_week, result.quantity) == (3, D(10))


def test_no_order_when_stock_covers_the_horizon() -> None:
    result = run([10, 10], opening=50)
    assert (result.order_week, result.quantity, result.steps[-1].code) == (None, D(0), "no_order")


def test_sp07_missing_inputs_are_named_not_substituted() -> None:
    no_moq = run([30, 30], {1: 30}, moq=None, multiple=None)
    assert (no_moq.quantity, no_moq.incomplete) == (D(30), ("no_moq", "no_multiple"))
    no_lead = run([30], a_min=None)
    assert (no_lead.order_week, no_lead.quantity, no_lead.incomplete) == (
        None,
        D(0),
        ("no_lead_time",),
    )
    no_reserve = run([30, 30], {1: 30}, reserve=None)
    assert no_reserve.quantity == D(30) and no_reserve.incomplete == ("no_reserve",)


def test_a_reserve_raises_the_order() -> None:
    """Reserve 20: J' = 0 - 10 = -10 in week 0 -> 30 needed to stay at 20; week 1: -20 -> 40."""
    result = run([10, 10], reserve=20)
    assert (result.order_week, result.quantity) == (0, D(40))
