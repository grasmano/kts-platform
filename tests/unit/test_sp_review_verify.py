"""Findings of the WP6 verify review on Astra (docs/reviews/2026-12-02-wp6-verify.md), the
calculation core. Every expected value is calculated by hand; 1 March 2027 is a Monday."""

from datetime import timedelta
from decimal import Decimal

from app.modules.supply_planner.domain import pipeline
from app.modules.supply_planner.domain.needs import (
    Link,
    Need,
    ReserveLine,
    Shipment,
    allocate,
    needs_state,
)
from app.modules.supply_planner.domain.recommendation import ceil_to
from tests.unit.test_sp_review_core import FIRST, inputs

D = Decimal


def test_a_reserve_shipped_in_full_holds_nothing_on_either_basis() -> None:
    """Reserve A of 100 linked to need A; its shipment of 100 is linked directly as a sale to
    need B. Physically the shipment took all 100 of A: nothing is open on A. The sale is spent
    on B: A gets no shipped credit either. Available basis: A extinguished 0 (shipped 0 +
    reserved 0), B 100 — 100 in all, not 200; physical basis the same."""
    a, b = Need(1, 7, 1, FIRST, D(100)), Need(2, 7, 1, FIRST, D(100))
    links = [Link(1, (10, 1), D(100)), Link(2, (20, 1), D(100), is_sale=True)]
    for basis in ("available", "physical"):
        result = needs_state(
            [a, b],
            links,
            [ReserveLine((10, 1), 7, 1, D(100), True)],
            [Shipment((20, 1), 7, FIRST, D(100), (10,))],
            basis,
        )
        assert [s.rest for s in result.needs] == [D(100), D(0)], basis
        assert result.needs[0].links[0].reserved == D(0), basis


def test_a_manual_part_on_one_line_must_cover_the_shipment() -> None:
    """One open line of 60, shipment 50, by hand 10 on it: 40 left unassigned while the line has
    room — the allocation is incomplete, the mark stays. 50 on it: complete, no mark."""
    need = Need(1, 7, 1, FIRST, D(60))
    links = [Link(1, (10, 1), D(60))]
    reserves = [ReserveLine((10, 1), 7, 1, D(60), True)]
    shipments = [Shipment((20, 1), 7, FIRST, D(50), (10,))]
    partial = needs_state(
        [need], links, reserves, shipments, "physical", {(20, 1): [((10, 1), D(10))]}
    )
    assert partial.needs[0].ambiguous
    full = needs_state(
        [need], links, reserves, shipments, "physical", {(20, 1): [((10, 1), D(50))]}
    )
    assert not full.needs[0].ambiguous and full.needs[0].rest == D(10)


def test_a_shipment_of_nothing_is_never_ambiguous() -> None:
    """A shipping line of 0 based on two open reserving lines: nothing to allocate, no mark."""
    result = needs_state(
        [Need(1, 7, 1, FIRST, D(60))],
        [Link(1, (10, 1), D(60))],
        [ReserveLine((10, 1), 7, 1, D(60), True), ReserveLine((10, 2), 7, 1, D(60), True)],
        [Shipment((20, 1), 7, FIRST, D(0), (10,))],
        "physical",
    )
    assert not result.needs[0].ambiguous


def test_a_reserve_shipped_in_full_is_not_similar() -> None:
    """Need 100 without a link; an unlinked reserve of 100 shipped in full holds 0. Tolerance
    100 %: |0 - 100| <= 100 would match, but an empty reserve is no double count."""
    result = needs_state(
        [Need(1, 7, 1, FIRST, D(100))],
        [],
        [ReserveLine((10, 1), 7, 1, D(100), True)],
        [Shipment((20, 1), 7, FIRST, D(100), (10,))],
        "available",
        similar_tolerance=D(1),
    )
    assert not result.needs[0].possible_double_count


def test_no_stock_shows_no_weekly_balance_and_engages_no_shortfall_rule() -> None:
    """Stock never read, forecast 10 a week: the forecast stays, balance and losses are unknown,
    no Q-32 rule is used."""
    for rule in ("deferred", "lost"):
        result = pipeline.compute(inputs(physical=None, rule_forecast=rule))
        assert result.weeks[0].forecast == D(10)
        assert (result.weeks[0].balance, result.weeks[0].lost) == (None, None)
        assert not {"q32_e", "q32_f", "q32_order"} & set(result.rules_used)


def test_missing_moq_and_multiple_are_named_without_stock_or_when_phased_out() -> None:
    for changes in ({"physical": None}, {"phase_out": True}):
        result = pipeline.compute(inputs(moq=None, multiple=None, **changes))
        assert {"no_moq", "no_multiple"} <= set(result.incomplete), changes
        assert "incomplete" in result.flags


