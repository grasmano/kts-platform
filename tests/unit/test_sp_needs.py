"""Confirmed needs without double counting (SP08 (1)-(8), D-18). Every expected value is the
acceptance scenario's hand calculation; the free volume is I_0 - E_rest."""

from datetime import date
from decimal import Decimal

import pytest

from app.modules.supply_planner.domain.needs import (
    Link,
    Need,
    ReserveLine,
    Shipment,
    allocate,
    needs_state,
)

D = Decimal
W5, W8, W10 = date(2027, 2, 1), date(2027, 2, 22), date(2027, 3, 8)
NEED = Need(1, product=7, warehouse=1, week=W10, quantity=D(300))


def reserve(doc: int, row: int, quantity: int, active: bool = True) -> ReserveLine:
    return ReserveLine((doc, row), 7, 1, D(quantity), active)


def ship(doc: int, quantity: int, *bases: int, day: date = date(2027, 1, 20)) -> Shipment:
    return Shipment((doc, 1), 7, day, D(quantity), bases)


def rest(
    basis: str, links: list[Link], reserves: list[ReserveLine], shipments: list[Shipment]
) -> Decimal:
    (state,) = needs_state([NEED], links, reserves, shipments, basis).needs
    return state.rest


def test_1_no_link_counts_in_full_and_a_similar_reserve_is_flagged() -> None:
    (state,) = needs_state([NEED], [], [reserve(10, 1, 300)], [], "available").needs
    assert state.rest == D(300) and state.possible_double_count
    assert rest("physical", [], [reserve(10, 1, 300)], []) == D(300)
    # A reserve of less than half the need is not "similar".
    (small,) = needs_state([NEED], [], [reserve(10, 1, 149)], [], "available").needs
    assert not small.possible_double_count


def test_2_a_linked_reserve() -> None:
    """Physical 500, reserve 300 linked. Available: I_0 = 200, E_rest = 0; physical: I_0 = 500,
    E_rest = 300. Free 200 in both cases."""
    links, reserves = [Link(1, (10, 1), D(300))], [reserve(10, 1, 300)]
    assert D(200) - rest("available", links, reserves, []) == D(200)
    assert D(500) - rest("physical", links, reserves, []) == D(200)


def test_3_a_partial_shipment() -> None:
    """100 shipped (physical 400, reserve 200): shipped 100, reserved 200. Available: I_0 = 200,
    E_rest = 0; physical: I_0 = 400, E_rest = 200. Free 200 in both."""
    links, reserves, shipments = (
        [Link(1, (10, 1), D(300))],
        [reserve(10, 1, 300)],
        [ship(20, 100, 10)],
    )
    (state,) = needs_state([NEED], links, reserves, shipments, "physical").needs
    assert (state.links[0].shipped, state.links[0].reserved) == (D(100), D(200))
    assert D(200) - rest("available", links, reserves, shipments) == D(200)
    assert D(400) - rest("physical", links, reserves, shipments) == D(200)


def test_4_a_full_shipment_is_not_demand_of_h() -> None:
    """All 300 shipped (physical 200, reserve 0): E_rest = 0 for both bases; the sale is one-off."""
    links = [Link(1, (10, 1), D(300))]
    reserves = [reserve(10, 1, 300)]
    shipments = [ship(20, 300, 10)]
    for basis in ("available", "physical"):
        assert rest(basis, links, reserves, shipments) == D(0)
    result = needs_state([NEED], links, reserves, shipments, "physical")
    assert result.one_off == {(20, 1): D(300)}


def test_5_a_reserve_taken_off_without_shipment() -> None:
    links, reserves = [Link(1, (10, 1), D(300))], [reserve(10, 1, 300, active=False)]
    (state,) = needs_state([NEED], links, reserves, [], "available").needs
    assert (state.rest, state.links[0].dropped) == (D(300), D(300))


