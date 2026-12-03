"""Findings of the WP6 core review on Astra (docs/reviews/2026-12-02-wp6-core.md). Every expected
value is calculated by hand; 1 March 2027 is a Monday."""

import math
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.modules.supply_planner.domain import calendar as cal
from app.modules.supply_planner.domain import forecast as fc
from app.modules.supply_planner.domain import pipeline
from app.modules.supply_planner.domain.demand import Availability, DemandWeek
from app.modules.supply_planner.domain.needs import (
    Link,
    Need,
    ReserveLine,
    Shipment,
    allocate,
    needs_state,
)
from app.modules.supply_planner.domain.plan import spread_by_months, spread_even
from app.modules.supply_planner.domain.projection import Shortfall, Week, project, risk, unavoidable
from app.modules.supply_planner.domain.quality import case, under_forecast
from app.modules.supply_planner.domain.receipts import OrderLine, place
from app.modules.supply_planner.domain.recommendation import ceil_to, recommend

D = Decimal
FIRST = date(2027, 3, 1)
LOST, DEF = Shortfall.LOST, Shortfall.DEFERRED


# --- needs (D-18) --------------------------------------------------------------------------------


def test_one_shipment_never_extinguishes_two_needs() -> None:
    """Reserve 100 linked to A; its shipment 100 linked directly as a sale to B. The sale is spent
    on B first: B extinguished 100, A 0 — 100 in all, not 200 (physical basis)."""
    a, b = Need(1, 7, 1, FIRST, D(100)), Need(2, 7, 1, FIRST, D(100))
    links = [Link(1, (10, 1), D(100)), Link(2, (20, 1), D(100), is_sale=True)]
    result = needs_state(
        [a, b],
        links,
        [ReserveLine((10, 1), 7, 1, D(100), True)],
        [Shipment((20, 1), 7, FIRST, D(100), (10,))],
        "physical",
    )
    assert [s.rest for s in result.needs] == [D(100), D(0)]


def test_the_one_off_part_is_capped_by_the_link() -> None:
    """A reserve of 300 linked for 50 only; all 300 shipped: 50 is one-off, 250 stays demand."""
    result = needs_state(
        [Need(1, 7, 1, FIRST, D(50))],
        [Link(1, (10, 1), D(50))],
        [ReserveLine((10, 1), 7, 1, D(300), True)],
        [Shipment((20, 1), 7, FIRST, D(300), (10,))],
        "physical",
    )
    assert result.one_off == {(20, 1): D(50)}


def test_a_manual_allocation_is_checked_per_line_and_for_completeness() -> None:
    """Shipment 100, two open linked lines of 60. 50 + 50 on one line exceeds its 60: refused
    when saved; saved before, the calculation leaves it out — the draft 60 on 10/1 and 40 on
    10/2, rest 120 - 100 = 20 — with the conflict marked (review WP6 verify 3). 10 on one line
    leaves 90 unassigned while 110 could take it: the mark stays."""
    need = Need(1, 7, 1, FIRST, D(120))
    links = [Link(1, (10, 1), D(60)), Link(1, (10, 2), D(60))]
    reserves = [ReserveLine((10, 1), 7, 1, D(60), True), ReserveLine((10, 2), 7, 1, D(60), True)]
    shipments = [Shipment((20, 1), 7, FIRST, D(100), (10,))]
    over = {(20, 1): [((10, 1), D(50)), ((10, 1), D(50))]}
    with pytest.raises(ValueError):
        allocate(reserves, shipments, links, {1: FIRST}, over, strict=True)
    left_out = needs_state([need], links, reserves, shipments, "physical", over)
    assert left_out.allocations[(20, 1)] == (((10, 1), D(60)), ((10, 2), D(40)))
    assert left_out.needs[0].rest == D(20) and left_out.needs[0].conflict
    partial = needs_state(
        [need], links, reserves, shipments, "physical", {(20, 1): [((10, 1), D(10))]}
    )
    assert partial.needs[0].ambiguous
    full = needs_state(
        [need],
        links,
        reserves,
        shipments,
        "physical",
        {(20, 1): [((10, 1), D(60)), ((10, 2), D(40))]},
    )
    assert not full.needs[0].ambiguous and full.needs[0].rest == D(20)


