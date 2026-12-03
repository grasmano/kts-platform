"""Findings of the WP7 review (docs/reviews/2026-12-03-wp7.md): the approved layout frozen, a
container's own ETA, freight only for what is laid. The world of the approval tests: SKU-1 and
SKU-2 at 0.5 m³ and 5 kg, container "40HC" 60 m³ / 20 000 kg, MOQ 100, multiple 24."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.modules.supply_planner.services import (
    approval,
    composition,
    logistics,
    order_cost,
    orders,
    rates,
    sku,
)
from tests.integration.test_supply_planner_approval import TODAY, at_now, draft, results, second
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, factory, world

pytestmark = pytest.mark.db

__all__ = ["at_now", "factory", "world"]

D = Decimal


def approved(db: Session, world: dict[str, int], products: list[int]) -> int:
    results(db, world, {p: ([], []) for p in products})
    order_id = draft(db, world, products)
    order = orders.get(db, order_id)
    assert order is not None
    orders.save(db, ACTOR, order_id, replace(order.state, containers=len(products)), "edit", "x")
    assert approval.approve(db, ACTOR, order_id, "x", TODAY) == "saved"
    return order_id


def test_the_approved_layout_is_frozen(engine: Engine, world: dict[str, int]) -> None:
    """Approved: 120 units of 0.5 m³ — one container full, 60 m³. The package becomes 1 m³: the
    approved order still shows one container of 60 m³, no overflow (it showed 60 units
    overflowing without a new version, ORD-05)."""
    with Session(engine) as db:
        order_id = approved(db, world, [world["product"]])
        (plant,) = logistics.current_factories(db)
        sku.save(
            db,
            ACTOR,
            world["product"],
            sku.SkuValues(plant.factory_id, None, None, D(1), D(5), None, None, "active"),
            MANUAL,
            "x",
        )
        order = orders.get(db, order_id)
        assert order is not None and len(order.state.boxes) == 1
        found = composition.layout(db, order)
    assert found is not None and not found.overflow
    (only,) = found.containers
    assert (only.volume, only.volume_pct) == (D(60), D(100))


def test_a_container_has_its_own_eta(engine: Engine, world: dict[str, int]) -> None:
    """Two containers approved (SKU-1, SKU-2), ETA 3 May. The vessel of the second is delayed to
    10 May: a version "container_eta"; SKU-1 still arrives on 3 May, SKU-2 on 10 May (T20)."""
    with Session(engine) as db:
        other = second(db, world)
        order_id = approved(db, world, [world["product"], other])
        assert (
            orders.move_container(db, ACTOR, order_id, 2, date(2027, 5, 10), "vessel late")
            == "saved"
        )
        assert orders.history(db, order_id)[0].action == "container_eta"
        assert orders.incoming(db, world["product"], world["main"]) == [(date(2027, 5, 3), D(120))]
        assert orders.incoming(db, other, world["main"]) == [(date(2027, 5, 10), D(120))]
        order = orders.get(db, order_id)
        assert order is not None
        with pytest.raises(orders.InvalidValue, match="boxes"):
            orders.save(
                db,
                ACTOR,
                order_id,
                replace(order.state, boxes=order.state.boxes[:1]),
                "edit",
                "x",
            )


def test_what_overflows_pays_no_freight(engine: Engine, world: dict[str, int]) -> None:
    """One container of 60 m³; SKU-1 120 units (60 m³) laid, SKU-2 120 units overflowing. Rate
    3 000 EUR: all of it on SKU-1, nothing on SKU-2, the estimate marked incomplete (it gave
    SKU-2 a part of the one container's freight)."""
    with Session(engine) as db:
        other = second(db, world)
        results(db, world, {world["product"]: ([], []), other: ([], [])})
        order_id = draft(db, world, [world["product"], other])
        order = orders.get(db, order_id)
        assert order is not None and order.state.container_type is not None
        rates.save_rate(
            db,
            ACTOR,
            None,
            rates.RateValues(
                order.state.route,  # type: ignore[arg-type]
                order.state.container_type,
                date(2027, 1, 1),
                None,
                D(3000),
                "EUR",
                None,
                True,
            ),
            MANUAL,
            "x",
        )
        found = order_cost.cost(db, order)
    assert found.freight.total == D(3000) and found.incomplete == ("overflow",)
    by_product = {x.product: x.freight for x in found.lines}
    assert by_product == {world["product"]: D(3000), other: None}