def test_6_two_linked_lines_of_one_document() -> None:
    """Lines of 150 and 150 in one document, both linked; 100 shipped: 100 extinguished in all,
    not 100 on each. Physical (500 -> 400): free 400 - 200 = 200, not 300. Ambiguous."""
    links = [Link(1, (10, 1), D(150)), Link(1, (10, 2), D(150))]
    reserves = [reserve(10, 1, 150), reserve(10, 2, 150)]
    shipments = [ship(20, 100, 10)]
    (state,) = needs_state([NEED], links, reserves, shipments, "physical").needs
    assert sum(s.shipped for s in state.links) == D(100)
    assert D(400) - state.rest == D(200) and state.ambiguous


def test_7_one_shipping_line_from_two_documents() -> None:
    links = [Link(1, (10, 1), D(150)), Link(1, (11, 1), D(150))]
    reserves = [reserve(10, 1, 150), reserve(11, 1, 150)]
    shipments = [ship(20, 100, 10, 11)]
    (state,) = needs_state([NEED], links, reserves, shipments, "physical").needs
    assert sum(s.shipped for s in state.links) == D(100)
    assert D(400) - state.rest == D(200) and state.ambiguous


def test_8_draft_order_and_manual_allocation() -> None:
    """Needs of weeks 5 and 8, 150 each, linked lines in documents 10 and 11; 100 shipped from
    both: the draft gives it to the week 8 line -> E_rest 150 and 50 (physical). The same again on
    a second run. A manual allocation to the week 5 line replaces the draft: 50 and 150."""
    needs = [Need(5, 7, 1, W5, D(150)), Need(8, 7, 1, W8, D(150))]
    links = [Link(5, (10, 1), D(150)), Link(8, (11, 1), D(150))]
    reserves = [reserve(10, 1, 150), reserve(11, 1, 150)]
    shipments = [ship(20, 100, 10, 11)]
    first = needs_state(needs, links, reserves, shipments, "physical")
    again = needs_state(needs, links, reserves, shipments, "physical")
    assert [s.rest for s in first.needs] == [D(150), D(50)] == [s.rest for s in again.needs]
    assert all(s.ambiguous for s in first.needs)
    manual = needs_state(
        needs, links, reserves, shipments, "physical", {(20, 1): [((10, 1), D(100))]}
    )
    assert [s.rest for s in manual.needs] == [D(50), D(150)]
    assert not any(s.ambiguous for s in manual.needs)


def test_an_unlinked_line_takes_a_shipment_first_and_a_wrong_manual_allocation_is_refused() -> None:
    """Saving: 101 on a line of 150 from a shipment of 100, or a line not of its base documents —
    refused (strict). Calculating such a saved allocation: left out, the draft stands — the
    unlinked line takes the 100, the linked line 0, rest 300 — and the link is marked a conflict."""
    links = [Link(1, (10, 2), D(150))]
    reserves = [reserve(10, 1, 150), reserve(10, 2, 150)]
    shipments = [ship(20, 100, 10)]
    (state,) = needs_state([NEED], links, reserves, shipments, "physical").needs
    assert state.links[0].shipped == D(0)  # the unlinked line took the 100
    assert not state.conflict
    for wrong in ([((10, 1), D(101))], [((99, 1), D(10))]):
        with pytest.raises(ValueError):
            allocate(reserves, shipments, links, {1: W10}, {(20, 1): wrong}, strict=True)
        result = needs_state([NEED], links, reserves, shipments, "physical", {(20, 1): wrong})
        (state,) = result.needs
        assert result.allocations[(20, 1)] == (((10, 1), D(100)),)
        assert (state.links[0].shipped, state.rest) == (D(0), D(300))
        assert (
            state.conflict
            and state.links[0].conflict
            and result.conflicts == {(20, 1): frozenset({(10, 1), (10, 2)})}
        )


def test_a_linked_sale_extinguishes_its_quantity() -> None:
    links = [Link(1, (30, 1), D(120), is_sale=True)]
    result = needs_state([NEED], links, [], [], "available")
    assert result.needs[0].rest == D(180) and result.one_off == {(30, 1): D(120)}
