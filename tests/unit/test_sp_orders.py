"""The life of an order (WP7 slice 1; ORD-04…ORD-06, ARCHITECTURE §10.2): statuses, the moves
between them and what each version may change. Expected outcomes are the rules of the
architecture, read case by case."""

import json
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.core.config import Language
from app.core.i18n import LANGUAGES
from app.modules import supply_planner
from app.modules.supply_planner.domain.orders import (
    APPROVED,
    CANCELLED,
    DRAFT,
    ORDERED,
    RECEIVED,
    SHIPPED,
    Line,
    Refused,
    State,
    check_change,
)
from app.modules.supply_planner.domain.receipts import SOURCES

D = Decimal
DRAFT_STATE = State(DRAFT, 1, 1, date(2027, 5, 3), (Line(7, D(120), D(100), D(120)),))


def moved(state: State, status: str) -> State:
    return replace(state, status=status)


def test_a_new_order_is_a_draft() -> None:
    assert check_change(None, DRAFT_STATE)
    with pytest.raises(Refused, match="status"):
        check_change(None, moved(DRAFT_STATE, APPROVED))


@pytest.mark.parametrize(
    ("start", "end", "allowed"),
    [
        (DRAFT, APPROVED, True),
        (DRAFT, CANCELLED, True),
        (DRAFT, ORDERED, False),
        (APPROVED, DRAFT, True),  # reopened for an explicit change (ORD-05)
        (APPROVED, ORDERED, True),
        (APPROVED, CANCELLED, True),
        (APPROVED, SHIPPED, False),
        (ORDERED, SHIPPED, True),
        (ORDERED, CANCELLED, True),
        (ORDERED, DRAFT, False),
        (SHIPPED, RECEIVED, True),
        (SHIPPED, CANCELLED, False),
        (RECEIVED, DRAFT, False),
        (CANCELLED, DRAFT, False),
    ],
)
def test_the_moves_between_statuses(start: str, end: str, allowed: bool) -> None:
    before = moved(DRAFT_STATE, start)
    if allowed:
        assert check_change(before, moved(DRAFT_STATE, end))
    else:
        with pytest.raises(Refused, match="status"):
            check_change(before, moved(DRAFT_STATE, end))


def test_nothing_changed_is_no_version() -> None:
    assert not check_change(DRAFT_STATE, DRAFT_STATE)


def test_lines_container_and_route_change_only_in_a_draft() -> None:
    """A draft: quantity 120 → 144, another container type, another route — allowed. Approved:
    each refused; and approving cannot change a line at the same time (what is approved is what
    was shown)."""
    more = replace(DRAFT_STATE, lines=(replace(DRAFT_STATE.lines[0], quantity=D(144)),))
    assert check_change(DRAFT_STATE, more)
    assert check_change(DRAFT_STATE, replace(DRAFT_STATE, container_type=2))
    assert check_change(DRAFT_STATE, replace(DRAFT_STATE, route=2))
    approved = moved(DRAFT_STATE, APPROVED)
    for after in (
        moved(more, APPROVED),
        replace(approved, container_type=2),
        replace(approved, route=2),
        replace(approved, lines=()),
    ):
        with pytest.raises(Refused, match="not_editable"):
            check_change(approved, after)
    with pytest.raises(Refused, match="not_editable"):
        check_change(DRAFT_STATE, moved(more, APPROVED))


def test_a_po_link_only_while_approved_or_ordered() -> None:
    linked = (replace(DRAFT_STATE.lines[0], po_line=(900, 1)),)
    for status in (APPROVED, ORDERED):
        before = moved(DRAFT_STATE, status)
        assert check_change(before, replace(before, lines=linked))
    for status in (DRAFT, SHIPPED):
        before = moved(DRAFT_STATE, status)
        with pytest.raises(Refused, match="po_link"):
            check_change(before, replace(before, lines=linked))
    # Ordering and linking in one version: a move of status changes nothing else.
    with pytest.raises(Refused, match="one_change"):
        check_change(
            moved(DRAFT_STATE, APPROVED), replace(DRAFT_STATE, status=ORDERED, lines=linked)
        )


def test_the_eta_changes_until_received() -> None:
    later = date(2027, 5, 17)
    for status in (DRAFT, APPROVED, ORDERED, SHIPPED):
        before = moved(DRAFT_STATE, status)
        assert check_change(before, replace(before, eta=later))
    for status in (RECEIVED, CANCELLED):
        before = moved(DRAFT_STATE, status)
        with pytest.raises(Refused, match="eta"):
            check_change(before, replace(before, eta=later))


def test_lines_name_a_product_once_with_a_positive_quantity() -> None:
    twice = replace(DRAFT_STATE, lines=(Line(7, D(1)), Line(7, D(2))))
    with pytest.raises(Refused, match="duplicate_product"):
        check_change(DRAFT_STATE, twice)
    for bad in (D(0), D(-1), D("NaN"), D("1000000001")):
        with pytest.raises(Refused, match="quantity"):
            check_change(DRAFT_STATE, replace(DRAFT_STATE, lines=(Line(7, bad),)))


def test_the_rounding_is_what_moq_and_the_multiple_added() -> None:
    """Needed 100, multiple 24: 120 ordered — 20 added; no need known — no rounding."""
    assert Line(7, D(120), D(100), D(120)).rounding == D(20)
    assert Line(7, D(120)).rounding is None


def test_the_number_of_containers_is_positive_and_changes_only_in_a_draft() -> None:
    assert check_change(DRAFT_STATE, replace(DRAFT_STATE, containers=2))
    for bad in (0, -1, 501):
        with pytest.raises(Refused, match="containers"):
            check_change(DRAFT_STATE, replace(DRAFT_STATE, containers=bad))
    approved = moved(DRAFT_STATE, APPROVED)
    with pytest.raises(Refused, match="not_editable"):
        check_change(approved, replace(approved, containers=2))


def test_removing_a_line_of_a_draft_is_no_change_of_po_links() -> None:
    """Two lines, neither linked; one removed in the draft: an edit, not a PO link (it was
    refused as "po_link")."""
    two = replace(DRAFT_STATE, lines=(*DRAFT_STATE.lines, Line(8, D(24))))
    assert check_change(two, DRAFT_STATE)


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_receipt_source_has_a_name_on_the_card(language: Language) -> None:
    """An approved order without a PO is a receipt too (D-17): the card once showed its raw text
    key (Gate 5 slice 6)."""
    path = Path(supply_planner.__file__).parent / "i18n" / f"{language}.json"
    catalog = json.loads(path.read_text(encoding="utf-8"))
    assert [s for s in SOURCES if f"ui.card.source.{s}" not in catalog] == []
