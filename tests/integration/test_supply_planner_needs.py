"""Confirmed needs from the database (WP6 slice 7; SUP-08a, SP08, D-18): links to Erply lines, a
shipment reaching a linked reservation even after the order stopped reserving, manual allocation,
and the checks of links. Synthetic data; expected values by hand."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from app.catalog import service as catalog_service
from app.catalog.models import Brand, Product, Warehouse
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.integrations.erply.models import SalesLine
from app.modules.supply_planner.domain.needs import Result
from app.modules.supply_planner.services import needs, sku

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")
W10 = date(2027, 3, 8)
D = Decimal


def sale_line(
    doc: int,
    row: int,
    amount: int,
    *,
    reserve: bool,
    bases: list[int] | None = None,
    product: int = 1,
) -> SalesLine:
    return SalesLine(
        document_id=doc,
        stable_row_id=row,
        doc_type="ORDER" if reserve else "INVWAYBILL",
        doc_date=date(2027, 1, 20),
        warehouse_external_id=1,
        product_external_id=product,
        amount=D(amount),
        reserve_goods=reserve,
        base_documents=bases or [],
    )


@pytest.fixture
def world(engine: Engine) -> dict[str, int]:
    with Session(engine) as db:
        db.add(Brand(source_system="erply", external_id=18, name="Brand A"))
        product = Product(
            source_system="erply", external_id=1, name="Heater", code="SKU-1", brand_external_id=18
        )
        other = Product(
            source_system="erply", external_id=2, name="Other", code="SKU-2", brand_external_id=18
        )
        main = Warehouse(source_system="erply", external_id=1, name="Main")
        db.add_all([product, other, main])
        db.flush()
        catalog_service.set_warehouse_role(db, ACTOR, main.id, "planning", MANUAL, "plan")
        from app.modules.supply_planner.services import reference

        reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker", True, (18,), ()), MANUAL, "x"
        )
        db.add_all(
            [
                sale_line(10, 1, 300, reserve=True),  # the chain's order, reserving 300
                sale_line(20, 1, 100, reserve=False, bases=[10]),  # its first shipment
                sale_line(30, 1, 50, reserve=False),  # an unrelated sale
                sale_line(40, 1, 5, reserve=True, product=2),  # another product's reserve
            ]
        )
        db.flush()
        assert (
            needs.save_need(
                db, ACTOR, None, product.id, main.id, W10, D(300), "Chain launch", True, MANUAL, "x"
            )
            == "saved"
        )
        ids = {"product": product.id, "main": main.id}
        db.commit()
    return ids


def result(db: Session, world: dict[str, int], basis: str) -> Result:
    product = next(p for p in sku.module_products(db) if p.id == world["product"])
    warehouse = next(w for w in sku.planning_warehouses(db) if w.id == world["main"])
    return needs.state(db, product, warehouse, basis, date(2027, 3, 1))


def test_a_linked_order_with_a_partial_shipment(engine: Engine, world: dict[str, int]) -> None:
    """SP08 (3): shipped 100, reserved 200; E_rest 0 (available) and 200 (physical); the shipped
    100 is one-off, never in H."""
    with Session(engine) as db:
        (need,) = needs.current_needs(db, world["product"], world["main"])
        assert (
            needs.save_link(
                db, ACTOR, None, need.confirmed_need_id, 10, 1, D(300), True, MANUAL, "order"
            )
            == "saved"
        )
        db.commit()
        available, physical = result(db, world, "available"), result(db, world, "physical")
    assert available.needs[0].rest == D(0) and physical.needs[0].rest == D(200)
    link = physical.needs[0].links[0]
    assert (link.shipped, link.reserved, link.dropped) == (D(100), D(200), D(0))
    assert physical.one_off == {(20, 1): D(100)}


def test_an_order_that_stopped_reserving_still_gets_its_shipments(
    engine: Engine, world: dict[str, int]
) -> None:
    """The order turned into an invoice: no reserve flag any more, all 300 shipped. The shipment
    still reaches the linked line: E_rest 0 with either basis, nothing counted twice."""
    with Session(engine) as db:
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(
            db, ACTOR, None, need.confirmed_need_id, 10, 1, D(300), True, MANUAL, "order"
        )
        db.execute(update(SalesLine).where(SalesLine.document_id == 10).values(reserve_goods=False))
        db.execute(update(SalesLine).where(SalesLine.document_id == 20).values(amount=D(300)))
        db.commit()
        for basis in ("available", "physical"):
            assert result(db, world, basis).needs[0].rest == D(0)


def test_link_checks(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        (need,) = needs.current_needs(db, world["product"], world["main"])
        need_id = need.confirmed_need_id
        with pytest.raises(needs.InvalidValue, match="other_line"):
            needs.save_link(db, ACTOR, None, need_id, 40, 1, D(5), True, MANUAL, "x")
        with pytest.raises(needs.InvalidValue, match="more_than_line"):
            needs.save_link(db, ACTOR, None, need_id, 10, 1, D(301), True, MANUAL, "x")
        assert (
            needs.save_link(db, ACTOR, None, need_id, 999, 1, D(1), True, MANUAL, "x") == "missing"
        )
        needs.save_link(db, ACTOR, None, need_id, 10, 1, D(300), True, MANUAL, "x")
        # The same line cannot be linked a second time, to this need or another.
        needs.save_need(
            db,
            ACTOR,
            None,
            world["product"],
            world["main"],
            W10,
            D(10),
            "Project",
            True,
            MANUAL,
            "x",
        )
        with pytest.raises(needs.InvalidValue, match="line_taken"):
            needs.save_link(db, ACTOR, None, need_id, 10, 1, D(1), True, MANUAL, "x")
        # A sale linked directly counts as shipped in full.
        assert (
            needs.save_link(db, ACTOR, None, need_id, 30, 1, D(50), True, MANUAL, "web order")
            == "saved"
        )
        db.commit()
        links = needs.current_links(db, [need_id])
    assert [(x.document_id, x.is_sale) for x in links] == [(10, False), (30, True)]


def test_a_manual_allocation_and_its_checks(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(300), True, MANUAL, "x")
        assert (
            needs.allocate(db, ACTOR, 20, 1, [((10, 1), D(60))], True, MANUAL, "only 60 was ours")
            == "saved"
        )
        for parts in ([((10, 1), D(101))], [((40, 1), D(1))]):
            with pytest.raises(needs.InvalidValue, match="allocation"):
                needs.allocate(db, ACTOR, 20, 1, parts, True, MANUAL, "x")
        assert (
            needs.allocate(db, ACTOR, 10, 1, [], True, MANUAL, "x") == "missing"
        )  # a reserving line
        db.commit()
        physical = result(db, world, "physical")
    # 60 shipped against the need: E_rest = 300 - 60 = 240 (physical). The shipment holds 100 and
    # its one candidate line has room for all of it: 60 of 100 is an incomplete allocation, so the
    # mark stays (review WP6 verify: one line settles where, not how much).
    assert physical.needs[0].rest == D(240) and physical.needs[0].ambiguous
