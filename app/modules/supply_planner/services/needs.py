"""Confirmed needs, their links to Erply lines and manual allocations (WP6 slice 7; SUP-08a, D-18,
D-62): ``supply_planner.edit``. Versions with origin class, reason and author, journalled; each
change queues the recalculation of its pair.

Rules kept here, before the pure ``domain.needs`` calculates:

- a link names a line of the same product and warehouse as the need; a reserving line is linked
  as a reservation, any other line as the sale itself;
- a line is linked to at most one need at a time (a reservation turning into a sale never makes a
  second link: the sale is reached through the allocation of shipments, D-18);
- a manual allocation of a shipping line names reserving lines of its base documents and gives
  no more than the shipping line holds; checked again by the calculation.
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.core.types import utc_now
from app.integrations.erply import read as erply_read
from app.modules.supply_planner.domain import needs as domain
from app.modules.supply_planner.models import (
    Allocation,
    AllocationVersion,
    ConfirmedNeed,
    ConfirmedNeedVersion,
    NeedLink,
    NeedLinkVersion,
)
from app.modules.supply_planner.services import plan, recalc, sku
from app.modules.supply_planner.services.versioning import Outcome, current_version, save_version

MAX_QUANTITY: Final = Decimal("1000000000")

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.need_saved": (
        "product_id",
        "warehouse_id",
        "week",
        "quantity",
        "source",
        "active",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.need_linked": (
        "need_id",
        "document_id",
        "stable_row_id",
        "quantity",
        "is_sale",
        "active",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.shipment_allocated": (
        "document_id",
        "stable_row_id",
        "parts",
        "active",
        "origin",
        "reason",
        "created",
    ),
}


class InvalidValue(ValueError):
    """A refused value; the argument names it for the message."""


def _queue(db: Session, actor: Actor, product_id: int, warehouse_id: int, cause: str) -> None:
    row = sku.current(db, product_id)
    scope = (
        recalc.Scope.of_pairs([(row.factory_id, warehouse_id)])
        if row is not None and row.factory_id is not None
        else recalc.Scope.all()
    )
    recalc.request(db, actor, scope, cause)


def save_need(
    db: Session,
    actor: Actor,
    need_id: int | None,
    product_id: int,
    warehouse_id: int,
    week: date,
    quantity: Decimal,
    source: str,
    active: bool,
    origin: Origin,
    reason: str,
) -> Outcome:
    if week.weekday():
        raise InvalidValue("week")
    if not quantity.is_finite() or not Decimal(0) < quantity <= MAX_QUANTITY:
        raise InvalidValue("quantity")
    if not source.strip():
        raise InvalidValue("source")
    if not plan.known_pair(db, product_id, warehouse_id):
        return "missing"
    if need_id is not None:
        before = current_version(db, ConfirmedNeedVersion, "confirmed_need_id", need_id)
        if before is None or (before.product_id, before.warehouse_id) != (product_id, warehouse_id):
            return "missing"
    outcome, _saved, _previous = save_version(
        db,
        actor,
        entity_model=ConfirmedNeed,
        version_model=ConfirmedNeedVersion,
        link="confirmed_need_id",
        entity_id=need_id,
        values={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "week": week,
            "quantity": quantity,
            "source": source.strip()[:128],
            "active": active,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.need_saved",
        object_type="confirmed_need",
        details={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "week": week.isoformat(),
            "quantity": format(quantity.normalize(), "f"),
            "source": source.strip()[:128],
            "active": active,
        },
    )
    if outcome == "saved":
        _queue(db, actor, product_id, warehouse_id, "need")
    return outcome


def current_needs(db: Session, product_id: int, warehouse_id: int) -> list[ConfirmedNeedVersion]:
    return list(
        db.scalars(
            select(ConfirmedNeedVersion)
            .where(
                ConfirmedNeedVersion.valid_to.is_(None),
                ConfirmedNeedVersion.product_id == product_id,
                ConfirmedNeedVersion.warehouse_id == warehouse_id,
            )
            .order_by(ConfirmedNeedVersion.week, ConfirmedNeedVersion.confirmed_need_id)
        ).all()
    )


def current_links(db: Session, need_ids: Sequence[int]) -> list[NeedLinkVersion]:
    if not need_ids:
        return []
    return list(
        db.scalars(
            select(NeedLinkVersion)
            .where(
                NeedLinkVersion.valid_to.is_(None),
                NeedLinkVersion.confirmed_need_id.in_(list(need_ids)),
            )
            .order_by(NeedLinkVersion.need_link_id)
        ).all()
    )


def save_link(
    db: Session,
    actor: Actor,
    link_id: int | None,
    need_id: int,
    document_id: int,
    stable_row_id: int,
    quantity: Decimal,
    active: bool,
    origin: Origin,
    reason: str,
) -> Outcome:
    if not quantity.is_finite() or not Decimal(0) < quantity <= MAX_QUANTITY:
        raise InvalidValue("quantity")
    need = current_version(db, ConfirmedNeedVersion, "confirmed_need_id", need_id)
    if need is None or not need.active:
        return "missing"
    line = erply_read.sales_row(db, document_id, stable_row_id)
    product = next((p for p in sku.module_products(db) if p.id == need.product_id), None)
    warehouse = next((w for w in catalog_read.warehouses(db) if w.id == need.warehouse_id), None)
    if line is None or product is None or warehouse is None:
        return "missing"
    if line.product_external_id != product.external_id or (
        warehouse.source_system != "erply" or line.warehouse_external_id != warehouse.external_id
    ):
        raise InvalidValue("other_line")
    if quantity > line.amount:
        raise InvalidValue("more_than_line")
    if link_id is not None:
        before = current_version(db, NeedLinkVersion, "need_link_id", link_id)
        if before is None or (before.document_id, before.stable_row_id) != (
            document_id,
            stable_row_id,
        ):
            return "missing"
    if active:
        taken = db.scalars(
            select(NeedLinkVersion).where(
                NeedLinkVersion.valid_to.is_(None),
                NeedLinkVersion.active.is_(True),
                NeedLinkVersion.document_id == document_id,
                NeedLinkVersion.stable_row_id == stable_row_id,
            )
        ).first()
        if taken is not None and taken.need_link_id != link_id:
            raise InvalidValue("line_taken")
    outcome, _saved, _previous = save_version(
        db,
        actor,
        entity_model=NeedLink,
        version_model=NeedLinkVersion,
        link="need_link_id",
        entity_id=link_id,
        values={
            "confirmed_need_id": need_id,
            "document_id": document_id,
            "stable_row_id": stable_row_id,
            "quantity": quantity,
            "is_sale": not line.reserve_goods,
            "active": active,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.need_linked",
        object_type="confirmed_need",
        details={
            "need_id": need_id,
            "document_id": document_id,
            "stable_row_id": stable_row_id,
            "quantity": format(quantity.normalize(), "f"),
            "is_sale": not line.reserve_goods,
            "active": active,
        },
    )
    if outcome == "saved":
        _queue(db, actor, need.product_id, need.warehouse_id, "need_link")
    return outcome


def manual_allocations(db: Session) -> dict[domain.LineRef, list[tuple[domain.LineRef, Decimal]]]:
    rows = db.execute(
        select(Allocation.document_id, Allocation.stable_row_id, AllocationVersion)
        .join(AllocationVersion, AllocationVersion.allocation_id == Allocation.id)
        .where(AllocationVersion.valid_to.is_(None), AllocationVersion.active.is_(True))
    ).all()
    return {
        (d, r): [
            ((int(p["document_id"]), int(p["stable_row_id"])), Decimal(p["quantity"]))
            for p in version.parts
        ]
        for d, r, version in rows
    }


def allocate(
    db: Session,
    actor: Actor,
    document_id: int,
    stable_row_id: int,
    parts: Sequence[tuple[domain.LineRef, Decimal]],
    active: bool,
    origin: Origin,
    reason: str,
) -> Outcome:
    """Allocate a shipping line by hand among reserving lines of its base documents (D-18)."""
    shipment = erply_read.sales_row(db, document_id, stable_row_id)
    if shipment is None or shipment.reserve_goods or shipment.product_external_id is None:
        return "missing"
    # Allocations of one product are checked and saved one after the other: two planners never
    # both pass the check with parts that together exceed a line (review WP6 verify).
    key = hashlib.sha256(f"sp.allocation:{shipment.product_external_id}".encode()).digest()[:8]
    db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": int.from_bytes(key, "big", signed=True)},
    )
    candidates = {
        (r.document_id, r.stable_row_id): r
        for r in erply_read.reserving_rows(db, shipment.product_external_id)
        if r.document_id in shipment.base_documents
    }
    if active:
        total = Decimal(0)
        for ref, quantity in parts:
            if ref not in candidates or not quantity.is_finite() or quantity <= 0:
                raise InvalidValue("allocation")
            if quantity > candidates[ref].amount:
                raise InvalidValue("allocation")
            total += quantity
        if total > shipment.amount:
            raise InvalidValue("allocation")
        _check_allocation(db, shipment, (document_id, stable_row_id), parts)
    elif parts:
        raise InvalidValue("allocation")  # removing stores no parts
    # Removing is never checked against the lines: whatever the synchronised data became (a
    # negative amount included), the planner can always take an allocation off (review WP6
    # verify 4).
    entity = db.scalars(
        select(Allocation).where(
            Allocation.document_id == document_id, Allocation.stable_row_id == stable_row_id
        )
    ).first()
    if entity is None:
        entity = Allocation(document_id=document_id, stable_row_id=stable_row_id)
        db.add(entity)
        db.flush()
    stored = [
        {"document_id": ref[0], "stable_row_id": ref[1], "quantity": format(q.normalize(), "f")}
        for ref, q in parts
    ]
    outcome, _saved, _previous = save_version(
        db,
        actor,
        entity_model=Allocation,
        version_model=AllocationVersion,
        link="allocation_id",
        entity_id=entity.id,
        values={"parts": stored, "active": active},
        origin=origin,
        reason=reason,
        action="supply_planner.shipment_allocated",
        object_type="sales_line",
        details={
            "document_id": document_id,
            "stable_row_id": stable_row_id,
            "parts": stored,
            "active": active,
        },
    )
    if outcome == "saved":
        recalc.request(db, actor, recalc.Scope.all(), "allocation")
    return outcome


def _check_allocation(
    db: Session,
    shipment: erply_read.DocumentLineRow,
    ref: domain.LineRef,
    parts: Sequence[tuple[domain.LineRef, Decimal]],
) -> None:
    """The allocation as the calculation will apply it, before it is saved: the sum per line
    against what is still open on it after earlier shipments (D-18). A refused allocation never
    becomes a version the calculation cannot apply (review WP6 verify).

    Strict for this shipment only: another saved allocation that synchronised data already made
    impossible never stops correcting this one. Refused too when this one makes another saved
    allocation impossible — a new conflict (review WP6 verify 3)."""
    product = next(
        (p for p in sku.module_products(db) if p.external_id == shipment.product_external_id),
        None,
    )
    if product is None:
        raise InvalidValue("allocation")
    found = product_inputs(db, product, utc_now().date())
    weeks = {n.id: n.week for n in found.needs}
    manual = parse_manual(found.manual)
    before = domain.allocate(
        found.reserves, found.shipments, found.links, weeks, manual, strict=False
    )
    manual[ref] = list(parts)
    try:
        after = domain.allocate(
            found.reserves, found.shipments, found.links, weeks, manual, strict={ref}
        )
    except ValueError:
        raise InvalidValue("allocation") from None
    if set(after.conflicts) - set(before.conflicts):
        raise InvalidValue("allocation")


@dataclass(frozen=True)
class Inputs:
    needs: list[domain.Need]
    links: list[domain.Link]
    reserves: list[domain.ReserveLine]
    shipments: list[domain.Shipment]
    manual: dict[str, list[tuple[domain.LineRef, Decimal]]]  # "document:row" -> parts


def state(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    basis: str,
    as_of: date,
) -> domain.Result:
    """Every active need of the product with its links, from the Erply lines of the product; the
    pair's needs are those of ``warehouse``."""
    found = inputs(db, product, warehouse, as_of)
    return domain.needs_state(
        found.needs,
        found.links,
        found.reserves,
        found.shipments,
        basis,
        parse_manual(found.manual),
    )