@pytest.mark.parametrize(
    ("line", "similar"),
    [(80, True), (120, True), (79, False), (121, False), (10000, False)],
)
def test_similar_reserve_within_the_tolerance_both_ways(line: int, similar: bool) -> None:
    """Need 100, tolerance 20 %: 80 … 120 is similar, 79 and 121 are not, nor 10 000."""
    result = needs_state(
        [Need(1, 7, 1, FIRST, D(100))],
        [],
        [ReserveLine((10, 1), 7, 1, D(line), True)],
        [],
        "physical",
        None,
        D("0.2"),
    )
    assert result.needs[0].possible_double_count is similar


# --- projection, forecast, recommendation, plan, receipts -----------------------------------------


def test_the_largest_shortage_is_of_one_week_and_the_unavoidable_weeks_are_real() -> None:
    """F lost, stock 0, demand 10 and 10: the largest shortage of one week is 10, 20 lost in all.
    30 lost in week 0, nothing in weeks 1-3, a_min = 4: unavoidable 30 in week 0 only."""
    two = [Week(D(0), D(0), D(10), D(0)), Week(D(0), D(0), D(10), D(0))]
    found = risk(two, project(D(0), two, DEF, LOST), None)
    assert (found.largest_shortage, found.lost) == (D(10), D(20))
    quiet = [Week(D(0), D(0), D(30), D(0))] + [Week(D(0), D(0), D(0), D(0))] * 3
    deficit = unavoidable(project(D(0), quiet, DEF, LOST), 4, None)
    assert (deficit.quantity, deficit.first_week, deficit.last_week) == (D(30), 0, 0)


def test_no_plan_keeps_w_1_even_with_a_manual_w() -> None:
    history = [
        DemandWeek(FIRST - timedelta(weeks=i), D(20), D(0), Availability.AVAILABLE)
        for i in range(1, 5)
    ]
    result = fc.forecast(fc.Inputs(history, None, FIRST, 2, 4, 26, manual_w=D("0.25")))
    assert (result.w, result.w_source, result.weeks[0].forecast) == (D(1), "no_plan", D(20))


def test_fractional_growth_against_an_independent_calculation() -> None:
    """1.1^(5/52) by floating point: the Decimal power must agree to 1e-12."""
    assert abs(float(fc.growth_factor(D(10), 5)) - math.exp(math.log(1.1) * 5 / 52)) < 1e-12
    assert fc.growth_factor(D(10), 52) == D("1.1")


def test_rounding_up_is_up_whatever_the_precision() -> None:
    assert ceil_to(D("3.000000000000000000000000001"), D(3)) == D(6)
    assert ceil_to(D(6), D(3)) == D(6) and ceil_to(D("0.5"), D(24)) == D(24)


def test_missing_moq_is_named_even_without_an_order() -> None:
    result = recommend(
        D(100), [D(90), D(80)], [D(0)] * 2, [D(10)] * 2, [D(0)] * 2, 0, 2, None, None
    )
    assert (result.quantity, result.incomplete) == (D(0), ("no_moq", "no_multiple"))


def test_rounding_never_makes_a_week_negative_and_empty_months_stay_empty() -> None:
    tiny = spread_even(D("0.000026"), FIRST)
    assert sum(tiny.values()) == D("0.000026") and min(tiny.values()) >= 0
    shares = [D(0), D(0), D(1)] + [D(0)] * 9  # March only
    march = spread_by_months(D("0.000013"), FIRST, shares)
    assert all(q == 0 for w, q in march.items() if (w + timedelta(days=3)).month != 3)
    assert sum(march.values()) == D("0.000013") and min(march.values()) >= 0


def test_an_eta_passed_earlier_in_the_same_week() -> None:
    """Run on Friday 5 March, ETA Tuesday 2 March: week 0, flagged passed."""
    (found,) = place(
        [OrderLine((1, 1), 7, D(10), date(2027, 3, 2))], [], [], FIRST, 4, date(2027, 3, 5)
    )
    assert (found.week, found.eta_passed) == (0, True)


# --- pipeline ------------------------------------------------------------------------------------


