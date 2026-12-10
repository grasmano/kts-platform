"""Orders and Containers (WP7 slice 1; ORD-04…ORD-06, ARCHITECTURE §10): an order and its versions.

An order is a stable row — factory, destination warehouse, order week — and every action adds a
version: status, container type, route, ETA and the lines. Nothing is ever changed in place, so
an approved order stays what was approved (ORD-05), the ETA keeps its history (ORD-06) and every
action is journalled with its author and reason (O04). What an action may change is the pure rule
of ``domain.orders``; this service checks the references, locks the order and stores.
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Final

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.core.types import utc_now
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.models import (
    SupplyOrder,
    SupplyOrderContainer,
    SupplyOrderLine,
    SupplyOrderVersion,
)
from app.modules.supply_planner.services import logistics, recalc, reference, sku
from app.modules.supply_planner.services.versioning import MODULE, Outcome

MANUAL: Final = Origin("manual")
PO_LINK_LOCK: Final = int.from_bytes(
    hashlib.sha256(b"sp.orders.po_link").digest()[:8], "big", signed=True
)
ACTIONS: Final = (
    "create",
    "edit",
    "approve",
    "reopen",
    "order",
    "ship",
    "receive",
    "cancel",
    "eta",
    "po_link",
    "variant",
    "container_eta",
)

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.order_saved": (
        "number",
        "action",
        "status",
        "lines",
        "eta",
        "variant",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.order_exported": ("number", "status", "financials"),
}


class InvalidValue(ValueError):
    """A refused value or change; the argument names it for the message."""


@dataclass(frozen=True)
class Order:
    id: int
    number: str
    factory_id: int
    warehouse_id: int
    order_week: date
    version: SupplyOrderVersion
    state: domain.State


def with_state(order: Order, state: domain.State) -> Order:
    """The order as it would be with ``state`` — to judge a change before saving it."""
    return Order(
        order.id,
        order.number,
        order.factory_id,
        order.warehouse_id,
        order.order_week,
        order.version,
        state,
    )


def _lines(db: Session, version_id: int) -> tuple[domain.Line, ...]:
    rows = db.scalars(
        select(SupplyOrderLine)
        .where(SupplyOrderLine.version_id == version_id)
        .order_by(SupplyOrderLine.position)
    ).all()
    return tuple(
        domain.Line(
            product=r.product_id,
            quantity=r.quantity,
            needed=r.needed,
            recommended=r.recommended,
            unavoidable=r.unavoidable,
            result_id=r.result_id,
            po_line=(r.po_document_id, r.po_stable_row_id)
            if r.po_document_id is not None and r.po_stable_row_id is not None
            else None,
        )
        for r in rows
    )


def _boxes(db: Session, version_id: int) -> tuple[domain.Box, ...]:
    rows = db.scalars(
        select(SupplyOrderContainer)
        .where(SupplyOrderContainer.version_id == version_id)
        .order_by(SupplyOrderContainer.position)
    ).all()
    return tuple(
        domain.Box(
            tuple((int(p["product_id"]), Decimal(p["quantity"])) for p in r.parts),
            r.volume,
            r.weight,
            r.volume_cap,
            r.weight_cap,
            r.eta,
            tuple(Decimal(p.get("volume", "0")) for p in r.parts),
        )
        for r in rows
    )


def state_of(db: Session, version: SupplyOrderVersion) -> domain.State:
    return domain.State(
        version.status,
        version.container_type_id,
        version.route_id,
        version.eta,
        _lines(db, version.id),
        version.container_count,
        _boxes(db, version.id),
    )


def _current_version(db: Session, order_id: int) -> SupplyOrderVersion | None:
    return db.scalars(
        select(SupplyOrderVersion).where(
            SupplyOrderVersion.order_id == order_id, SupplyOrderVersion.valid_to.is_(None)
        )
    ).first()


def get(db: Session, order_id: int) -> Order | None:
    order = db.get(SupplyOrder, order_id)
    if order is None:
        return None
    version = _current_version(db, order_id)
    if version is None:
        return None
    return Order(
        order.id,
        order.number,
        order.factory_id,
        order.warehouse_id,
        order.order_week,
        version,
        state_of(db, version),
    )


def lock(db: Session, order_ids: Sequence[int]) -> None:
    """Lock the orders, always in the order of their ids (no deadlock between two actions that
    touch the same two drafts): what is read next stays as it is until the transaction ends."""
    db.execute(
        select(SupplyOrder.id)
        .where(SupplyOrder.id.in_(sorted(set(order_ids))))
        .order_by(SupplyOrder.id)
        .with_for_update()
    ).all()


def history(db: Session, order_id: int) -> list[SupplyOrderVersion]:
    """Every version of the order, the newest first: who did what, when and why."""
    return list(
        db.scalars(
            select(SupplyOrderVersion)
            .where(SupplyOrderVersion.order_id == order_id)
            .order_by(SupplyOrderVersion.valid_from.desc(), SupplyOrderVersion.id.desc())
        ).all()
    )


def _check_references(
    db: Session,
    factory_id: int,
    warehouse_id: int,
    state: domain.State,
    before: domain.State | None = None,
) -> None:
    """What a version newly names: the container type is current and active, the route goes from
    this factory to this warehouse, every new product belongs to the module and to the order's
    factory (ORD-01). What was already there is not checked again: a container type taken off
    later never stops receiving or cancelling an order (review WP7)."""
    if state.container_type is not None and (
        before is None or state.container_type != before.container_type
    ):
        if not any(
            c.container_type_id == state.container_type and c.active
            for c in reference.current_container_types(db)
        ):
            raise InvalidValue("container_type")
    if state.route is not None and (before is None or state.route != before.route):
        if not any(
            r.route_id == state.route
            and r.active
            and (r.factory_id, r.warehouse_id) == (factory_id, warehouse_id)
            for r in logistics.current_routes(db)
        ):
            raise InvalidValue("route")
    old = {line.product for line in before.lines} if before is not None else set()
    new = [line.product for line in state.lines if line.product not in old]
    if new:
        known = {p.id for p in sku.module_products(db)}
        if any(product not in known for product in new):
            raise InvalidValue("product")
        # The product's own factory, else its default one (owner 10.12.2026).
        if any(sku.effective_of(db, product).factory_id != factory_id for product in new):
            raise InvalidValue("other_factory")


def _check_po_links(db: Session, order_id: int, before: domain.State, after: domain.State) -> None:
    """A PO line is linked to one order line only: one receipt never stands for two lines."""
    old = {line.po_line for line in before.lines if line.po_line is not None}
    if any(line.po_line is not None and line.po_line not in old for line in after.lines):
        # Links of every order go one after the other: two orders never both pass the check
        # for one PO line before either is committed (review WP7).
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": PO_LINK_LOCK})
    for line in after.lines:
        if line.po_line is None or line.po_line in old:
            continue
        taken = db.execute(
            select(SupplyOrderLine.id)
            .join(SupplyOrderVersion, SupplyOrderVersion.id == SupplyOrderLine.version_id)
            .where(
                SupplyOrderVersion.valid_to.is_(None),
                SupplyOrderVersion.order_id != order_id,
                SupplyOrderVersion.status != domain.CANCELLED,
                SupplyOrderLine.po_document_id == line.po_line[0],
                SupplyOrderLine.po_stable_row_id == line.po_line[1],
            )
        ).first()
        if taken is not None:
            raise InvalidValue("po_line_taken")
    links = [line.po_line for line in after.lines if line.po_line is not None]
    if len(set(links)) != len(links):
        raise InvalidValue("po_line_taken")


def _store(
    db: Session,
    actor: Actor,
    order: SupplyOrder,
    state: domain.State,
    action: str,
    reason: str,
    created: bool,
    variant: str | None = None,
) -> None:
    now = utc_now()
    version = SupplyOrderVersion(
        order_id=order.id,
        action=action,
        status=state.status,
        container_type_id=state.container_type,
        route_id=state.route,
        eta=state.eta,
        container_count=state.containers,
        origin=MANUAL.kind,
        reason=reason,
        valid_from=now,
        created_by_user_id=actor.user_id,
        created_by_login=actor.login[:64],
    )
    db.add(version)
    db.flush()
    db.add_all(
        SupplyOrderLine(
            version_id=version.id,
            position=position,
            product_id=line.product,
            quantity=line.quantity,
            needed=line.needed,
            recommended=line.recommended,
            unavoidable=line.unavoidable,
            result_id=line.result_id,
            po_document_id=line.po_line[0] if line.po_line else None,
            po_stable_row_id=line.po_line[1] if line.po_line else None,
        )
        for position, line in enumerate(state.lines, start=1)
    )
    db.add_all(
        SupplyOrderContainer(
            version_id=version.id,
            position=position,
            volume=box.volume,
            weight=box.weight,
            volume_cap=box.volume_cap,
            weight_cap=box.weight_cap,
            eta=box.eta,
            parts=[
                {
                    "product_id": str(product),
                    "quantity": format(quantity.normalize(), "f"),
                    "volume": format(volume.normalize(), "f"),
                }
                for (product, quantity), volume in zip(
                    box.parts, box.volumes or (Decimal(0),) * len(box.parts), strict=True
                )
            ],
        )
        for position, box in enumerate(state.boxes, start=1)
    )
    db.flush()
    journal.write(
        db,
        actor,
        module=MODULE,
        action="supply_planner.order_saved",
        object_type="supply_order",
        object_id=order.id,
        details={
            "number": order.number,
            "action": action,
            "status": state.status,
            "lines": len(state.lines),
            "eta": state.eta.isoformat() if state.eta else None,
            "variant": variant,
            "origin": MANUAL.kind,
            "reason": reason,
            "created": created,
        },
    )


def _reason(reason: str) -> str:
    text = reason.strip()
    if not text:
        raise InvalidValue("reason")
    return text[:256]


def create(
    db: Session,
    actor: Actor,
    factory_id: int,
    warehouse_id: int,
    order_week: date,
    state: domain.State,
    reason: str,
) -> int:
    """A new draft of the factory for the warehouse in the order week."""
    text = _reason(reason)
    if order_week.weekday():
        raise InvalidValue("order_week")
    if not any(f.factory_id == factory_id for f in logistics.current_factories(db)):
        raise InvalidValue("factory")
    if not any(w.id == warehouse_id for w in catalog_read.warehouses(db)):
        raise InvalidValue("warehouse")
    try:
        domain.check_change(None, state)
    except domain.Refused as exc:
        raise InvalidValue(str(exc.args[0])) from None
    _check_references(db, factory_id, warehouse_id, state)
    order = SupplyOrder(factory_id=factory_id, warehouse_id=warehouse_id, order_week=order_week)
    db.add(order)
    db.flush()
    _store(db, actor, order, state, "create", text, created=True)
    return order.id


def save(
    db: Session,
    actor: Actor,
    order_id: int,
    state: domain.State,
    action: str,
    reason: str,
    expected_version: int | None = None,
    variant: str | None = None,
) -> Outcome:
    """A new version of the order made by ``action``; ``variant`` — the variant applied (ORD-09).
    ``expected_version`` — the version the user saw: a change made meanwhile by someone else
    refuses this one ("stale"), never silently overwritten."""
    if action not in ACTIONS or action == "create":
        raise InvalidValue("action")
    text = _reason(reason)
    order = db.scalars(
        select(SupplyOrder).where(SupplyOrder.id == order_id).with_for_update()
    ).first()
    if order is None:
        return "missing"
    current = _current_version(db, order.id)
    if current is None:
        return "missing"
    if expected_version is not None and current.id != expected_version:
        raise InvalidValue("stale")
    before = state_of(db, current)
    try:
        if not domain.check_change(before, state):
            return "unchanged"
    except domain.Refused as exc:
        raise InvalidValue(str(exc.args[0])) from None
    _check_references(db, order.factory_id, order.warehouse_id, state, before)
    _check_po_links(db, order.id, before, state)
    current.valid_to = utc_now()
    db.flush()
    _store(db, actor, order, state, action, text, created=False, variant=variant)
    if before.status in domain.INCOMING or state.status in domain.INCOMING:
        # An approved order is a receipt of its pair (D-17): approving, moving its ETA, linking
        # it to a PO, receiving or cancelling it recalculates the pairs of its warehouse.
        recalc.request(
            db, actor, recalc.Scope.of_pairs([(order.factory_id, order.warehouse_id)]), "order"
        )
    return "saved"


def orders_of(
    db: Session, statuses: Sequence[str] = domain.STATUSES
) -> list[tuple[SupplyOrder, SupplyOrderVersion]]:
    """Orders with their current version in the given statuses, the newest first."""
    return [
        (order, version)
        for order, version in db.execute(
            select(SupplyOrder, SupplyOrderVersion)
            .join(SupplyOrderVersion, SupplyOrderVersion.order_id == SupplyOrder.id)
            .where(
                SupplyOrderVersion.valid_to.is_(None),
                SupplyOrderVersion.status.in_(list(statuses)),
            )
            .order_by(SupplyOrder.id.desc())
        ).all()
    ]


def incoming(db: Session, product_id: int, warehouse_id: int) -> list[tuple[date | None, Decimal]]:
    """(ETA, quantity) of the product's lines of approved, ordered or shipped orders for the
    warehouse that are not linked to a PO line: receipts of the calculation (D-17). A frozen
    container brings its part on its own ETA — the order's unless moved (a vessel delayed, T20);
    an order without frozen containers brings the line on the order's ETA."""
    rows = db.execute(
        select(SupplyOrderVersion.id, SupplyOrderVersion.eta, SupplyOrderLine.quantity)
        .join(SupplyOrder, SupplyOrder.id == SupplyOrderVersion.order_id)
        .join(SupplyOrderLine, SupplyOrderLine.version_id == SupplyOrderVersion.id)
        .where(
            SupplyOrderVersion.valid_to.is_(None),
            SupplyOrderVersion.status.in_(sorted(domain.INCOMING)),
            SupplyOrder.warehouse_id == warehouse_id,
            SupplyOrderLine.product_id == product_id,
            SupplyOrderLine.po_document_id.is_(None),
        )
        .order_by(SupplyOrderVersion.eta, SupplyOrder.id)
    ).all()
    found: list[tuple[date | None, Decimal]] = []
    for version_id, eta, quantity in rows:
        parts = [
            (box.eta or eta, amount)
            for box in _boxes(db, version_id)
            for product, amount in box.parts
            if product == product_id
        ]
        found.extend(parts if parts else [(eta, quantity)])
    return found


