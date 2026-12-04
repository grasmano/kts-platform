"""Incoming goods by week (SUP-09, B06, D-17, Q-05, Q-06).

- **Open quantity of a purchase order line — an assumption until Q-05:** the ordered amount minus
  what receiving documents (waybills, invoices) of the same product brought against it; such a
  document names the order among its base documents. Receipts are allocated to the order's lines
  of that product by ETA, then document and stableRowID; one receipt line never counts twice.
- **ETA — the line's delivery date (Q-06):** placed in its ISO week. An open line whose ETA has
  passed arrives in week 0 and is flagged "ETA passed"; a line without ETA is not placed at all
  and is flagged "no ETA" (nothing is substituted).
- A manual inbound of a warehouse without Erply is placed in its week (D-17). A line of an
  approved order not yet linked to a PO line (approved, ordered or shipped) is a receipt on the
  order's ETA (D-17, WP7); once linked, only the PO counts — never both (O07, T16). Without an
  ETA it is not placed and is flagged "no ETA".
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

ZERO: Final = Decimal(0)

LineRef = tuple[int, int]


@dataclass(frozen=True)
class OrderLine:
    ref: LineRef
    product: int
    amount: Decimal
    eta: date | None


@dataclass(frozen=True)
class ReceivingLine:
    ref: LineRef
    product: int
    amount: Decimal
    base_documents: tuple[int, ...]


# Where a receipt comes from: a PO line of Erply, a manual inbound of a warehouse without Erply,
# an approved order of the module not yet linked to a PO. The SKU card names each (text keys
# ``supply_planner.ui.card.source.<source>``).
SOURCES: Final = ("po", "manual", "order")


@dataclass(frozen=True)
class Incoming:
    ref: LineRef | None  # None — a manual inbound
    week: int | None  # index from the first week; None — no ETA
    quantity: Decimal
    eta: date | None
    eta_passed: bool
    source: str  # "po", "manual" or "order" (an approved order without a PO)


def open_quantities(
    orders: Sequence[OrderLine], receipts: Sequence[ReceivingLine]
) -> dict[LineRef, Decimal]:
    left = {o.ref: o.amount for o in orders}
    by_doc: dict[int, list[OrderLine]] = {}
    for order in orders:
        by_doc.setdefault(order.ref[0], []).append(order)
    for receipt in sorted(receipts, key=lambda r: r.ref):
        candidates = sorted(
            (
                o
                for doc in sorted(set(receipt.base_documents))
                for o in by_doc.get(doc, [])
                if o.product == receipt.product and left[o.ref] > 0
            ),
            key=lambda o: (o.eta or date.max, o.ref),
        )
        quantity = receipt.amount
        for order in candidates:
            take = min(quantity, left[order.ref])
            left[order.ref] -= take
            quantity -= take
            if quantity <= 0:
                break
    return left


def place(
    orders: Sequence[OrderLine],
    receipts: Sequence[ReceivingLine],
    manual: Sequence[tuple[date, Decimal]],
    first_week: date,
    horizon: int,
    as_of: date | None = None,
    planned: Sequence[tuple[date | None, Decimal]] = (),
) -> list[Incoming]:
    """Every open order line and manual inbound placed in its week of the horizon. "ETA passed"
    compares the ETA with the day of the calculation ``as_of``, not with its week."""
    today = as_of or first_week
    left = open_quantities(orders, receipts)
    found: list[Incoming] = []
    for order in sorted(orders, key=lambda o: (o.eta or date.max, o.ref)):
        quantity = left[order.ref]
        if quantity <= 0:
            continue
        if order.eta is None:
            found.append(Incoming(order.ref, None, quantity, None, False, "po"))
            continue
        index = _index(order.eta, first_week)
        if index >= horizon:
            continue
        found.append(
            Incoming(order.ref, max(0, index), quantity, order.eta, order.eta < today, "po")
        )
    for day, quantity in manual:
        index = _index(day, first_week)
        if 0 <= index < horizon and quantity > 0:
            found.append(Incoming(None, index, quantity, day, False, "manual"))
    for eta, quantity in sorted(planned, key=lambda p: (p[0] or date.max, p[1])):
        if quantity <= 0:
            continue
        if eta is None:
            found.append(Incoming(None, None, quantity, None, False, "order"))
            continue
        index = _index(eta, first_week)
        if index < horizon:
            found.append(Incoming(None, max(0, index), quantity, eta, eta < today, "order"))
    return found


def week_index(day: date, first_week: date) -> int:
    """The week (from 0) whose Monday to Sunday holds ``day``: where a receipt on that day is
    placed — a PO line, an approved order, and a variant compared before approval (review WP7:
    one ETA, one week, before and after approval)."""
    return _index(day, first_week)


def _index(day: date, first_week: date) -> int:
    monday = day - timedelta(days=day.weekday())
    return (monday - first_week).days // 7


def by_week(incoming: Sequence[Incoming], horizon: int) -> list[Decimal]:
    weeks = [ZERO] * horizon
    for item in incoming:
        if item.week is not None:
            weeks[item.week] += item.quantity
    return weeks
