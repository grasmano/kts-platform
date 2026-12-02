"""Weekly balance, risk and the unavoidable deficit (SP04, SP13 (4)-(7), B04, D-52, Q-32). Every
expected value is the acceptance scenario's hand calculation; weeks are indexes from 0."""

from decimal import Decimal

from app.modules.supply_planner.domain.projection import (
    Shortfall,
    Week,
    project,
    reserve_series,
    risk,
    unavoidable,
)

D = Decimal
DEF, LOST = Shortfall.DEFERRED, Shortfall.LOST


def weeks(
    forecast: list[int], receipts: dict[int, int] | None = None, needs: dict[int, int] | None = None
) -> list[Week]:
    return [
        Week(D((receipts or {}).get(t, 0)), D((needs or {}).get(t, 0)), D(f), D(0))
        for t, f in enumerate(forecast)
    ]


def test_sp04_shortage_in_week_6_and_the_week_7_receipt_is_late() -> None:
    """Stock 50, demand 10 a week: weeks 1-5 (indexes 0-4) use it up, the 6th (index 5) is short
    by 10; the receipt of 100 in the 7th week (index 6) is late."""
    plan = weeks([10] * 10, receipts={6: 100})
    balances = project(D(50), plan, DEF, DEF)
    found = risk(plan, balances, None)
    assert found.first_shortage == 5 and found.cover_weeks == 5
    assert found.late_receipts == (6,)
    assert balances[5].balance == D(-10) and balances[6].balance == D(80)


def test_b04_a_product_with_zero_stock_is_at_risk_from_the_first_week() -> None:
    plan = weeks([5, 5])
    found = risk(plan, project(D(0), plan, LOST, LOST), None)
    assert (found.first_shortage, found.lost, found.cover_weeks) == (0, D(10), 0)


def test_sp13_4_the_review_example_both_rules_of_f() -> None:
    """Reserve 0, stock 0 until the earliest arrival (week 1): 30 of regular demand are lost or
    deferred; either way the unavoidable deficit is 30."""
    plan = weeks([30, 10])
    for rule in (LOST, DEF):
        balances = project(D(0), plan, DEF, rule)
        deficit = unavoidable(balances, 1, risk(plan, balances, [D(0), D(0)]).week)
        assert (deficit.quantity, deficit.first_week, deficit.last_week) == (D(30), 0, 0)
        assert deficit.missed_deadline
    lost = project(D(0), plan, DEF, LOST)
    assert (lost[0].lost, lost[0].balance) == (D(30), D(0))
    deferred = project(D(0), plan, DEF, DEF)
    assert (deferred[0].deferred_forecast, deferred[0].balance) == (D(30), D(-30))


def test_sp13_5_only_weeks_before_a_min_count() -> None:
    """A shortage only in the last week before a_min (week 1, a_min = 2) is unavoidable; one in
    week a_min itself is not."""
    plan = weeks([0, 5, 7])
    balances = project(D(0), plan, LOST, LOST)
    deficit = unavoidable(balances, 2, None)
    assert (deficit.quantity, deficit.first_week, deficit.last_week) == (D(5), 1, 1)
    assert unavoidable(balances, 1, None).quantity == D(0)


def test_sp13_6_rules_of_e_and_f_are_independent() -> None:
    """E deferred, F lost: E's shortfall is carried, F's is not. E lost, F deferred: with nothing
    in stock E = 20 and F = 30 go unserved before arrival -> unavoidable 20 + 30 = 50. Stock first
    serves E: 25 in stock, E = 20, F = 30 -> F is short by 25."""
    plan = weeks([30, 0], needs={0: 20})
    e_deferred = project(D(0), plan, DEF, LOST)
    assert (e_deferred[0].deferred_need, e_deferred[0].lost) == (D(20), D(30))
    e_lost = project(D(0), plan, LOST, DEF)
    assert (e_lost[0].lost, e_lost[0].deferred_forecast) == (D(20), D(30))
    assert unavoidable(e_lost, 1, None).quantity == D(50)
    first_e = project(D(25), plan, LOST, LOST)
    assert first_e[0].lost == D(25)  # all of E served, 25 of F lost


def test_sp13_6a_an_empty_window_after_an_unavoidable_loss() -> None:
    plan = weeks([30, 0, 0, 10])
    balances = project(D(0), plan, LOST, LOST)
    deficit = unavoidable(balances, 1, None)
    assert (deficit.quantity, deficit.first_week, deficit.last_week) == (D(30), 0, 0)
    assert [b.balance for b in balances] == [D(0), D(0), D(0), D(0)]
    assert balances[3].lost == D(10)


def test_sp13_7_both_deferred_is_the_simple_recurrence() -> None:
    forecast = [12, 0, 40, 7, 25, 3, 18]
    receipts = {1: 30, 4: 50}
    needs = {2: 15, 5: 9}
    plan = weeks(forecast, receipts, needs)
    balances = project(D(-8), plan, DEF, DEF)
    expected = D(-8)
    for t, week in enumerate(plan):
        expected = expected + week.receipt - week.need - week.forecast
        assert balances[t].balance == expected


def test_negative_opening_stock_is_served_first() -> None:
    """Reserved above physical by 8: the first 8 received go to the backlog before any demand."""
    plan = weeks([5], receipts={0: 10})
    (only,) = project(D(-8), plan, LOST, LOST)
    assert (only.backlog, only.lost, only.stock) == (D(0), D(3), D(0))


def test_reserve_in_units_or_weeks_of_cover() -> None:
    demand = [D(10), D(20), D(30), D(40)]
    assert reserve_series("units", D(15), demand) == [D(15)] * 4
    # 1.5 weeks of cover: the next week plus half of the one after.
    assert reserve_series("weeks", D("1.5"), demand) == [D(35), D(50), D(40), D(0)]
    assert reserve_series(None, None, demand) is None


def test_below_reserve_comes_before_the_shortage() -> None:
    plan = weeks([10, 10, 10])
    balances = project(D(25), plan, DEF, DEF)
    found = risk(plan, balances, [D(10)] * 3)
    assert (found.below_reserve, found.first_shortage) == (1, 2)