def parse_manual(
    manual: dict[str, list[tuple[domain.LineRef, Decimal]]],
) -> dict[domain.LineRef, list[tuple[domain.LineRef, Decimal]]]:
    found: dict[domain.LineRef, list[tuple[domain.LineRef, Decimal]]] = {}
    for key, parts in manual.items():
        document, row = key.split(":")
        found[(int(document), int(row))] = parts
    return found


def one_off(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    basis: str,
    as_of: date,
) -> dict[domain.LineRef, Decimal]:
    """Sales quantities that belong to confirmed needs (D-18): never regular demand. One rule for
    the working forecast, the analog's history of a plan and the quality report."""
    return dict(state(db, product, warehouse, basis, as_of).one_off)


def _product_needs(db: Session, product_id: int) -> list[ConfirmedNeedVersion]:
    return list(
        db.scalars(
            select(ConfirmedNeedVersion)
            .where(
                ConfirmedNeedVersion.valid_to.is_(None),
                ConfirmedNeedVersion.active.is_(True),
                ConfirmedNeedVersion.product_id == product_id,
            )
            .order_by(
                ConfirmedNeedVersion.warehouse_id,
                ConfirmedNeedVersion.week,
                ConfirmedNeedVersion.confirmed_need_id,
            )
        ).all()
    )


