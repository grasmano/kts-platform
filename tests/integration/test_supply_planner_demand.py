"""Demand history from the database (WP6 slice 4; SUP-05, B05, B09, SP12): Erply lines with the
class of their document type, one-off marks, the stock history as business dates, outages.
Synthetic data; expected weeks by hand (4 January 2027 is a Monday; Tallinn is UTC+2 in winter)."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import Engine, delete
from sqlalchemy.orm import Session

from app.catalog import service as catalog_service
from app.catalog.models import Brand, Product, Warehouse
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.integrations.erply.models import SalesLine, StockHistory
from app.modules.supply_planner.domain.demand import Availability
from app.modules.supply_planner.models import RecalcRequest
from app.modules.supply_planner.services import demand, recalc, reference, sku

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")
W1, W2, W3 = date(2027, 1, 4), date(2027, 1, 11), date(2027, 1, 18)
TODAY = date(2027, 2, 1)


def line(
    document: int, row: int, doc_type: str, day: date, amount: int, warehouse: int = 1
) -> SalesLine:
    return SalesLine(
        document_id=document,
        stable_row_id=row,
        doc_type=doc_type,
        doc_date=day,
        warehouse_external_id=warehouse,
        product_external_id=1,
        amount=Decimal(amount),
    )


@pytest.fixture
def world(engine: Engine) -> dict[str, int]:
    with Session(engine) as db:
        db.add(Brand(source_system="erply", external_id=18, name="Brand A"))
        product = Product(
            source_system="erply", external_id=1, name="Heater", code="SKU-1", brand_external_id=18
        )
        main = Warehouse(source_system="erply", external_id=1, name="Main")
        spain = catalog_service.add_manual_warehouse(db, ACTOR, "Spain 3PL", None)
        db.add_all([product, main])
        db.flush()
        for warehouse in (main, spain):
            catalog_service.set_warehouse_role(db, ACTOR, warehouse.id, "planning", MANUAL, "plan")
        reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker", True, (18,), ()), MANUAL, "x"
        )
        db.add_all(
            [
                line(100, 1, "INVWAYBILL", date(2027, 1, 5), 100),  # retail chain
                line(101, 1, "CASHINVOICE", date(2027, 1, 6), 10),  # e-commerce
                line(102, 1, "INVWAYBILL", date(2027, 1, 12), 500),  # one-off below
                line(103, 1, "MOVEMENT", date(2027, 1, 12), 40),  # a transfer
                line(104, 1, "NEWTYPE", date(2027, 1, 19), 7),  # no class yet
                line(105, 1, "INVWAYBILL", date(2027, 1, 20), 3, warehouse=2),  # another warehouse
            ]
        )
        db.flush()
        for doc_type, doc_class in (
            ("INVWAYBILL", "demand"),
            ("CASHINVOICE", "demand"),
            ("MOVEMENT", "transfer"),
        ):
            catalog_service.set_document_class(db, ACTOR, doc_type, doc_class, MANUAL, "x")
        # Stock read from 6 January 10:00 local; zero from Monday 11 January 08:00 local to
        # Monday 18 January 00:00 local exactly; 2 units since.
        db.add_all(
            [
                StockHistory(
                    product_id=product.id,
                    warehouse_id=main.id,
                    physical=Decimal(3),
                    reserved=Decimal(0),
                    reconstructed_zero=False,
                    valid_from=datetime(2027, 1, 6, 8, 0, tzinfo=UTC),
                    valid_to=datetime(2027, 1, 11, 6, 0, tzinfo=UTC),
                ),
                StockHistory(
                    product_id=product.id,
                    warehouse_id=main.id,
                    physical=Decimal(0),
                    reserved=Decimal(0),
                    reconstructed_zero=True,
                    valid_from=datetime(2027, 1, 11, 6, 0, tzinfo=UTC),
                    valid_to=datetime(2027, 1, 17, 22, 0, tzinfo=UTC),
                ),
                StockHistory(
                    product_id=product.id,
                    warehouse_id=main.id,
                    physical=Decimal(2),
                    reserved=Decimal(0),
                    reconstructed_zero=False,
                    valid_from=datetime(2027, 1, 17, 22, 0, tzinfo=UTC),
                    valid_to=None,
                ),
            ]
        )
        db.execute(delete(RecalcRequest))
        ids = {"product": product.id, "main": main.id, "spain": spain.id}
        db.commit()
    return ids


def facts(db: Session, world: dict[str, int]) -> tuple[object, object, object]:
    product = next(p for p in sku.module_products(db) if p.id == world["product"])
    warehouses = {w.id: w for w in sku.planning_warehouses(db)}
    return product, warehouses[world["main"]], warehouses[world["spain"]]


def test_the_history_of_a_product_in_a_warehouse(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        assert demand.mark_line(db, ACTOR, 102, 1, True, MANUAL, "chain launch") == "saved"
        db.commit()
        product, main, _spain = facts(db, world)
        weeks = demand.history(db, product, main, W1, W3)  # type: ignore[arg-type]
    assert [(w.week, w.regular, w.one_off, w.availability) for w in weeks] == [
        # 100 + 10 from two channels; stock read from 6 January: availability unknown.
        (W1, Decimal(110), Decimal(0), Availability.UNKNOWN),
        # The one-off 500 apart, the transfer of 40 not demand; the stock was zero from Monday
        # 08:00 — but it had 3 units on Monday morning, so the week counts as available.
        (W2, Decimal(0), Decimal(500), Availability.AVAILABLE),
        # The type without a class is not demand; the line of warehouse 2 is not this warehouse's.
        (W3, Decimal(0), Decimal(0), Availability.AVAILABLE),
    ]


def test_a_week_without_stock_from_its_first_hour(engine: Engine, world: dict[str, int]) -> None:
    """Zero exactly from Monday 11 January 00:00 local (10 January 22:00 UTC) to Monday 18 January
    00:00 local: week 2 is without the product (B09)."""
    with Session(engine) as db:
        rows = db.query(StockHistory).order_by(StockHistory.valid_from).all()
        rows[0].valid_to = rows[1].valid_from = datetime(2027, 1, 10, 22, 0, tzinfo=UTC)
        db.commit()
        product, main, _spain = facts(db, world)
        weeks = demand.history(db, product, main, W2, W2)  # type: ignore[arg-type]
    assert weeks[0].availability is Availability.WITHOUT


def test_a_warehouse_without_erply_has_no_erply_lines(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        product, _main, spain = facts(db, world)
        weeks = demand.history(db, product, spain, W1, W3)  # type: ignore[arg-type]
    assert all(w.regular == w.one_off == Decimal(0) for w in weeks)
    assert all(w.availability is Availability.UNKNOWN for w in weeks)


def test_an_outage_of_the_past_and_its_checks(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        product, main, _spain = facts(db, world)
        args = (db, ACTOR, None, world["product"], world["main"])
        assert (
            demand.save_outage(*args, W1, date(2027, 1, 10), True, MANUAL, "no stock", TODAY)
            == "saved"
        )
        for start, end, name in (
            (date(2027, 1, 10), W1, "period"),
            (W1, date(2027, 2, 2), "future"),
        ):
            with pytest.raises(demand.InvalidValue, match=name):
                demand.save_outage(*args, start, end, True, MANUAL, "x", TODAY)
        db.commit()
        weeks = demand.history(db, product, main, W1, W1)  # type: ignore[arg-type]
        pending = [r.scope for r in recalc.pending(db)]
    assert weeks[0].availability is Availability.WITHOUT
    # The product has no factory yet: the whole module is recalculated.
    assert pending == [{"all": True, "factories": [], "pairs": []}]


def test_a_mark_needs_an_existing_line(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        assert demand.mark_line(db, ACTOR, 999, 1, True, MANUAL, "x") == "missing"
        assert demand.mark_line(db, ACTOR, 102, 1, True, MANUAL, "x") == "saved"
        assert demand.mark_line(db, ACTOR, 102, 1, True, MANUAL, "x") == "unchanged"
        assert demand.mark_line(db, ACTOR, 102, 1, False, MANUAL, "mistake") == "saved"
        db.commit()
        assert demand.one_off_marks(db) == {(102, 1): False}
