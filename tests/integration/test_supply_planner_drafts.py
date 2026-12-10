"""Drafts of orders from the recommendations (WP7 slice 2; ORD-01, ORD-02, ORD-05; O01, O02, O05).

Synthetic current results are written directly — a finished full run with one result per pair —
so every quantity and deadline is chosen by hand. The world of the run tests: SKU-1 in Main,
factory "Plant" with its default route (0 + 10 working days, then 30 days at sea) and a Monday to
Friday calendar."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app.catalog import service as catalog_service
from app.catalog.models import Product, Warehouse
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.models import PlanningResult, PlanningRun
from app.modules.supply_planner.services import drafts, logistics, orders, sku
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal
STARTED = datetime(2027, 3, 1, 8, 0, tzinfo=UTC)


def run_with(db: Session, rows: list[tuple[int, int, Any, date | None, Any]]) -> int:
    """A finished full run whose results are ``(product, warehouse, quantity, deadline,
    needed)``; the unavoidable deficit is 5 everywhere."""
    run = PlanningRun(
        trigger="test",
        as_of=date(2027, 3, 1),
        first_week=date(2027, 3, 1),
        algorithm="wp6-4",
        started_at=STARTED,
        finished_at=STARTED,
        status="done",
        stale=False,
        settings={},
        rules={},
        pairs=len(rows),
    )
    db.add(run)
    db.flush()
    for product, warehouse, quantity, deadline, needed in rows:
        db.add(
            PlanningResult(
                run_id=run.id,
                product_id=product,
                warehouse_id=warehouse,
                inputs={},
                inputs_hash="",
                result={"needed": str(needed), "unavoidable": "5"},
                result_hash="",
                deadline=deadline,
                quantity=D(quantity),
                flags=[],
                changes=[],
            )
        )
    db.flush()
    return run.id


def product(db: Session, external_id: int, factory_id: int | None) -> int:
    found = Product(
        source_system="erply",
        external_id=external_id,
        name=f"P{external_id}",
        code=f"SKU-{external_id}",
        brand_external_id=18,
    )
    db.add(found)
    db.flush()
    sku.save(
        db,
        ACTOR,
        found.id,
        sku.SkuValues(factory_id, None, None, D("0.1"), None, None, None, "active"),
        MANUAL,
        "x",
    )
    return found.id


def second_warehouse(db: Session) -> int:
    found = Warehouse(source_system="erply", external_id=2, name="North")
    db.add(found)
    db.flush()
    catalog_service.set_warehouse_role(db, ACTOR, found.id, "planning", MANUAL, "plan")
    return found.id


def second_factory(db: Session) -> int:
    (plant,) = logistics.current_factories(db)
    _, other = logistics.save_factory(
        db,
        ACTOR,
        None,
        logistics.FactoryValues(plant.manufacturer_id, "Plant 2", None, None, True),
        MANUAL,
        "x",
    )
    assert other
    return other


def test_recommendations_are_grouped_by_factory_warehouse_and_week(
    engine: Engine, world: dict[str, int]
) -> None:
    """O01. Deadlines: SKU-1 Main Wed 10 March, SKU-3 Main Fri 12 March (same factory, same week),
    SKU-4 Main 10 March but of Plant 2, SKU-5 North 10 March, SKU-6 Main 17 March (next week).
    Four drafts: {SKU-1, SKU-3}; {SKU-4}; {SKU-5}; {SKU-6} — week of 8 March for the first three,
    15 March for the last."""
    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        other = second_factory(db)
        north = second_warehouse(db)
        p3 = product(db, 3, plant.factory_id)
        p4 = product(db, 4, other)
        p5 = product(db, 5, plant.factory_id)
        p6 = product(db, 6, plant.factory_id)
        main = world["main"]
        run_with(
            db,
            [
                (world["product"], main, 120, date(2027, 3, 10), 100),
                (p3, main, 48, date(2027, 3, 12), 40),
                (p4, main, 24, date(2027, 3, 10), 20),
                (p5, north, 24, date(2027, 3, 10), 20),
                (p6, main, 24, date(2027, 3, 17), 20),
            ],
        )
        built = drafts.build(db, ACTOR, "from the recommendations")
        assert len(built.created) == 4 and not built.skipped
        found = {
            (o.factory_id, o.warehouse_id, o.order_week): sorted(
                line.product for line in o.state.lines
            )
            for o in (orders.get(db, i) for i in built.created)
            if o is not None
        }
    assert found == {
        (plant.factory_id, main, date(2027, 3, 8)): sorted([world["product"], p3]),
        (other, main, date(2027, 3, 8)): [p4],
        (plant.factory_id, north, date(2027, 3, 8)): [p5],
        (plant.factory_id, main, date(2027, 3, 15)): [p6],
    }


def test_a_line_shows_the_recommendation_and_its_rounding(
    engine: Engine, world: dict[str, int]
) -> None:
    """O02. Needed 100, MOQ 100, multiple 24: recommended 120 — the line orders 120, shows 100
    needed and 20 added by the rounding; the unavoidable deficit 5 for reference; the default
    route; ETA of an order placed on Wed 10 March: 10 working days → Wed 24 March, + 30 days →
    Fri 23 April."""
    with Session(engine) as db:
        run_with(db, [(world["product"], world["main"], 120, date(2027, 3, 10), 100)])
        (order_id,) = drafts.build(db, ACTOR, "x").created
        order = orders.get(db, order_id)
        assert order is not None
        (line,) = order.state.lines
        (route,) = logistics.current_routes(db)
    assert (line.quantity, line.needed, line.rounding, line.unavoidable) == (
        D(120),
        D(100),
        D(20),
        D(5),
    )
    assert order.state.route == route.route_id and order.state.status == domain.DRAFT
    assert order.state.eta == date(2027, 4, 23)


def test_a_recommendation_with_endless_fractions_becomes_a_draft(
    engine: Engine, world: dict[str, int]
) -> None:
    """Owner, UAT of Gate 5: a real calculation gave needed 24.111… and an unavoidable deficit
    1.666… (a week's forecast of 1/9 of a piece); the draft could not be stored (E1000). The
    line keeps them to the six places it stores, half up; the order quantity is untouched."""
    with Session(engine) as db:
        run_id = run_with(
            db, [(world["product"], world["main"], 50, date(2027, 3, 10), "24.111111111111111111")]
        )
        db.execute(
            update(PlanningResult)
            .where(PlanningResult.run_id == run_id)
            .values(result={"needed": "24.1111115555555", "unavoidable": "1.6666666666666666"})
        )
        (order_id,) = drafts.build(db, ACTOR, "x").created
        db.commit()
    with Session(engine) as db:
        order = orders.get(db, order_id)
        assert order is not None
        (line,) = order.state.lines
    assert (line.quantity, line.needed, line.unavoidable) == (
        D(50),
        D("24.111112"),
        D("1.666667"),
    )


def test_recommendations_without_factory_or_deadline_are_named(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        second_factory(db)  # two factories of the maker: no default one
        loose = product(db, 7, None)
        run_with(
            db,
            [
                (world["product"], world["main"], 120, None, 100),
                (loose, world["main"], 24, date(2027, 3, 10), 20),
            ],
        )
        built = drafts.build(db, ACTOR, "x")
    assert built.created == ()
    assert {(s.product_id, s.reason) for s in built.skipped} == {
        (world["product"], "no_deadline"),
        (loose, "no_factory"),
    }


def test_a_product_without_its_own_factory_takes_the_makers_only_one(
    engine: Engine, world: dict[str, int]
) -> None:
    """Owner 10.12.2026: the maker has one active factory, so a product with none of its own goes
    to that factory's draft, with the product that names it."""
    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        loose = product(db, 7, None)
        run_with(
            db,
            [
                (world["product"], world["main"], 120, date(2027, 3, 10), 100),
                (loose, world["main"], 24, date(2027, 3, 10), 20),
            ],
        )
        (order_id,) = drafts.build(db, ACTOR, "x").created
        order = orders.get(db, order_id)
    assert order is not None and order.factory_id == plant.factory_id
    assert sorted(line.product for line in order.state.lines) == sorted([world["product"], loose])


def test_an_existing_order_is_never_overwritten_and_the_change_is_a_suggestion(
    engine: Engine, world: dict[str, int]
) -> None:
    """O05. A draft of 120 is built. A new run recommends 144: building again creates nothing,
    the draft still orders 120 and shows +24. Approved, then a run recommends 48 more in its week:
    the approved order stays 120, the deviation shows 48 needed on top of it."""
    with Session(engine) as db:
        run_with(db, [(world["product"], world["main"], 120, date(2027, 3, 10), 100)])
        (order_id,) = drafts.build(db, ACTOR, "x").created
        run_with(db, [(world["product"], world["main"], 144, date(2027, 3, 10), 130)])
        again = drafts.build(db, ACTOR, "x")
        assert again.created == ()
        assert [(s.reason, s.order_id) for s in again.skipped] == [("in_draft", order_id)]
        order = orders.get(db, order_id)
        assert order is not None and order.state.lines[0].quantity == D(120)
        assert [
            (d.ordered, d.recommended_now, d.difference) for d in drafts.deviations(db, order)
        ] == [(D(120), D(144), D(24))]
        approved = domain.State(
            domain.APPROVED,
            order.state.container_type,
            order.state.route,
            order.state.eta,
            order.state.lines,
        )
        orders.save(db, ACTOR, order_id, approved, "approve", "x")
        run_with(db, [(world["product"], world["main"], 48, date(2027, 3, 10), 40)])
        third = drafts.build(db, ACTOR, "x")
        assert third.created == () and third.kept == (order_id,)
        order = orders.get(db, order_id)
        assert order is not None and order.state.lines[0].quantity == D(120)
        assert [d.difference for d in drafts.deviations(db, order)] == [D(48)]
        assert len(db.scalars(select(PlanningRun)).all()) == 3
