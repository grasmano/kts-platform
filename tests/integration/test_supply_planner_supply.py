"""Incoming goods and the earliest arrival from the database (WP6 slice 8; SUP-09, B06, D-52).
Synthetic data; expected values by hand. The horizon starts on Monday 1 March 2027."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.catalog import service as catalog_service
from app.catalog.models import Brand, Product, Warehouse
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.integrations.erply.models import PurchaseLine
from app.modules.supply_planner.services import logistics, reference, sku, supply

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")
FIRST = date(2027, 3, 1)
D = Decimal


def purchase(
    doc: int,
    row: int,
    doc_type: str,
    amount: int,
    *,
    eta: date | None = None,
    status: str | None = "PENDING",
    bases: list[int] | None = None,
) -> PurchaseLine:
    return PurchaseLine(
        document_id=doc,
        stable_row_id=row,
        doc_type=doc_type,
        status=status,
        doc_date=date(2027, 1, 10),
        warehouse_external_id=1,
        product_external_id=1,
        amount=D(amount),
        delivery_date=eta,
        base_documents=bases or [],
    )


@pytest.fixture
def world(engine: Engine) -> dict[str, int]:
    with Session(engine) as db:
        db.add(Brand(source_system="erply", external_id=18, name="Brand A"))
        product = Product(
            source_system="erply", external_id=1, name="Heater", code="SKU-1", brand_external_id=18
        )
        main = Warehouse(source_system="erply", external_id=1, name="Main")
        db.add_all([product, main])
        db.flush()
        spain = catalog_service.add_manual_warehouse(db, ACTOR, "Spain 3PL", None)
        for w in (main, spain):
            catalog_service.set_warehouse_role(db, ACTOR, w.id, "planning", MANUAL, "plan")
        _, maker = reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker", True, (18,), ()), MANUAL, "x"
        )
        assert maker
        db.add_all(
            [
                purchase(500, 1, "PRCORDER", 100, eta=date(2027, 3, 10)),
                purchase(500, 2, "PRCORDER", 50, eta=date(2027, 3, 24)),
                purchase(600, 1, "PRCWAYBILL", 120, status=None, bases=[500]),
                purchase(501, 1, "PRCORDER", 70, eta=date(2027, 4, 7), status="CLOSED"),
            ]
        )
        _, plant = logistics.save_factory(
            db, ACTOR, None, logistics.FactoryValues(maker, "Plant", None, None, True), MANUAL, "x"
        )
        _, a = logistics.save_port(
            db, ACTOR, None, logistics.PortValues("A", None, True), MANUAL, "x"
        )
        _, b = logistics.save_port(
            db, ACTOR, None, logistics.PortValues("B", None, True), MANUAL, "x"
        )
        assert plant and a and b
        ids = {
            "product": product.id,
            "main": main.id,
            "spain": spain.id,
            "plant": plant,
            "maker": maker,
            "a": a,
            "b": b,
        }
        db.commit()
    return ids


def facts(db: Session, world: dict[str, int], warehouse: str) -> tuple[object, object]:
    product = next(p for p in sku.module_products(db) if p.id == world["product"])
    found = next(w for w in sku.planning_warehouses(db) if w.id == world[warehouse])
    return product, found


def test_b06_open_quantities_of_purchase_orders(engine: Engine, world: dict[str, int]) -> None:
    """Ordered 100 (ETA 10 March) and 50 (24 March); the waybill brought 120: 30 open in week 3.
    A closed order is not incoming."""
    with Session(engine) as db:
        product, main = facts(db, world, "main")
        found = supply.incoming(db, product, main, FIRST, 8)  # type: ignore[arg-type]
    assert [(i.ref, i.week, i.quantity) for i in found] == [((500, 2), 3, D(30))]


def test_a_warehouse_without_erply_gets_manual_inbounds(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        assert (
            supply.save_inbound(
                db,
                ACTOR,
                None,
                world["product"],
                world["spain"],
                date(2027, 3, 17),
                D(25),
                True,
                MANUAL,
                "container",
            )
            == "saved"
        )
        with pytest.raises(supply.InvalidValue, match="erply_warehouse"):
            supply.save_inbound(
                db,
                ACTOR,
                None,
                world["product"],
                world["main"],
                date(2027, 3, 17),
                D(25),
                True,
                MANUAL,
                "x",
            )
        with pytest.raises(supply.InvalidValue, match="quantity"):
            supply.save_inbound(
                db,
                ACTOR,
                None,
                world["product"],
                world["spain"],
                date(2027, 3, 17),
                D(0),
                True,
                MANUAL,
                "x",
            )
        db.commit()
        product, spain = facts(db, world, "spain")
        found = supply.incoming(db, product, spain, FIRST, 8)  # type: ignore[arg-type]
    assert [(i.source, i.week, i.quantity) for i in found] == [("manual", 2, D(25))]


def test_the_earliest_arrival_names_what_is_missing(engine: Engine, world: dict[str, int]) -> None:
    today = date(2027, 1, 4)
    with Session(engine) as db:
        # The maker's only factory is the product's default one (owner 10.12.2026).
        assert supply.earliest_arrival(db, world["product"], world["main"], today).missing == (
            "no_route",
        )
        # A second active factory: no default is guessed.
        logistics.save_factory(
            db,
            ACTOR,
            None,
            logistics.FactoryValues(world["maker"], "Plant 2", None, None, True),
            MANUAL,
            "x",
        )
        assert supply.earliest_arrival(db, world["product"], world["main"], today).missing == (
            "no_factory",
        )
        sku.save(
            db,
            ACTOR,
            world["product"],
            sku.SkuValues(world["plant"], None, None, None, None, None, None, "active"),
            MANUAL,
            "x",
        )
        assert supply.earliest_arrival(db, world["product"], world["main"], today).missing == (
            "no_route",
        )
        logistics.save_route(
            db,
            ACTOR,
            None,
            logistics.RouteValues(
                world["plant"],
                world["a"],
                world["b"],
                world["main"],
                "Sea",
                True,
                True,
                (2, 10, None, 35, 5, 2, 0),
            ),
            MANUAL,
            "x",
        )
        assert supply.earliest_arrival(db, world["product"], world["main"], today).missing == (
            "no_days:to_port",
            "no_calendar",
        )
        logistics.save_route(
            db,
            ACTOR,
            logistics.current_routes(db)[0].route_id,
            logistics.RouteValues(
                world["plant"],
                world["a"],
                world["b"],
                world["main"],
                "Sea",
                True,
                True,
                (2, 10, 3, 35, 5, 2, 0),
            ),
            MANUAL,
            "x",
        )
        logistics.save_calendar(db, ACTOR, world["plant"], (1, 2, 3, 4, 5), [], MANUAL, "x")
        found = supply.earliest_arrival(db, world["product"], world["main"], today)
    # The calendar test's route: order Monday 4 January 2027 -> 6 March 2027.
    assert (found.day, found.missing) == (date(2027, 3, 6), ())