def inputs(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    as_of: date,
) -> Inputs:
    """The confirmed needs and the Erply lines they reach.

    For a warehouse of Erply: the needs of the product in EVERY warehouse with their links. One
    shipment may be based on reservations of several warehouses; it is allocated once, with every
    linked line known, or each warehouse would see the other's linked line as unlinked and give
    it the shipment first (review WP6). The calculation counts only the pair's needs.

    A line holds a reserve on ``as_of`` only while its document reserves goods, is not cancelled
    and its reservation has not expired (the rule of E12); an expired or cancelled line stays a
    candidate for shipments, but extinguishes nothing as a reserve."""
    if warehouse.source_system != "erply":
        own = [n for n in current_needs(db, product.id, warehouse.id) if n.active]
        return Inputs(
            [
                domain.Need(n.confirmed_need_id, product.id, warehouse.id, n.week, n.quantity)
                for n in own
            ],
            [],
            [],
            [],
            {},
        )
    return product_inputs(db, product, as_of)


def product_inputs(db: Session, product: catalog_read.ProductFacts, as_of: date) -> Inputs:
    """Every need of the product in the warehouses of Erply, their links and the Erply lines
    they reach: one allocation of shipments for the whole product (see ``inputs``)."""
    needs = _product_needs(db, product.id)
    links = [
        link for link in current_links(db, [n.confirmed_need_id for n in needs]) if link.active
    ]
    internal = {
        w.external_id: w.id for w in catalog_read.warehouses(db) if w.source_system == "erply"
    }
    # Reserving lines of the product, and every linked line even if its document no longer
    # reserves (an order turned into an invoice): its shipments must still reach it, or a
    # shipped need would count again (D-18). Only ``reserves_on`` says whether it still holds.
    rows: dict[domain.LineRef, erply_read.DocumentLineRow] = {}
    for row in erply_read.reserving_rows(db, product.external_id):
        rows[(row.document_id, row.stable_row_id)] = row
    for link in links:
        if not link.is_sale:
            found = erply_read.sales_row(db, link.document_id, link.stable_row_id)
            if found is not None:
                rows[(found.document_id, found.stable_row_id)] = found
    shipments = erply_read.shipping_rows(db, product.external_id, {ref[0] for ref in rows})
    shipments = [s for s in shipments if (s.document_id, s.stable_row_id) not in rows]
    # A shipping line with an active manual allocation stays an input even when the
    # synchronisation left it no base document with a reserve: its allocation is then a conflict
    # the card shows and removes, never an active version nobody sees (review WP6 verify 5).
    manual = manual_allocations(db)
    found_refs = {(s.document_id, s.stable_row_id) for s in shipments}
    # One query for the product's lines among the allocations, whatever other products hold
    # (review WP6 verify 6: it read every allocation of every product one by one).
    unread = [ref for ref in manual if ref not in found_refs and ref not in rows]
    shipments.extend(
        line
        for line in erply_read.sales_rows_of(db, product.external_id, unread)
        if not line.reserve_goods
    )
    return Inputs(
        [
            domain.Need(n.confirmed_need_id, product.id, n.warehouse_id, n.week, n.quantity)
            for n in needs
        ],
        [
            domain.Link(
                link.confirmed_need_id,
                (link.document_id, link.stable_row_id),
                link.quantity,
                link.is_sale,
            )
            for link in links
        ],
        [
            domain.ReserveLine(
                ref,
                product.id,
                internal.get(r.warehouse_external_id or 0, -1),
                r.amount,
                r.reserves_on(as_of),
            )
            for ref, r in rows.items()
        ],
        [
            domain.Shipment(
                (s.document_id, s.stable_row_id),
                product.id,
                s.doc_date or date.min,
                s.amount,
                s.base_documents,
            )
            for s in shipments
        ],
        {f"{d}:{r}": parts for (d, r), parts in manual.items()},
    )