def test_rounding_to_a_tiny_multiple_of_a_huge_value_ends_exactly() -> None:
    """1E23 is a multiple of 0.000001 already: 1E23 (it never ended). 150 to 24: 7 x 24 = 168."""
    assert ceil_to(D("1E23"), D("0.000001")) == D("1E23")
    above = D("100000000000000000000000.0000001")  # exact literals: no context rounding
    assert ceil_to(above, D("0.000001")) == D("100000000000000000000000.000001")
    assert ceil_to(D(150), D(24)) == D(168)


def test_a_manual_part_on_a_reserve_shipped_in_full_is_refused() -> None:
    """One line of 60; the first shipment of 60 took all of it; a manual part of 10 of the second
    shipment on that line cannot be applied: refused when saved (strict), not ignored. Saved
    before (review WP6 verify 3): the calculation leaves it out — the line got 60, rest 0 — and
    marks the conflict instead of failing."""
    import pytest

    links = [Link(1, (10, 1), D(60))]
    reserves = [ReserveLine((10, 1), 7, 1, D(60), True)]
    shipments = [
        Shipment((20, 1), 7, FIRST, D(60), (10,)),
        Shipment((21, 1), 7, FIRST, D(10), (10,)),
    ]
    manual = {(21, 1): [((10, 1), D(10))]}
    with pytest.raises(ValueError):
        allocate(reserves, shipments, links, {1: FIRST}, manual, strict=True)
    with pytest.raises(ValueError):  # strict for the shipment being saved only
        allocate(reserves, shipments, links, {1: FIRST}, manual, strict={(21, 1)})
    result = needs_state(
        [Need(1, 7, 1, FIRST, D(60))], links, reserves, shipments, "physical", manual
    )
    (state,) = result.needs
    assert (state.links[0].shipped, state.rest) == (D(60), D(0))
    assert state.conflict and result.conflicts == {(21, 1): frozenset({(10, 1)})}


def test_a_conflict_elsewhere_never_stops_checking_another_shipment() -> None:
    """Lines A 10/1 and B 11/1 of 60; shipment 20/1 of 60 on order 10 takes A in full; the saved
    10 of 21/1 on A is now impossible. Checking 22/1 (40 on order 11) by hand, 40 on B, strict for
    22/1 only: accepted — B has 60 open; 21/1 stays a conflict, not a refusal."""
    reserves = [ReserveLine((10, 1), 7, 1, D(60), True), ReserveLine((11, 1), 7, 1, D(60), True)]
    shipments = [
        Shipment((20, 1), 7, FIRST, D(60), (10,)),
        Shipment((21, 1), 7, FIRST, D(10), (10,)),
        Shipment((22, 1), 7, FIRST, D(40), (11,)),
    ]
    manual = {(21, 1): [((10, 1), D(10))], (22, 1): [((11, 1), D(40))]}
    done = allocate(reserves, shipments, [], {}, manual, strict={(22, 1)})
    assert done.allocations[(22, 1)] == (((11, 1), D(40)),)
    assert done.conflicts == {(21, 1): frozenset({(10, 1)})}


def test_an_overdue_need_with_unknown_stock_engages_no_rule() -> None:
    """A need of 100 for last week, stock never read: marked overdue, Q-32-E not used, nothing
    carried into week 0 — whatever the rule."""
    need = [Need(9, 1, 1, FIRST - timedelta(weeks=1), D(100))]
    for rule in ("deferred", "lost"):
        result = pipeline.compute(inputs(physical=None, needs=need, rule_need=rule))
        assert "overdue_need" in result.flags and "q32_e" not in result.rules_used
        assert result.weeks[0].need == D(0)


def test_the_algorithm_version_names_the_changed_results() -> None:
    assert pipeline.ALGORITHM == "wp6-4"


def test_a_conflict_touches_a_line_named_in_it_but_no_longer_a_base() -> None:
    """Lines A 10/1 and B 11/1 of 60; shipment 31/1 of 10 is now based on order 11 only, its saved
    10 is on A. A is no longer a candidate: left out, the draft gives 10 to B. The conflict
    touches B (its base) and A (named): a need linked to A is marked — the card of A finds the
    shipment by A (review WP6 verify 4)."""
    links = [Link(1, (10, 1), D(60))]
    reserves = [ReserveLine((10, 1), 7, 1, D(60), True), ReserveLine((11, 1), 7, 1, D(60), True)]
    shipments = [Shipment((31, 1), 7, FIRST, D(10), (11,))]
    result = needs_state(
        [Need(1, 7, 1, FIRST, D(60))],
        links,
        reserves,
        shipments,
        "physical",
        {(31, 1): [((10, 1), D(10))]},
    )
    assert result.allocations[(31, 1)] == (((11, 1), D(10)),)
    assert result.conflicts == {(31, 1): frozenset({(10, 1), (11, 1)})}
    assert result.needs[0].conflict and result.needs[0].rest == D(60)
