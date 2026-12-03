"""Confirmed needs without double counting (ARCHITECTURE §9.2 e; SUP-08a, D-18, SP08).

A confirmed need ``E`` (a chain launch, a project, a large order) is a quantity in a week. When it
appears in Erply the user links it to a concrete line: a reserving line (``reserveGoods``) or a
sale. A link holds quantities, not a state:

- ``shipped`` — what shipping lines brought against the linked line. Every shipping line is
  allocated ONCE among the reserving lines of the same product in ALL its base documents, each no
  more than what is still open on it; shipping lines go by date, document id, stableRowID. When
  there are several candidates and less was shipped than they hold, the allocation is ambiguous:
  a draft order is used — unlinked lines first, then linked ones from the latest need week, then
  document id and stableRowID — and the links are flagged "ambiguous shipment" until the user
  allocates by hand (a manual allocation replaces the draft). A linked sale is shipped in full.
  A saved manual allocation that synchronised data made impossible (an earlier shipment now takes
  what it named) is not applied by the calculation: the shipment gets its draft and the lines of
  its base documents the mark "allocation conflict" until the planner corrects or removes it; a
  new manual allocation that cannot be applied is refused (``strict``).
- ``reserved`` = min(link - shipped, the line's current reserve) while the reserve is active.
- ``dropped`` = link - shipped - reserved: it extinguishes nothing.

Extinguished by a link depends on the stock basis (D-16): available — shipped + reserved (the
reserve is already out of ``I_0``); physical — shipped (an open reserve did not lower ``I_0``).
``E_rest = max(0, E - Σ extinguished)``. Quantities of shipping lines allocated to linked lines are
one-off: they never enter ``H``. A need with no link while an unlinked active reserving line of
the same product and warehouse holds a quantity within the tolerance of the setting (D-18 p. 5)
is flagged "possible double count". A shipping line linked directly as a sale is spent on that
link first; one shipment never extinguishes two needs.
"""

from collections.abc import Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Final

ZERO: Final = Decimal(0)
DEFAULT_SIMILAR_TOLERANCE: Final = Decimal("0.2")  # an assumption until set (D-70)

LineRef = tuple[int, int]  # (document id, stableRowID)


@dataclass(frozen=True)
class ReserveLine:
    ref: LineRef
    product: int
    warehouse: int
    quantity: Decimal  # the line's amount
    active: bool  # the document still reserves (Q-04)


@dataclass(frozen=True)
class Shipment:
    ref: LineRef
    product: int
    day: date
    quantity: Decimal
    base_documents: tuple[int, ...]


@dataclass(frozen=True)
class Link:
    need: int
    line: LineRef
    quantity: Decimal
    is_sale: bool = False  # linked to the sale itself


@dataclass(frozen=True)
class Need:
    id: int
    product: int
    warehouse: int
    week: date
    quantity: Decimal


@dataclass(frozen=True)
class LinkState:
    link: Link
    shipped: Decimal
    reserved: Decimal
    dropped: Decimal
    ambiguous: bool
    conflict: bool = False  # a saved manual allocation touching the line was not applied

    def extinguished(self, basis: str) -> Decimal:
        if basis == "available":
            return self.shipped + self.reserved
        if basis == "physical":
            return self.shipped
        raise ValueError(basis)


@dataclass(frozen=True)
class NeedState:
    need: Need
    links: tuple[LinkState, ...]
    rest: Decimal
    ambiguous: bool
    possible_double_count: bool
    conflict: bool = False  # a saved manual allocation of one of its lines was not applied


@dataclass(frozen=True)
class Result:
    needs: tuple[NeedState, ...]
    allocations: Mapping[LineRef, tuple[tuple[LineRef, Decimal], ...]]  # shipment -> lines
    one_off: Mapping[LineRef, Decimal] = field(default_factory=dict)  # shipment -> not in H
    # shipment whose saved manual allocation was not applied -> the reserving lines it touches
    conflicts: Mapping[LineRef, frozenset[LineRef]] = field(default_factory=dict)


@dataclass(frozen=True)
class Allocated:
    shipped: dict[LineRef, Decimal]  # per reserving line
    allocations: dict[LineRef, tuple[tuple[LineRef, Decimal], ...]]  # per shipment
    ambiguous: set[LineRef]  # reserving lines touched by an ambiguous draft allocation
    # Shipments whose saved manual allocation was not applied -> the reserving lines each touches:
    # those of its base documents and those named in it. Kept per shipment, so a card finds the
    # shipment behind its pair's mark (review WP6 verify 4).
    conflicts: dict[LineRef, frozenset[LineRef]]

    @property
    def conflict_lines(self) -> set[LineRef]:
        return {ref for lines in self.conflicts.values() for ref in lines}