def inputs(**changes: object) -> pipeline.PairInputs:
    history = [
        DemandWeek(FIRST - timedelta(weeks=i), D(10), D(0), Availability.AVAILABLE)
        for i in range(1, 9)
    ]
    values: dict[str, object] = {
        "product_id": 1,
        "warehouse_id": 1,
        "as_of": FIRST,
        "first_week": FIRST,
        "horizon": 8,
        "physical": D(100),
        "reserved": D(0),
        "stock_basis": "available",
        "rule_need": "deferred",
        "rule_forecast": "deferred",
        "forecast": fc.Inputs(history, None, FIRST, 8, 8, 26),
        "needs": [],
        "links": [],
        "reserve_lines": [],
        "shipments": [],
        "manual_allocations": {},
        "incoming": [],
        "reserve_kind": "units",
        "reserve_value": D(0),
        "moq": D(1),
        "multiple": D(1),
        "phase_out": False,
        "window": 2,
        "lead": cal.LeadTime(0, 0, 0, 7, 0, 0, 0),
        "calendar": cal.FactoryCalendar(frozenset({1, 2, 3, 4, 5})),
        "lead_missing": (),
        "route_id": None,
        "own_price": None,
        "erply_price": None,
        "eur_rates": {},
        "rates": [],
        "container_type_id": None,
        "container_volume": None,
        "package_volume": D("0.1"),
    }
    values.update(changes)
    return pipeline.PairInputs(**values)  # type: ignore[arg-type]


def test_no_stock_read_gives_no_order_and_no_risk() -> None:
    result = pipeline.compute(inputs(physical=None))
    assert (result.opening, result.quantity, result.order_week, result.risk_week) == (
        None,
        D(0),
        None,
        None,
    )
    assert "no_stock" in result.incomplete


def test_rules_are_marked_only_when_engaged() -> None:
    """Stock 100 covers 8 weeks of 10: no shortage, no need — no Q-32 rule; no package — named."""
    calm = pipeline.compute(inputs(package_volume=None))
    assert not {"q32_e", "q32_f", "q32_order"} & set(calm.rules_used)
    assert "no_package" in calm.incomplete
    short = pipeline.compute(inputs(physical=D(5)))
    assert "q32_f" in short.rules_used and "q32_e" not in short.rules_used


def test_an_erply_price_marks_its_currency_rule() -> None:
    result = pipeline.compute(inputs(physical=D(0), erply_price=(D(50), "EUR")))
    assert result.quantity > 0 and "erply_price_currency" in result.rules_used


def test_an_overdue_deferred_need_is_carried_into_week_0() -> None:
    """A need of 100 for last week, not extinguished, rule "deferred": E of week 0 is 100."""
    need = [Need(9, 1, 1, FIRST - timedelta(weeks=1), D(100))]
    carried = pipeline.compute(inputs(needs=need))
    assert carried.weeks[0].need == D(100) and "overdue_need" in carried.flags
    dropped = pipeline.compute(inputs(needs=need, rule_need="lost"))
    assert dropped.weeks[0].need == D(0) and "q32_e" in dropped.rules_used


def test_equal_quantities_have_one_canonical_text() -> None:
    assert pipeline.digest({"q": D("1.50")}) == pipeline.digest({"q": D("1.5")})
    assert pipeline.digest({"q": D("-0")}) == pipeline.digest({"q": D("0.000")})
    assert pipeline.digest({"q": D("1.5")}) != pipeline.digest({"q": D("1.6")})


# --- quality (D-50) ------------------------------------------------------------------------------


def weekly(before: list[int], after: list[int], reference: date = FIRST) -> list[DemandWeek]:
    start = reference - timedelta(weeks=len(before))
    return [
        DemandWeek(start + timedelta(weeks=i), D(q), D(0), Availability.AVAILABLE)
        for i, q in enumerate(before + after)
    ]


def test_the_lead_time_is_not_cut_to_26_weeks() -> None:
    """Lead time 30 weeks; 10 a week before, the actual demand of weeks 27-30 is 50 each:
    forecast 300 < actual 26 x 10 + 4 x 50 = 460."""
    found = case("k", "g", weekly([10] * 13, [10] * 26 + [50] * 4), FIRST, 13, 30)
    assert found is not None and (found.lead_forecast, found.lead_actual) == (D(300), D(460))
    short = case("k", "g", weekly([10] * 13, [10] * 26), FIRST, 13, 30)
    assert short is not None and short.lead_forecast is None
    assert under_forecast([short]).cases == 0


def test_n_weeks_count_from_the_start_of_the_history() -> None:
    """52 weeks asked for, but the product first sold 1 week before the reference: no case."""
    assert case("k", "g", weekly([0] * 51 + [10], [10] * 26), FIRST, 52, 8) is None
