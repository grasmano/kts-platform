"""An approved order is a receipt of the calculation until linked to a PO (WP7 slice 6; D-17, O07,
T16). World of the run tests: SKU-1 in Main, stock 50, sales of 20 a week, run on Monday 1 March
2027."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.integrations.erply.models import PurchaseLine
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.models import RecalcRequest
from app.modules.supply_planner.services import logistics, orders
from app.modules.supply_planner.services import run as planning_run
from tests.integration.test_supply_planner_run import ACTOR, NOW, factory, results, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal
ETA = date(2027, 3, 24)  # Wednesday of the week of 22 March: week 3 of the run


def approved_order(db: Session, world: dict[str, int], status: str = domain.APPROVED) -> int:
    (plant,) = logistics.current_factories(db)
    state = domain.State(domain.DRAFT, None, None, ETA, (domain.Line(world["product"], D(120)),))
    order_id = orders.create(
        db, ACTOR, plant.factory_id, world["main"], date(2027, 3, 1), state, "x"
    )
    orders.save(db, ACTOR, order_id, replace(state, status=domain.APPROVED), "approve", "x")
    return order_id


def incoming_of(engine: Engine, factory: sessionmaker[Session]) -> list[dict[str, object]]:
    (only,) = results(engine, planning_run.run_all(factory, "test", NOW))
    return list(only.result["incoming"])


def test_o07_an_approved_order_is_a_receipt_then_only_its_po(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """Approved 120 with ETA 24 March: the run sees 120 "order" in week 3. The PO is created in
    Erply (120, 24 March) and the line linked to it: the run sees only the PO's 120 — 120 in all,
    not 240 (T16). A draft is no receipt."""
    with Session(engine) as db:
        order_id = approved_order(db, world)
        assert db.query(RecalcRequest).count() >= 1  # approving queued a recalculation
        db.commit()
    found = incoming_of(engine, factory)
    assert [(i["source"], i["week"], i["quantity"]) for i in found] == [("order", 3, "120")]
    with Session(engine) as db:
        db.add(
            PurchaseLine(
                document_id=500,
                stable_row_id=1,
                doc_type="PRCORDER",
                status="PENDING",
                doc_date=date(2027, 3, 1),
                warehouse_external_id=1,
                product_external_id=1,
                amount=D(120),
                delivery_date=ETA,
            )
        )
        order = orders.get(db, order_id)
        assert order is not None
        linked = replace(order.state, lines=(replace(order.state.lines[0], po_line=(500, 1)),))
        orders.save(db, ACTOR, order_id, linked, "po_link", "PO created")
        db.commit()
    found = incoming_of(engine, factory)
    assert [(i["source"], i["quantity"]) for i in found] == [("po", "120")]


def test_a_draft_and_a_cancelled_order_bring_nothing(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        state = domain.State(
            domain.DRAFT, None, None, ETA, (domain.Line(world["product"], D(120)),)
        )
        orders.create(db, ACTOR, plant.factory_id, world["main"], date(2027, 3, 1), state, "x")
        cancelled = approved_order(db, world)
        order = orders.get(db, cancelled)
        assert order is not None
        orders.save(
            db, ACTOR, cancelled, replace(order.state, status=domain.CANCELLED), "cancel", "x"
        )
        db.commit()
    assert incoming_of(engine, factory) == []
