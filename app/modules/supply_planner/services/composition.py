"""The containers of an order (WP7 slice 3; ORD-03, D-36, O03): its lines laid by the pure
``domain.composition``, and the two explicit answers to an overflow — another container, or the
rest moved to the draft of the next order window.

A line's unit volume and weight are the product's package (Q-27: the package of one unit) — its
own, else Erply's (``sku.effective``, owner 10.12.2026) — its split step the effective multiple
(product, else factory); its urgency the week of risk and the cover of the result it came from.
Without a container type, or one without volume or payload, there is no layout: "no data",
nothing substituted.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy.orm import Session

from app.core.audit.journal import Actor
from app.modules.supply_planner.domain import composition as domain
from app.modules.supply_planner.domain import orders as order_domain
from app.modules.supply_planner.models import ContainerTypeVersion, FactoryVersion, PlanningResult
from app.modules.supply_planner.services import orders, sku
from app.modules.supply_planner.services.versioning import Outcome, current_version

ZERO: Final = Decimal(0)


def spec_of(db: Session, container_type_id: int | None) -> domain.Spec | None:
    if container_type_id is None:
        return None
    found = current_version(db, ContainerTypeVersion, "container_type_id", container_type_id)
    if found is None or not found.active or found.volume_m3 <= 0 or found.max_weight_kg <= 0:
        return None
    return domain.Spec(found.volume_m3, found.max_weight_kg)


def items_of(db: Session, factory_id: int, lines: Sequence[order_domain.Line]) -> list[domain.Item]:
    factory = current_version(db, FactoryVersion, "factory_id", factory_id)
    found: list[domain.Item] = []
    for line in lines:
        row = sku.current(db, line.product)
        rule = sku.order_rule(row, factory)
        package = sku.effective_of(db, line.product)
        result = db.get(PlanningResult, line.result_id) if line.result_id is not None else None
        cover = (result.result or {}).get("cover_weeks") if result is not None else None
        found.append(
            domain.Item(
                line.product,
                line.quantity,
                package.volume,
                package.weight,
                rule.multiple,
                result.risk_week if result is not None else None,
                Decimal(str(cover)) if cover is not None else None,
            )
        )
    return found


def freeze(
    found: domain.Layout, spec: domain.Spec, items: Sequence[domain.Item]
) -> tuple[order_domain.Box, ...]:
    """The layout as approved: what each container holds, the volume of each part, the volume
    and weight taken and the capacity then — it never changes afterwards (ORD-05)."""
    unit = {item.product: item.unit_volume or Decimal(0) for item in items}
    return tuple(
        order_domain.Box(
            tuple((part.product, part.quantity) for part in container.parts),
            container.volume,
            container.weight,
            spec.volume,
            spec.weight,
            None,
            tuple(part.quantity * unit[part.product] for part in container.parts),
        )
        for container in found.containers
    )


def frozen_layout(boxes: Sequence[order_domain.Box]) -> domain.Layout:
    """An approved order's containers as frozen: no overflow, nothing re-laid by later changes of
    packages, multiples or container types."""
    return domain.Layout(
        tuple(
            domain.Container(
                tuple(domain.Part(product, quantity) for product, quantity in box.parts),
                box.volume,
                box.weight,
                box.volume * 100 / box.volume_cap,
                box.weight * 100 / box.weight_cap,
                box.volume_cap - box.volume,
                box.weight_cap - box.weight,
            )
            for box in boxes
        ),
        (),
        (),
        (),
    )


def layout(db: Session, order: orders.Order) -> domain.Layout | None:
    """The order's lines in its containers; None — no container type with volume and payload.
    An approved order shows its frozen containers; a draft is laid live."""
    if order.state.boxes:
        return frozen_layout(order.state.boxes)
    spec = spec_of(db, order.state.container_type)
    if spec is None:
        return None
    return domain.compose(
        items_of(db, order.factory_id, order.state.lines), spec, order.state.containers
    )


def needed(db: Session, factory_id: int, state: order_domain.State) -> int | None:
    """How many containers the lines need with no overflow; None — no layout possible."""
    spec = spec_of(db, state.container_type)
    if spec is None:
        return None
    count = domain.needed_containers(items_of(db, factory_id, state.lines), spec)
    return count or None


def add_container(
    db: Session, actor: Actor, order_id: int, reason: str, expected_version: int | None = None
) -> Outcome:
    """The overflow answered with one more container."""
    order = orders.get(db, order_id)
    if order is None:
        return "missing"
    count = (order.state.containers or 0) + 1
    return orders.save(
        db,
        actor,
        order_id,
        replace(order.state, containers=count),
        "edit",
        reason,
        expected_version,
    )


def _draft_of_week(db: Session, order: orders.Order, week: date) -> orders.Order | None:
    for found, _version in orders.orders_of(db, [order_domain.DRAFT]):
        if (found.factory_id, found.warehouse_id, found.order_week) == (
            order.factory_id,
            order.warehouse_id,
            week,
        ):
            return orders.get(db, found.id)
    return None


def move_overflow(
    db: Session, actor: Actor, order_id: int, reason: str, expected_version: int | None = None
) -> tuple[Outcome, int | None]:
    """The overflow answered by moving it to the next order window: the lines of this draft give
    up what does not fit, the draft of the same factory and warehouse for the next week takes it
    (made if there is none). Both drafts are locked first and saved against the versions read
    under the lock: an edit made meanwhile refuses the move (review WP7). (outcome, the order
    that took it)."""
    order = orders.get(db, order_id)
    if order is None:
        return "missing", None
    week = order.order_week + timedelta(weeks=1)
    target = _draft_of_week(db, order, week)
    orders.lock(db, [order_id] + ([target.id] if target is not None else []))
    order = orders.get(db, order_id)
    if order is None:
        return "missing", None
    if expected_version is not None and order.version.id != expected_version:
        raise orders.InvalidValue("stale")
    if order.state.status != order_domain.DRAFT:
        raise orders.InvalidValue("not_editable")
    # The target is the draft locked, read again by its id; a change of it meanwhile — or a
    # draft that appeared while none was locked — makes the move stale (review WP7 verify).
    if target is None:
        if _draft_of_week(db, order, week) is not None:
            raise orders.InvalidValue("stale")
    else:
        target = orders.get(db, target.id)
        if target is None or target.state.status != order_domain.DRAFT:
            raise orders.InvalidValue("stale")
    found = layout(db, order)
    if found is None or not found.overflow:
        return "unchanged", None
    moved = {part.product: part.quantity for part in found.overflow}
    kept = tuple(
        replace(line, quantity=line.quantity - moved.get(line.product, ZERO))
        for line in order.state.lines
        if line.quantity - moved.get(line.product, ZERO) > 0
    )
    outcome = orders.save(
        db, actor, order_id, replace(order.state, lines=kept), "edit", reason, order.version.id
    )
    taken = {line.product: line for line in order.state.lines}
    if target is None:
        lines = tuple(
            order_domain.Line(product, quantity, result_id=taken[product].result_id)
            for product, quantity in sorted(moved.items())
        )
        state = order_domain.State(
            order_domain.DRAFT,
            order.state.container_type,
            order.state.route,
            order.state.eta + timedelta(weeks=1) if order.state.eta else None,
            lines,
        )
        state = replace(state, containers=needed(db, order.factory_id, state))
        new_id = orders.create(db, actor, order.factory_id, order.warehouse_id, week, state, reason)
        return outcome, new_id
    merged = {line.product: line for line in target.state.lines}
    for product, quantity in moved.items():
        if product in merged:
            merged[product] = replace(merged[product], quantity=merged[product].quantity + quantity)
        else:
            merged[product] = order_domain.Line(
                product, quantity, result_id=taken[product].result_id
            )
    own = [line.product for line in target.state.lines]
    orders.save(
        db,
        actor,
        target.id,
        replace(
            target.state,
            lines=tuple(merged[p] for p in own + sorted(p for p in merged if p not in own)),
        ),
        "edit",
        reason,
        target.version.id,
    )
    return outcome, target.id
