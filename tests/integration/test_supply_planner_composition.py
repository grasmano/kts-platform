"""The containers of an order (WP7 slice 3; ORD-03, D-36; O03, T21, T22). World of the run tests;
SKU-1 packed at 0.5 m³ and 5 kg a unit, factory multiple 24; container "40HC" of 60 m³ and
20 000 kg. Expected layouts are worked out by hand in the docstrings."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.core import settings_store
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.domain.composition import Part
from app.modules.supply_planner.services import (
    composition,
    drafts,
    logistics,
    orders,
    reference,
    sku,
)
from tests.integration.test_supply_planner_drafts import run_with
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal
WEEK = date(2027, 3, 8)


def packed(db: Session, world: dict[str, int]) -> int:
    """SKU-1 at 0.5 m³ and 5 kg; the container type, set as the default; its id."""
    (plant,) = logistics.current_factories(db)
    sku.save(
        db,
        ACTOR,
        world["product"],
        sku.SkuValues(plant.factory_id, None, None, D("0.5"), D(5), None, None, "active"),
        MANUAL,
        "x",
    )
    _, container = reference.save_container_type(
        db, ACTOR, None, reference.ContainerValues("40HC", D(60), D(20000), None, True), MANUAL, "x"
    )
    assert container
    settings_store.change(db, ACTOR, "supply_planner.default_container_type", str(container), None)
    return container


def order_of(
    db: Session, world: dict[str, int], container: int, quantity: int, count: int, week: date = WEEK
) -> int:
    (plant,) = logistics.current_factories(db)
    state = domain.State(
        domain.DRAFT,
        container,
        None,
        date(2027, 5, 3),
        (domain.Line(world["product"], D(quantity)),),
        count,
    )
    return orders.create(db, ACTOR, plant.factory_id, world["main"], week, state, "x")


def test_a_draft_gets_as_many_containers_as_its_lines_need(
    engine: Engine, world: dict[str, int]
) -> None:
    """Recommended 150 units: 120 fill the first container by volume (5 x 24), 30 the second —
    the draft is made with 2 containers, nothing overflows."""
    with Session(engine) as db:
        packed(db, world)
        run_with(db, [(world["product"], world["main"], 150, date(2027, 3, 10), 140)])
        (order_id,) = drafts.build(db, ACTOR, "x").created
        order = orders.get(db, order_id)
        assert order is not None and order.state.containers == 2
        found = composition.layout(db, order)
    assert found is not None and not found.overflow
    assert [c.parts for c in found.containers] == [
        (Part(world["product"], D(120)),),
        (Part(world["product"], D(30)),),
    ]
    assert [c.volume_pct for c in found.containers] == [D(100), D(25)]


def test_an_overflow_is_answered_with_another_container(
    engine: Engine, world: dict[str, int]
) -> None:
    """One container, 150 units: 30 overflow. "Another container": a new version with 2, the
    30 in the second container."""
    with Session(engine) as db:
        container = packed(db, world)
        order_id = order_of(db, world, container, 150, 1)
        order = orders.get(db, order_id)
        assert order is not None
        assert composition.layout(db, order).overflow == (Part(world["product"], D(30)),)  # type: ignore[union-attr]
        assert composition.add_container(db, ACTOR, order_id, "one more") == "saved"
        order = orders.get(db, order_id)
        assert order is not None and order.state.containers == 2
        found = composition.layout(db, order)
    assert found is not None and not found.overflow and len(found.containers) == 2


def test_an_overflow_moved_to_the_next_window_makes_its_draft(
    engine: Engine, world: dict[str, int]
) -> None:
    """One container, 150 units: the 30 that overflow move to a new draft for the week of 15 March
    (1 container); this draft keeps 120."""
    with Session(engine) as db:
        container = packed(db, world)
        order_id = order_of(db, world, container, 150, 1)
        outcome, taken_by = composition.move_overflow(db, ACTOR, order_id, "next window")
        assert outcome == "saved" and taken_by is not None and taken_by != order_id
        source, target = orders.get(db, order_id), orders.get(db, taken_by)
    assert source is not None and target is not None
    assert source.state.lines[0].quantity == D(120)
    assert target.order_week == date(2027, 3, 15) and target.state.status == domain.DRAFT
    assert [(line.product, line.quantity) for line in target.state.lines] == [
        (world["product"], D(30))
    ]
    assert target.state.containers == 1 and target.state.eta == date(2027, 5, 10)


def test_an_overflow_moved_joins_the_existing_draft_of_the_next_window(
    engine: Engine, world: dict[str, int]
) -> None:
    """The next week already has a draft with 10 of SKU-1: it takes the 30 — 40."""
    with Session(engine) as db:
        container = packed(db, world)
        order_id = order_of(db, world, container, 150, 1)
        next_id = order_of(db, world, container, 10, 1, date(2027, 3, 15))
        _, taken_by = composition.move_overflow(db, ACTOR, order_id, "next window")
        target = orders.get(db, next_id)
    assert taken_by == next_id and target is not None
    assert target.state.lines[0].quantity == D(40)


def test_an_approved_order_moves_nothing(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        container = packed(db, world)
        order_id = order_of(db, world, container, 150, 1)
        order = orders.get(db, order_id)
        assert order is not None
        orders.save(
            db, ACTOR, order_id, replace(order.state, status=domain.APPROVED), "approve", "x"
        )
        with pytest.raises(orders.InvalidValue, match="not_editable"):
            composition.move_overflow(db, ACTOR, order_id, "x")


def test_moving_the_overflow_waits_for_an_edit_of_the_next_draft(
    engine: Engine, world: dict[str, int]
) -> None:
    """A planner raises the next week's 10 of SKU-1 to 20 and holds the transaction; another
    moves the 30 that overflow this draft. The move waits for the lock of both drafts, then adds
    to what is there: 20 + 30 = 50 (it would have written 10 + 30 over the edit, review WP7)."""
    import threading
    import time

    with Session(engine) as db:
        container = packed(db, world)
        order_id = order_of(db, world, container, 150, 1)
        next_id = order_of(db, world, container, 10, 1, date(2027, 3, 15))
        db.commit()
    holder = Session(engine)
    target = orders.get(holder, next_id)
    assert target is not None
    raised = (replace(target.state.lines[0], quantity=D(20)),)
    orders.save(holder, ACTOR, next_id, replace(target.state, lines=raised), "edit", "x")
    outcome: list[object] = []

    def move() -> None:
        with Session(engine) as db:
            outcome.append(composition.move_overflow(db, ACTOR, order_id, "next window")[0])
            db.commit()

    worker = threading.Thread(target=move)
    worker.start()
    time.sleep(0.5)
    assert worker.is_alive()
    holder.commit()
    holder.close()
    worker.join(20)
    assert outcome == ["saved"]
    with Session(engine) as db:
        assert orders.get(db, next_id).state.lines[0].quantity == D(50)  # type: ignore[union-attr]