@dataclass(frozen=True)
class AmbiguousShipment:
    """A shipping line whose base documents hold a line of the pair's needs that the draft
    allocation could not settle (SP08 (8)), or whose saved manual allocation the calculation
    could not apply (a conflict, review WP6 verify 3): what the calculation gave, what may be
    chosen, and the saved manual allocation if there is one."""

    ref: domain.LineRef
    quantity: Decimal
    draft: tuple[tuple[domain.LineRef, Decimal], ...]
    candidates: tuple[domain.LineRef, ...]
    manual: tuple[tuple[domain.LineRef, Decimal], ...] = ()
    conflict: bool = False


def ambiguous_shipments(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    basis: str,
    as_of: date,
) -> list[AmbiguousShipment]:
    found = inputs(db, product, warehouse, as_of)
    manual = parse_manual(found.manual)
    result = domain.needs_state(
        found.needs, found.links, found.reserves, found.shipments, basis, manual
    )
    own = [
        link
        for state in result.needs
        if state.need.warehouse == warehouse.id
        for link in state.links
        if link.ambiguous or link.conflict
    ]
    documents = {link.link.line[0] for link in own if not link.link.is_sale}
    sales = {link.link.line for link in own if link.link.is_sale}
    # A conflict marks the pair through the lines it touches — of its base documents or named in
    # its saved allocation, which may no longer be one of them: the card shows the shipment by
    # those same lines (review WP6 verify 4).
    marked = {link.link.line for link in own if link.conflict}
    reserves = [r.ref for r in found.reserves]
    return [
        AmbiguousShipment(
            s.ref,
            s.quantity,
            tuple(result.allocations.get(s.ref, ())),
            tuple(ref for ref in reserves if ref[0] in s.base_documents),
            tuple(manual.get(s.ref, ())),
            s.ref in result.conflicts,
        )
        for s in found.shipments
        if documents & set(s.base_documents)
        or s.ref in sales
        or marked & result.conflicts.get(s.ref, frozenset())
    ]