def move_container(
    db: Session,
    actor: Actor,
    order_id: int,
    position: int,
    eta: date | None,
    reason: str,
    expected_version: int | None = None,
) -> Outcome:
    """One frozen container's own ETA (a vessel delayed, T20; ORD-06): a new version, the history
    kept; None — back to the order's ETA. Its part of the order is then a receipt on that day."""
    order = get(db, order_id)
    if order is None:
        return "missing"
    boxes = list(order.state.boxes)
    if not 1 <= position <= len(boxes):
        raise InvalidValue("container")
    boxes[position - 1] = replace(boxes[position - 1], eta=eta)
    return save(
        db,
        actor,
        order_id,
        replace(order.state, boxes=tuple(boxes)),
        "container_eta",
        reason,
        expected_version,
    )


MAX_PAGE: Final = 500


def orders_page(
    db: Session, offset: int, limit: int
) -> tuple[list[tuple[SupplyOrder, SupplyOrderVersion]], int]:
    """One page of the orders with their current version, the newest first, cut in the database
    (SECURITY_BASELINE §7-8: server-side paging, at most 500 rows); (rows, how many in all)."""
    limit = max(1, min(limit, MAX_PAGE))
    base = (
        select(SupplyOrder, SupplyOrderVersion)
        .join(SupplyOrderVersion, SupplyOrderVersion.order_id == SupplyOrder.id)
        .where(SupplyOrderVersion.valid_to.is_(None))
    )
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = db.execute(
        base.order_by(SupplyOrder.id.desc()).offset(max(0, offset)).limit(limit)
    ).all()
    return [(order, version) for order, version in rows], int(total)


def container_etas(db: Session, version_ids: Sequence[int]) -> dict[int, list[date | None]]:
    """Version -> the own ETA of each of its frozen containers (None — the order's): the history
    of every container's ETA (ORD-06, review WP7 verify)."""
    if not version_ids:
        return {}
    found: dict[int, list[date | None]] = {}
    for version_id, eta in db.execute(
        select(SupplyOrderContainer.version_id, SupplyOrderContainer.eta)
        .where(SupplyOrderContainer.version_id.in_(list(version_ids)))
        .order_by(SupplyOrderContainer.version_id, SupplyOrderContainer.position)
    ).all():
        found.setdefault(version_id, []).append(eta)
    return found
