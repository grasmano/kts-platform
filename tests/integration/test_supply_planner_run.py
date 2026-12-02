"""The planning run end to end (WP6 slice 11; SUP-13, SP06, SP09, SP11, B07, D-47, D-49). Synthetic
data; every expected value by hand. The run is on Monday 1 March 2027, 10:00 in Tallinn.

Sales of 20 a week over the 8 weeks before; no plan, so w = 1 and F = 20 a week (N = 8). Stock
50: J = 30, 10, -10, … (both Q-32 rules "deferred"). Ordering on 1 March: ten working days 1-12
March, the sea stage from 13 March, 30 days -> 12 April, week 6 = a_min. J'_5 = -70, J'_6 = -90 ->
order week 6; window 4: J' = -90 … -150 -> Q = 150; MOQ 100 (the factory's), multiple 24 -> 168.
Deadline: arrival by Monday 12 April -> order on 1 March. Risk from week 2, before a_min:
"deadline missed"; unmet before a_min at most 70 (week 5)."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.catalog import service as catalog_service
from app.catalog.models import Brand, Product, Warehouse
from app.core import settings_store
from app.core.audit.journal import Actor
from app.core.db import create_session_factory
from app.core.jobs.models import JobRun
from app.core.origin import Origin
from app.integrations.erply.models import DatasetFreshness, PurchaseLine, SalesLine, StockState
from app.modules.supply_planner.models import PlanningResult, PlanningRun
from app.modules.supply_planner.services import logistics, recalc, reference, rules, sku
from app.modules.supply_planner.services import run as planning_run
from app.worker import build_registry

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")
NOW = datetime(2027, 3, 1, 8, 0, tzinfo=UTC)
D = Decimal


@pytest.fixture
def factory(app_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(app_engine)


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
        catalog_service.set_warehouse_role(db, ACTOR, main.id, "planning", MANUAL, "plan")
        catalog_service.set_document_class(db, ACTOR, "INVWAYBILL", "demand", MANUAL, "x")
        _, maker = reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker", True, (18,), ()), MANUAL, "x"
        )
        assert maker
        _, plant = logistics.save_factory(
            db,
            ACTOR,
            None,
            logistics.FactoryValues(maker, "Plant", D(100), D(24), True),
            MANUAL,
            "x",
        )
        _, a = logistics.save_port(
            db, ACTOR, None, logistics.PortValues("A", None, True), MANUAL, "x"
        )
        _, b = logistics.save_port(
            db, ACTOR, None, logistics.PortValues("B", None, True), MANUAL, "x"
        )
        assert plant and a and b
        logistics.save_calendar(db, ACTOR, plant, (1, 2, 3, 4, 5), [], MANUAL, "x")
        logistics.save_route(
            db,
            ACTOR,
            None,
            logistics.RouteValues(plant, a, b, main.id, "Sea", True, True, (0, 10, 0, 30, 0, 0, 0)),
            MANUAL,
            "x",
        )
        sku.save(
            db,
            ACTOR,
            product.id,
            sku.SkuValues(plant, None, None, D("0.134"), None, None, None, "active"),
            MANUAL,
            "x",
        )
        sku.save_in_warehouse(
            db,
            ACTOR,
            product.id,
            main.id,
            sku.WarehouseValues(None, "units", D(0), None, None, None),
            MANUAL,
            "x",
        )
        settings_store.change(db, ACTOR, "supply_planner.history_weeks", "8", None)
        for i in range(8):
            db.add(
                SalesLine(
                    document_id=100 + i,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=date(2027, 1, 5) + timedelta(weeks=i),
                    warehouse_external_id=1,
                    product_external_id=1,
                    amount=D(20),
                )
            )
        db.add(
            StockState(
                product_id=product.id,
                warehouse_id=main.id,
                physical=D(50),
                reserved=D(0),
                available=D(50),
                reconstructed_zero=False,
                changed_at=NOW,
                checked_at=NOW,
            )
        )
        for dataset in ("catalog", "stock", "sales", "purchases"):
            db.add(
                DatasetFreshness(
                    dataset=dataset, last_success_at=NOW - timedelta(minutes=5), account="123456"
                )
            )
        ids = {"product": product.id, "main": main.id}
        db.commit()
    return ids


def results(engine: Engine, run_id: int) -> list[PlanningResult]:
    with Session(engine) as db:
        return list(db.scalars(select(PlanningResult).where(PlanningResult.run_id == run_id)).all())


def test_a_run_calculates_stores_and_is_reproducible(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    first = planning_run.run_all(factory, "test", NOW)
    (only,) = results(engine, first)
    result = only.result
    assert (only.quantity, only.deadline) == (D(168), date(2027, 3, 1))
    assert (result["a_min"], result["order_week"], result["needed"]) == (
        "2027-04-12",
        "2027-04-12",
        "150",
    )
    assert (result["unavoidable"], result["missed_deadline"]) == ("70", True)
    assert only.risk_week == date(2027, 3, 15)
    assert {"assumption", "missed_deadline", "risk"} <= set(only.flags)
    # No confirmed need in the world: Q-32-E is not engaged, Q-32-F is (review WP6 core).
    assert "q32_f" in result["assumptions"] and "stock_basis" in result["assumptions"]
    assert "q32_e" not in result["assumptions"]
    # SP06: the same inputs give the same snapshot and the same result.
    second = planning_run.run_all(factory, "test", NOW)
    (again,) = results(engine, second)
    assert (again.inputs_hash, again.result_hash) == (only.inputs_hash, only.result_hash)
    with Session(engine) as db:
        runs = db.scalars(select(PlanningRun).order_by(PlanningRun.id)).all()
    assert [r.status for r in runs] == ["done", "done"]
    assert runs[0].results_hash == runs[1].results_hash and runs[0].pairs == 1


def test_sp09_confirmed_rules_lift_the_assumption_mark(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    confirmed = Origin("confirmed", "KTS purchasing", date(2027, 2, 1))
    with Session(engine) as db:
        for rule in rules.RULES:
            rules.save(db, ACTOR, rule.code, rule.values[0], confirmed, "confirmed in writing")
        db.commit()
    (only,) = results(engine, planning_run.run_all(factory, "test", NOW))
    assert "assumption" not in only.flags and only.result["assumptions"] == []


def test_b07_a_moved_eta_and_a_closer_deadline_are_marked(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    with Session(engine) as db:
        db.add(
            PurchaseLine(
                document_id=500,
                stable_row_id=1,
                doc_type="PRCORDER",
                status="PENDING",
                doc_date=date(2027, 2, 1),
                warehouse_external_id=1,
                product_external_id=1,
                amount=D(500),
                delivery_date=date(2027, 3, 24),
            )
        )
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        db.execute(update(PurchaseLine).values(delivery_date=date(2027, 4, 23)))
        db.commit()
    (moved,) = results(engine, planning_run.run_all(factory, "test", NOW))
    assert "eta_moved" in moved.changes and "deadline_earlier" in moved.changes


def test_sp11_the_tick_queues_a_recalculation_only_when_out_of_date(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    with Session(engine) as db:
        assert planning_run.out_of_date(db, NOW) == "no_run"
    planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        assert planning_run.out_of_date(db, NOW) is None
        recalc.request(db, ACTOR, recalc.Scope.all(), "test")
        assert planning_run.out_of_date(db, NOW) == "requested"
        job = planning_run.tick(db, NOW)
        assert planning_run.tick(db, NOW) == job  # one queued job for repeated asks
        db.commit()
    planning_run.run_all(factory, "test", NOW + timedelta(minutes=1))
    with Session(engine) as db:
        assert planning_run.out_of_date(db, NOW + timedelta(minutes=1)) is None
        db.execute(
            update(DatasetFreshness)
            .where(DatasetFreshness.dataset == "stock")
            .values(last_success_at=NOW + timedelta(minutes=30))
        )
        assert planning_run.out_of_date(db, NOW + timedelta(minutes=31)) == "new_data"
        db.rollback()
        assert planning_run.out_of_date(db, NOW + timedelta(days=1)) == "new_day"
        settings_store.change(db, ACTOR, "supply_planner.order_window_weeks", "6", None)
        assert planning_run.out_of_date(db, NOW + timedelta(minutes=2)) == "settings"
        queued = db.scalars(select(JobRun).where(JobRun.job_type == planning_run.JOB)).all()
    assert len(queued) == 1


def test_the_worker_knows_the_recalculation() -> None:
    assert build_registry().get(planning_run.JOB) is not None
