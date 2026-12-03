"""The life of an order (ARCHITECTURE §10.2 p. 3-5, 8-9; ORD-04…ORD-06, D-17, D-71).

Statuses: draft → approved → ordered (a PO created in Erply by hand) → shipped → received; an order
not yet shipped may be cancelled. An approved order goes back to a draft only by an explicit
action ("reopen", with a reason): a run never changes it (ORD-05).

What a new version may change depends on the status it leaves and the one it reaches:

- lines (products and quantities), the container type, the number of containers and the route —
  only from a draft to a draft: an approved order is changed only through a reopened draft and
  a new approval;
- the link of a line to a line of an Erply PO — while approved or ordered (the PO exists);
- the ETA — until the goods are received (its history is the versions, ORD-06);
- the status — only along the moves above; approving changes nothing else, so what is approved is
  exactly what was shown.
"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Final

from app.modules.supply_planner.domain import composition

ZERO: Final = Decimal(0)
MAX_QUANTITY: Final = Decimal("1000000000")
MAX_CONTAINERS: Final = composition.MAX_CONTAINERS

DRAFT: Final = "draft"
APPROVED: Final = "approved"
ORDERED: Final = "ordered"
SHIPPED: Final = "shipped"
RECEIVED: Final = "received"
CANCELLED: Final = "cancelled"
STATUSES: Final = (DRAFT, APPROVED, ORDERED, SHIPPED, RECEIVED, CANCELLED)

MOVES: Final[dict[str, frozenset[str]]] = {
    DRAFT: frozenset({APPROVED, CANCELLED}),
    APPROVED: frozenset({DRAFT, ORDERED, CANCELLED}),
    ORDERED: frozenset({SHIPPED, CANCELLED}),
    SHIPPED: frozenset({RECEIVED}),
    RECEIVED: frozenset(),
    CANCELLED: frozenset(),
}
# An approved order not yet received brings goods: it is a receipt of the calculation until its
# lines are linked to a PO, then only the PO counts (D-17).
INCOMING: Final = frozenset({APPROVED, ORDERED, SHIPPED})
PO_LINKABLE: Final = frozenset({APPROVED, ORDERED})

LineRef = tuple[int, int]  # (document id, stableRowID) of an Erply PO line


@dataclass(frozen=True)
class Line:
    product: int
    quantity: Decimal
    needed: Decimal | None = None  # what the calculation needed, before MOQ and the multiple
    recommended: Decimal | None = None  # what it recommended, after them
    unavoidable: Decimal = ZERO  # for reference only (D-52)
    result_id: int | None = None
    po_line: LineRef | None = None

    @property
    def rounding(self) -> Decimal | None:
        """How much MOQ and the multiple added to what was needed (ORD-02)."""
        return None if self.needed is None else self.quantity - self.needed


@dataclass(frozen=True)
class Box:
    """A container of an approved order as it was laid when approved (ORD-05): its parts, the
    volume and weight they take and the container's capacity then; its own ETA when it differs
    from the order's (None — the order's ETA; a vessel delayed, T20)."""

    parts: tuple[tuple[int, Decimal], ...]  # (product, quantity)
    volume: Decimal
    weight: Decimal
    volume_cap: Decimal
    weight_cap: Decimal
    eta: date | None = None
    volumes: tuple[Decimal, ...] = ()  # the volume of each part when frozen, as ``parts``


@dataclass(frozen=True)
class State:
    status: str
    container_type: int | None
    route: int | None
    eta: date | None
    lines: tuple[Line, ...]
    containers: int | None = None  # how many containers the lines are laid into (ORD-03)
    boxes: tuple[Box, ...] = ()  # the layout frozen at approval; a draft has none (it is live)


class Refused(ValueError):
    """A change the order's status does not allow; the argument names the reason."""


def _content(state: State) -> tuple[object, ...]:
    return (
        state.container_type,
        state.containers,
        state.route,
        tuple(replace(line, po_line=None) for line in state.lines),
    )


def _frozen(state: State) -> tuple[Box, ...]:
    return tuple(replace(box, eta=None) for box in state.boxes)


def _links(state: State) -> dict[int, LineRef]:
    """The PO links that exist, by product: a line without one is not a change of links."""
    return {line.product: line.po_line for line in state.lines if line.po_line is not None}


def check_lines(lines: Sequence[Line]) -> None:
    products = [line.product for line in lines]
    if len(set(products)) != len(products):
        raise Refused("duplicate_product")
    for line in lines:
        if not line.quantity.is_finite() or not ZERO < line.quantity <= MAX_QUANTITY:
            raise Refused("quantity")


def check_change(before: State | None, after: State) -> bool:
    """Whether ``after`` may follow ``before`` (None — a new order); False — nothing changed.
    Raises ``Refused`` naming what is not allowed."""
    if after.status not in STATUSES:
        raise Refused("status")
    check_lines(after.lines)
    if after.containers is not None and not 0 < after.containers <= MAX_CONTAINERS:
        raise Refused("containers")
    if before is None:
        if after.status != DRAFT:
            raise Refused("status")
        return True
    if before == after:
        return False
    if after.status != before.status and after.status not in MOVES[before.status]:
        raise Refused("status")
    if _content(after) != _content(before) and not (before.status == after.status == DRAFT):
        raise Refused("not_editable")
    links_before = _links(before)
    links_after = _links(after)
    if links_after != links_before and not (
        before.status in PO_LINKABLE and after.status in PO_LINKABLE
    ):
        raise Refused("po_link")
    if after.eta != before.eta and before.status in (RECEIVED, CANCELLED):
        raise Refused("eta")
    # A container's own ETA moved: both versions hold the same frozen containers (approving
    # freezes them, reopening lets them go — neither is a move of a container's ETA).
    box_etas = len(before.boxes) == len(after.boxes) and [b.eta for b in before.boxes] != [
        b.eta for b in after.boxes
    ]
    if after.status == DRAFT:
        if after.boxes:
            raise Refused("boxes")  # a draft is laid live; reopening lets the layout go
    elif before.status != DRAFT:
        if _frozen(after) != _frozen(before):
            raise Refused("boxes")  # an approved layout never changes (ORD-05)
        if box_etas and before.status in (RECEIVED, CANCELLED):
            raise Refused("eta")
    if after.status != before.status and (
        after.eta != before.eta
        or links_after != links_before
        or (box_etas and before.status != DRAFT)
    ):
        raise Refused("one_change")  # a move of status changes nothing else
    return True
