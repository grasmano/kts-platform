"""Acceptance of WP6 not covered elsewhere (SP05, B02) and the run's performance. The world and its
hand calculation are those of ``test_supply_planner_run``."""

import time
from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.catalog import service as catalog_service
from app.catalog.models import Brand, Product, Warehouse
from app.core import settings_store
from app.integrations.erply.models import SalesLine, StockState
from app.modules.supply_planner.models import PlanningResult
from app.modules.supply_planner.services import reference
from app.modules.supply_planner.services import run as planning_run
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, NOW, factory, results, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]
D = Decimal


def test_sp05_the_stock_basis_changes_the_calculation_and_is_an_assumption(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """Physical 80, reserved 30. Available (default): I_0 = 50 -> 168 as in the run test.
    Physical: I_0 = 80 -> J'_6 = 80 - 140 = -60, window -60 … -120 -> 120, a multiple of 24 above
    the MOQ of 100 -> 120. The rule stays an assumption (Q-07) until KTS confirms it."""
    with Session(engine) as db:
        db.execute(update(StockState).values(physical=D(80), reserved=D(30), available=D(50)))
        db.commit()
    (available,) = results(engine, planning_run.run_all(factory, "test", NOW))
    assert available.quantity == D(168) and "stock_basis" in available.result["assumptions"]
    with Session(engine) as db:
        settings_store.change(db, ACTOR, "supply_planner.stock_basis", "physical", None)
        db.commit()
    (physical,) = results(engine, planning_run.run_all(factory, "test", NOW))
    assert physical.quantity == D(120) and physical.result["opening"] == "80"


def test_b02_a_repeated_synchronisation_does_not_change_demand(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """Base is not connected (D-04); the same Erply lines read again are the same lines (E02):
    the same inputs and the same result."""
    (first,) = results(engine, planning_run.run_all(factory, "test", NOW))
    with Session(engine) as db:
        db.execute(update(SalesLine).values(synced_at=NOW + timedelta(hours=1)))
        db.commit()
    (again,) = results(engine, planning_run.run_all(factory, "test", NOW))
    assert (again.inputs_hash, again.result_hash) == (first.inputs_hash, first.result_hash)


def test_performance_of_a_run(engine: Engine, factory: sessionmaker[Session]) -> None:
    """60 products x 2 planning warehouses, two years of weekly sales each (12 480 lines): the run
    goes pair by pair; it must end well within the nightly window. The bound is generous for a
    loaded development machine; the measured time is printed for the report."""
    with Session(engine) as db:
        db.add(Brand(source_system="erply", external_id=18, name="Brand A"))
        warehouses = [Warehouse(source_system="erply", external_id=w, name=f"W{w}") for w in (1, 2)]
        products = [
            Product(
                source_system="erply",
                external_id=i,
                name=f"P{i}",
                code=f"P{i}",
                brand_external_id=18,
            )
            for i in range(1, 61)
        ]
        db.add_all([*warehouses, *products])
        db.flush()
        for w in warehouses:
            catalog_service.set_warehouse_role(db, ACTOR, w.id, "planning", MANUAL, "plan")
        catalog_service.set_document_class(db, ACTOR, "INVWAYBILL", "demand", MANUAL, "x")
        reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker", True, (18,), ()), MANUAL, "x"
        )
        first = date(2025, 3, 4)
        db.add_all(
            SalesLine(
                document_id=p * 1000 + i,
                stable_row_id=w,
                doc_type="INVWAYBILL",
                doc_date=first + timedelta(weeks=i),
                warehouse_external_id=w,
                product_external_id=p,
                amount=D(5 + (i % 7)),
            )
            for p in range(1, 61)
            for w in (1, 2)
            for i in range(104)
        )
        db.commit()
    started = time.perf_counter()
    run_id = planning_run.run_all(factory, "test", NOW)
    seconds = time.perf_counter() - started
    print(f"\nPERF run of 120 pairs: {seconds:.1f} s")
    with Session(engine) as db:
        count = len(
            db.scalars(select(PlanningResult.id).where(PlanningResult.run_id == run_id)).all()
        )
    assert count == 120
    assert seconds < 600
