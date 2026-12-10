"""Readiness of an order for approval (WP7 slice 5; ORD-04, D-49, D-61, O10): every reason of a
line, the reasons of the order, and what ready means."""

from dataclasses import replace

from app.modules.supply_planner.domain.approval import (
    LineFacts,
    Readiness,
    line_reasons,
    readiness,
)

READY = LineFacts(
    product=1,
    has_result=True,
    flags=frozenset({"risk", "assumption"}),
    assumptions=(),
    has_lead_time=True,
    has_calendar=True,
    has_moq=True,
    has_multiple=True,
    has_package=True,
    stale=False,
)


def test_a_line_with_everything_known_is_ready() -> None:
    """ "risk" or the flag "assumption" alone does not block: only the rules still assumptions
    do, and here none is (a rule set by hand since the run)."""
    assert line_reasons(READY) == ()


def test_every_reason_is_listed() -> None:
    blocked = replace(
        READY,
        flags=frozenset({"possible_double_count", "ambiguous_shipment", "allocation_conflict"}),
        assumptions=("q32_e", "eta"),
        has_lead_time=False,
        has_calendar=False,
        has_moq=False,
        has_multiple=False,
        has_package=False,
        stale=True,
        fits=False,
    )
    assert line_reasons(blocked) == (
        "assumption:eta",
        "assumption:q32_e",
        "no_lead_time",
        "no_calendar",
        "no_moq",
        "no_multiple",
        "no_package",
        "too_big",
        "stale",
        "possible_double_count",
        "ambiguous_shipment",
        "allocation_conflict",
    )


def test_no_result_or_a_failed_one_blocks() -> None:
    assert line_reasons(replace(READY, has_result=False)) == ("no_result",)
    assert line_reasons(replace(READY, flags=frozenset({"calc_error"}))) == ("calc_error",)


def test_the_order_needs_a_container_and_no_overflow() -> None:
    found = readiness([READY, replace(READY, product=2, stale=True)], False, True)
    assert found.order == ("no_container", "overflow") and found.blocked == (2,)
    assert not found.ready
    assert readiness([READY], True, False).ready


def test_moq_multiple_incomplete_and_price_rules() -> None:
    blocked = replace(
        READY,
        assumptions=("erply_price_currency", "freight_basis", "holding_rate", "eta"),
        incomplete=("no_reserve",),
        meets_moq=False,
        meets_multiple=False,
    )
    assert line_reasons(blocked) == (
        "assumption:eta",
        "incomplete:no_reserve",
        "below_moq",
        "not_multiple",
    )
    assert readiness([READY], True, False, constraints_unchecked=True).order == (
        "constraints_unchecked",
    )


def test_the_reasons_of_every_blocked_line_are_shared_once() -> None:
    """Owner, UAT of Gate 5: what every blocked line has is shown once, in the order of the first
    blocked line; a line keeps its own reasons; a ready line takes no part."""
    found = Readiness({1: ("a", "b", "c"), 2: ("b", "a", "d"), 3: ()}, ())
    assert found.shared == ("a", "b")
    assert (found.own(1), found.own(2), found.own(3)) == (("c",), ("d",), ())
    # One blocked line: nothing to share, the line keeps everything.
    alone = Readiness({1: ("a", "b"), 3: ()}, ())
    assert alone.shared == () and alone.own(1) == ("a", "b")
