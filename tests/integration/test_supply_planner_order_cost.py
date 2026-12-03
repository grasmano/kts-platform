"""The cost of an order (WP7 slice 4; ORD-08, D-68; O11, T23). World of the run tests: route
"Sea" with 30 days at sea and 0 after the port. Container "40" of 40 m³ and 20 000 kg; SKU-1 and
SKU-2 at 0.5 m³, 5 kg and 100 EUR a unit. Expected values by hand in the docstrings."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.catalog.models import Product
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.services import logistics, order_cost, orders, rates, reference, sku
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal


def setup(db: Session, world: dict[str, int], rate: bool = True) -> int:
    """Both products packed and priced; the container type; the rate 3 000 EUR from 1 January;
    an order of 80 SKU-1 and 40 SKU-2 with ETA 3 May (shipment day 3 April)."""
    (plant,) = logistics.current_factories(db)
    (route,) = logistics.current_routes(db)
    second = Product(
        source_system="erply", external_id=2, name="P2", code="SKU-2", brand_external_id=18
    )
    db.add(second)
    db.flush()
    for product in (world["product"], second.id):
        sku.save(
            db,
            ACTOR,
            product,
            sku.SkuValues(plant.factory_id, None, None, D("0.5"), D(5), None, None, "active"),
            MANUAL,
            "x",
        )
        sku.save_price(db, ACTOR, product, D(100), "EUR", MANUAL, "x")
    _, container = reference.save_container_type(
        db, ACTOR, None, reference.ContainerValues("40", D(40), D(20000), None, True), MANUAL, "x"
    )
    assert container
    if rate:
        rates.save_rate(
            db,
            ACTOR,
            None,
            rates.RateValues(
                route.route_id, container, date(2027, 1, 1), None, D(3000), "EUR", None, True
            ),
            MANUAL,
            "x",
        )
    state = domain.State(
        domain.DRAFT,
        container,
        route.route_id,
        date(2027, 5, 3),
        (domain.Line(world["product"], D(80)), domain.Line(second.id, D(40))),
        2,
    )
    return orders.create(db, ACTOR, plant.factory_id, world["main"], date(2027, 3, 8), state, "x")


def test_o11_freight_of_two_containers_spread_by_volume(
    engine: Engine, world: dict[str, int]
) -> None:
    """O11. SKU-1 takes 80 x 0.5 = 40 m³ — the first container; SKU-2 20 m³ — the second. Two
    containers at 3 000 EUR on 3 April: 6 000; by volume 40 : 20 — 4 000 and 2 000. Goods 8 000 +
    4 000 = 12 000 EUR; the share of freight 6 000 / 18 000 = 33.3 %."""
    with Session(engine) as db:
        order = orders.get(db, setup(db, world))
        assert order is not None
        found = order_cost.cost(db, order)
    assert found.shipment_day == date(2027, 4, 3)
    assert (found.freight.containers, found.freight.total, found.freight.missing) == (
        2,
        D(6000),
        (),
    )
    assert [(x.volume, x.freight, x.goods_eur) for x in found.lines] == [
        (D(40), D(4000), D(8000)),
        (D(20), D(2000), D(4000)),
    ]
    assert found.goods_eur == D(12000) and found.share == D(6000) * 100 / D(18000)


def test_no_rate_is_no_data(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        order = orders.get(db, setup(db, world, rate=False))
        assert order is not None
        found = order_cost.cost(db, order)
    assert found.freight.missing == ("no_rate",) and found.freight.total is None
    assert found.share is None and all(x.freight is None for x in found.lines)