def _manual_parts(
    ship: Shipment, parts: Sequence[tuple[LineRef, Decimal]], allowed: Mapping[LineRef, Decimal]
) -> dict[LineRef, Decimal] | None:
    """The parts summed per line, or None when they cannot be applied: a part not above zero, a
    line not open among the shipment's candidates, more than is open on a line, or more than the
    shipment holds."""
    per_line: dict[LineRef, Decimal] = {}
    for ref, qty in parts:
        if qty <= 0:
            return None
        per_line[ref] = per_line.get(ref, ZERO) + qty
    if sum(per_line.values(), ZERO) > ship.quantity or any(
        ref not in allowed or qty > allowed[ref] for ref, qty in per_line.items()
    ):
        return None
    return per_line


def allocate(
    reserves: Sequence[ReserveLine],
    shipments: Sequence[Shipment],
    links: Sequence[Link],
    need_weeks: Mapping[int, date],
    manual: Mapping[LineRef, Sequence[tuple[LineRef, Decimal]]],
    strict: bool | AbstractSet[LineRef] = True,
) -> Allocated:
    """Every shipping line in full among the reserving lines of its base documents.

    ``strict`` — checking an allocation before it is saved: a manual allocation that cannot be
    applied raises ``ValueError`` (``True`` — any; a set — of those shipments only, the one being
    saved). Otherwise — the calculation: a saved manual allocation that synchronised data made
    impossible is not applied; the shipment gets its draft, and the shipment and every reserving
    line of its base documents or named in it are reported as a conflict (review WP6 verify 3)."""
    by_doc: dict[int, list[ReserveLine]] = {}
    for line in reserves:
        by_doc.setdefault(line.ref[0], []).append(line)
    known = {line.ref for line in reserves}
    linked_week = {link.line: need_weeks[link.need] for link in links}
    shipped: dict[LineRef, Decimal] = {line.ref: ZERO for line in reserves}
    allocations: dict[LineRef, tuple[tuple[LineRef, Decimal], ...]] = {}
    ambiguous: set[LineRef] = set()
    conflicts: dict[LineRef, frozenset[LineRef]] = {}

    def refuse(ship: Shipment) -> None:
        if strict is True or (not isinstance(strict, bool) and ship.ref in strict):
            raise ValueError("manual allocation")
        conflicts[ship.ref] = frozenset(
            {
                line.ref
                for doc in set(ship.base_documents)
                for line in by_doc.get(doc, [])
                if line.product == ship.product
            }
            | {ref for ref, _qty in manual[ship.ref] if ref in known}
        )

    for ship in sorted(shipments, key=lambda s: (s.day, s.ref[0], s.ref[1])):
        candidates = [
            line
            for doc in sorted(set(ship.base_documents))
            for line in by_doc.get(doc, [])
            if line.product == ship.product and shipped[line.ref] < line.quantity
        ]
        if not candidates or ship.quantity <= 0:
            # A manual part where nothing is open (a reserve shipped in full by earlier
            # shipments) cannot be applied: refused, never silently ignored (review WP6 verify).
            if any(qty > 0 for _ref, qty in manual.get(ship.ref, ())):
                refuse(ship)
            continue  # nothing to allocate: never ambiguous (review WP6 verify)
        room = sum((line.quantity - shipped[line.ref] for line in candidates), ZERO)
        if ship.ref in manual:
            allowed = {line.ref: line.quantity - shipped[line.ref] for line in candidates}
            per_line = _manual_parts(ship, manual[ship.ref], allowed)
            if per_line is None:
                refuse(ship)  # not strict: the draft below, as if never allocated by hand
            else:
                for ref, qty in per_line.items():
                    shipped[ref] += qty
                allocations[ship.ref] = tuple(sorted(per_line.items()))
                # A manual allocation that leaves part of what could be allocated unassigned is
                # incomplete: the mark stays (D-18), with one candidate line too — one line
                # settles where the shipment goes, not how much of it.
                if sum(per_line.values(), ZERO) < min(ship.quantity, room):
                    ambiguous.update(line.ref for line in candidates)
                continue
        unclear = len(candidates) > 1 and ship.quantity < room
        if unclear:
            # Draft: unlinked first, then linked from the latest need week, then document and row.
            candidates.sort(
                key=lambda line: (
                    line.ref in linked_week,
                    -(linked_week[line.ref].toordinal()) if line.ref in linked_week else 0,
                    line.ref[0],
                    line.ref[1],
                )
            )
            ambiguous.update(line.ref for line in candidates)
        left = ship.quantity
        given_list: list[tuple[LineRef, Decimal]] = []
        for line in candidates:
            take = min(left, line.quantity - shipped[line.ref])
            if take > 0:
                shipped[line.ref] += take
                given_list.append((line.ref, take))
                left -= take
            if left == 0:
                break
        allocations[ship.ref] = tuple(given_list)
    return Allocated(shipped, allocations, ambiguous, conflicts)


def needs_state(
    needs: Iterable[Need],
    links: Sequence[Link],
    reserves: Sequence[ReserveLine],
    shipments: Sequence[Shipment],
    basis: str,
    manual: Mapping[LineRef, Sequence[tuple[LineRef, Decimal]]] | None = None,
    similar_tolerance: Decimal = DEFAULT_SIMILAR_TOLERANCE,
) -> Result:
    """``similar_tolerance``: a reserving line is "similar" to an unlinked need when its open
    quantity differs from the need by at most this share of the need (D-18 p. 5, a setting)."""
    all_needs = list(needs)
    weeks = {n.id: n.week for n in all_needs}
    # The physical allocation: every shipping line in full among the reserving lines of its base
    # documents — it says what is still open on each line. Not strict: a saved manual allocation
    # made impossible by synchronised data never stops the calculation (review WP6 verify 3).
    done = allocate(reserves, shipments, links, weeks, manual or {}, strict=False)
    shipped, allocations, ambiguous = done.shipped, done.allocations, done.ambiguous
    # What a shipping line extinguishes: a line linked directly as a sale is spent on that link
    # first, only the rest goes to the reserving lines it was allocated to, in allocation order —
    # so one shipment never extinguishes two needs, and a reserve shipped in full is never taken
    # for an open one (D-18, review WP6).
    sold: dict[LineRef, Decimal] = {}
    for link in links:
        if link.is_sale:
            sold[link.line] = sold.get(link.line, ZERO) + link.quantity
    quantity_of = {s.ref: s.quantity for s in shipments}
    credited: dict[LineRef, Decimal] = {}
    credit_parts: dict[LineRef, tuple[tuple[LineRef, Decimal], ...]] = {}
    for ship_ref, parts in allocations.items():
        rest = max(ZERO, quantity_of.get(ship_ref, ZERO) - sold.get(ship_ref, ZERO))
        given: list[tuple[LineRef, Decimal]] = []
        for ref, qty in parts:
            take = min(qty, rest)
            if take > 0:
                credited[ref] = credited.get(ref, ZERO) + take
                given.append((ref, take))
                rest -= take
        credit_parts[ship_ref] = tuple(given)
    reserve_by_ref = {line.ref: line for line in reserves}
    linked_refs = {link.line for link in links}
    touched = done.conflict_lines
    states: list[NeedState] = []
    for need in all_needs:
        own: list[LinkState] = []
        for link in (x for x in links if x.need == need.id):
            if link.is_sale:
                taken = link.quantity
                held = ZERO
            else:
                line = reserve_by_ref.get(link.line)
                taken = min(link.quantity, credited.get(link.line, ZERO))
                current = line.quantity - shipped[link.line] if line and line.active else ZERO
                held = max(ZERO, min(link.quantity - taken, current))
            own.append(
                LinkState(
                    link,
                    taken,
                    held,
                    link.quantity - taken - held,
                    link.line in ambiguous and link.line in reserve_by_ref,
                    link.line in touched or link.line in done.conflicts,
                )
            )
        extinguished = sum((s.extinguished(basis) for s in own), ZERO)
        similar = not own and any(
            line.ref not in linked_refs
            and line.active
            and line.quantity - shipped[line.ref] > 0  # a reserve shipped in full holds nothing
            and line.product == need.product
            and line.warehouse == need.warehouse
            and abs(line.quantity - shipped[line.ref] - need.quantity)
            <= need.quantity * similar_tolerance
            for line in reserves
        )
        states.append(
            NeedState(
                need,
                tuple(own),
                max(ZERO, need.quantity - extinguished),
                any(s.ambiguous for s in own),
                similar,
                any(s.conflict for s in own),
            )
        )
    # One-off quantities (D-18): what shipments brought to a linked line, up to the link's
    # quantity, in the shipments' order; the rest of a shipment stays regular demand.
    one_off: dict[LineRef, Decimal] = {}
    budget = {link.line: link.quantity for link in links if not link.is_sale}
    order = {s.ref: (s.day, s.ref) for s in shipments}
    for ship_ref in sorted(credit_parts, key=lambda r: order.get(r, (date.min, r))):
        for ref, qty in credit_parts[ship_ref]:
            take = min(qty, budget.get(ref, ZERO))
            if take > 0:
                budget[ref] -= take
                one_off[ship_ref] = one_off.get(ship_ref, ZERO) + take
    for link in links:
        if link.is_sale:
            one_off[link.line] = one_off.get(link.line, ZERO) + link.quantity
    return Result(tuple(states), allocations, one_off, done.conflicts)
