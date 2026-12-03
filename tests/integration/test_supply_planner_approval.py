"""Approval checked on the server line by line (WP7 slice 5; ORD-04, D-49, D-61, O10). World of the
run tests at 1 March 2027 08:00 (data read 5 minutes before); SKU-1 and SKU-2 packed at 0.5 m³ and
5 kg, factory MOQ 100 and multiple 24, container "40HC" 60 m³ / 20 000 kg; a line orders 120
(60 m³ — one full container). Current results are
written by hand with the flags and rules each case needs."""

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

import pytest
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app.catalog.models import Product
from app.core.audit.models import AuditLog
from app.core.origin import Origin
from app.integrations.erply.models import StockState
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.models import PlanningResult, PlanningRun
from app.modules.supply_planner.services import approval, logistics, orders, reference, rules, sku
from app.modules.supply_planner.services import run as planning_run
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, NOW, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal
TODAY = date(2027, 3, 1)


def second(db: Session, world: dict[str, int]) -> int:
    found = Product(
        source_system="erply", external_id=2, name="P2", code="SKU-2", brand_external_id=18
    )
    db.add(found)
    db.flush()
    db.add(
        StockState(
            product_id=found.id,
            warehouse_id=world["main"],
            physical=D(0),
            reserved=D(0),
            available=D(0),
            reconstructed_zero=False,
            changed_at=NOW,
            checked_at=NOW,
        )
    )
    return found.id


def results(
    db: Session, world: dict[str, int], rows: dict[int, tuple[list[str], list[str]]]
) -> None:
    """A finished full run: product -> (flags, rules used)."""
    run = PlanningRun(
        trigger="test",
        as_of=TODAY,
        first_week=TODAY,
        algorithm="wp6-4",
        started_at=NOW,
        finished_at=NOW,
        status="done",
        stale=False,
        settings={},
        rules={},
        pairs=len(rows),
    )
    db.add(run)
    db.flush()
    for product, (flags, used) in rows.items():
        db.add(
            PlanningResult(
                run_id=run.id,
                product_id=product,
                warehouse_id=world["main"],
                inputs={},
                inputs_hash="",
                result={"rules_used": used},
                result_hash="",
                deadline=date(2027, 3, 10),
                quantity=D(120),
                flags=flags,
                changes=[],
            )
        )
    db.flush()


def draft(db: Session, world: dict[str, int], products: list[int]) -> int:
    (plant,) = logistics.current_factories(db)
    (route,) = logistics.current_routes(db)
    for product in products:
        sku.save(
            db,
            ACTOR,
            product,
            sku.SkuValues(plant.factory_id, None, None, D("0.5"), D(5), None, None, "active"),
            MANUAL,
            "x",
        )
    _, container = reference.save_container_type(
        db, ACTOR, None, reference.ContainerValues("40HC", D(60), D(20000), None, True), MANUAL, "x"
    )
    state = domain.State(
        domain.DRAFT,
        container,
        route.route_id,
        date(2027, 5, 3),
        tuple(domain.Line(p, D(120)) for p in products),
        1,
    )
    return orders.create(db, ACTOR, plant.factory_id, world["main"], date(2027, 3, 8), state, "x")


@pytest.fixture(autouse=True)
def at_now() -> Iterator[None]:
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        yield


def test_a_ready_order_is_approved(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        results(db, world, {world["product"]: (["risk"], [])})
        order_id = draft(db, world, [world["product"]])
        assert approval.approve(db, ACTOR, order_id, "checked", TODAY) == "saved"
        assert orders.get(db, order_id).state.status == domain.APPROVED  # type: ignore[union-attr]


def test_an_assumption_blocks_until_the_rule_is_set_by_hand(
    engine: Engine, world: dict[str, int]
) -> None:
    """The result uses Q-32-E, never chosen: an assumption — approval refused with the reason
    listed, the draft stays a draft. The administrator sets it by hand: approved (D-61)."""
    with Session(engine) as db:
        results(db, world, {world["product"]: (["assumption"], ["q32_e", "stock_basis"])})
        rules.save(db, ACTOR, "stock_basis", "setting", Origin("manual"), "chosen")
        order_id = draft(db, world, [world["product"]])
        with pytest.raises(approval.Blocked) as refused:
            approval.approve(db, ACTOR, order_id, "x", TODAY)
        assert refused.value.readiness.lines == {world["product"]: ("assumption:q32_e",)}
        assert orders.get(db, order_id).state.status == domain.DRAFT  # type: ignore[union-attr]
        rules.save(db, ACTOR, "q32_e", "deferred", Origin("manual"), "chosen")
        assert approval.approve(db, ACTOR, order_id, "x", TODAY) == "saved"


@pytest.mark.parametrize(
    "flag", ["possible_double_count", "ambiguous_shipment", "allocation_conflict", "calc_error"]
)
def test_a_mark_of_the_needs_blocks(engine: Engine, world: dict[str, int], flag: str) -> None:
    with Session(engine) as db:
        results(db, world, {world["product"]: ([flag], [])})
        order_id = draft(db, world, [world["product"]])
        with pytest.raises(approval.Blocked) as refused:
            approval.approve(db, ACTOR, order_id, "x", TODAY)
    assert refused.value.readiness.lines[world["product"]] == (flag,)


def test_stale_data_of_the_warehouse_blocks(engine: Engine, world: dict[str, int]) -> None:
    """A day later with no new reading: the stock and documents of Main are stale (D-20)."""
    with Session(engine) as db:
        results(db, world, {world["product"]: ([], [])})
        order_id = draft(db, world, [world["product"]])
        with (
            mock.patch.object(planning_run, "utc_now", return_value=NOW + timedelta(days=1)),
            pytest.raises(approval.Blocked) as refused,
        ):
            approval.approve(db, ACTOR, order_id, "x", TODAY)
    assert refused.value.readiness.lines[world["product"]] == ("stale",)


def test_blocked_lines_go_to_a_new_draft_and_the_rest_is_approved(
    engine: Engine, world: dict[str, int]
) -> None:
    """SKU-1 ready, SKU-2 "ambiguous shipment"; together 120 m³ overflow the one container, alone
    SKU-1 fills it: one action — SKU-1 approved in this order, SKU-2 in a new draft of the same
    factory, warehouse and week; both journalled (the overflow of the whole draft refused it,
    review WP7)."""
    with Session(engine) as db:
        other = second(db, world)
        results(db, world, {world["product"]: ([], []), other: (["ambiguous_shipment"], [])})
        order_id = draft(db, world, [world["product"], other])
        outcome, new_id = approval.approve_ready(db, ACTOR, order_id, "approve the ready", TODAY)
        assert outcome == "saved" and new_id is not None
        approved, moved = orders.get(db, order_id), orders.get(db, new_id)
        assert approved is not None and moved is not None
        assert approved.state.status == domain.APPROVED
        assert [line.product for line in approved.state.lines] == [world["product"]]
        assert moved.state.status == domain.DRAFT and moved.order_week == approved.order_week
        assert [line.product for line in moved.state.lines] == [other]
        actions = [
            e.details["action"]
            for e in db.scalars(
                select(AuditLog)
                .where(AuditLog.action == "supply_planner.order_saved")
                .order_by(AuditLog.id)
            ).all()
        ]
    assert actions == ["create", "edit", "create", "approve"]


def test_an_order_without_container_or_with_overflow_is_blocked_whole(
    engine: Engine, world: dict[str, int]
) -> None:
    """One container of 60 m³ holds 120 units; 144 overflow 24: the order is blocked until the
    overflow is answered; without a container type — "no container"."""
    with Session(engine) as db:
        results(db, world, {world["product"]: ([], [])})
        order_id = draft(db, world, [world["product"]])
        order = orders.get(db, order_id)
        assert order is not None
        bigger = domain.State(
            domain.DRAFT,
            order.state.container_type,
            order.state.route,
            order.state.eta,
            (domain.Line(world["product"], D(144)),),
            1,
        )
        orders.save(db, ACTOR, order_id, bigger, "edit", "x")
        with pytest.raises(approval.Blocked) as refused:
            approval.approve_ready(db, ACTOR, order_id, "x", TODAY)
        assert refused.value.readiness.order == ("overflow",)
        orders.save(
            db,
            ACTOR,
            order_id,
            domain.State(domain.DRAFT, None, bigger.route, bigger.eta, bigger.lines, None),
            "edit",
            "x",
        )
        with pytest.raises(approval.Blocked) as refused:
            approval.approve(db, ACTOR, order_id, "x", TODAY)
    assert refused.value.readiness.order == ("no_container",)


def test_quantities_must_keep_moq_and_the_multiple(engine: Engine, world: dict[str, int]) -> None:
    """MOQ 100, multiple 24: 96 is below MOQ, 110 not a whole number of multiples — both blocked;
    120 ready (O02)."""
    with Session(engine) as db:
        results(db, world, {world["product"]: ([], [])})
        order_id = draft(db, world, [world["product"]])
        order = orders.get(db, order_id)
        assert order is not None
        for quantity, reason in ((96, "below_moq"), (110, "not_multiple")):
            state = domain.State(
                domain.DRAFT,
                order.state.container_type,
                order.state.route,
                order.state.eta,
                (domain.Line(world["product"], D(quantity)),),
                1,
            )
            assert approval.readiness(db, orders.with_state(order, state), TODAY).lines == {
                world["product"]: (reason,)
            }


def test_an_incomplete_calculation_blocks_and_a_price_assumption_does_not(
    engine: Engine, world: dict[str, int]
) -> None:
    """The result could not set the reserve ("no_reserve", D-70): blocked. Its only assumption is
    the currency of Erply's price — it prices the order, never blocks it (D-49 p. 4)."""
    with Session(engine) as db:
        results(db, world, {world["product"]: ([], ["erply_price_currency"])})
        db.execute(
            update(PlanningResult).values(
                result={"rules_used": ["erply_price_currency"], "incomplete": ["no_reserve"]}
            )
        )
        order_id = draft(db, world, [world["product"]])
        found = approval.readiness(db, orders.get(db, order_id), TODAY)  # type: ignore[arg-type]
    assert found.lines == {world["product"]: ("incomplete:no_reserve",)}


def test_container_constraints_must_be_confirmed_as_checked(
    engine: Engine, world: dict[str, int]
) -> None:
    """The container type says "at most two coils" — free text the program cannot check: approval
    is refused until the approver confirms it was checked."""
    with Session(engine) as db:
        results(db, world, {world["product"]: ([], [])})
        order_id = draft(db, world, [world["product"]])
        order = orders.get(db, order_id)
        assert order is not None and order.state.container_type is not None
        reference.save_container_type(
            db,
            ACTOR,
            order.state.container_type,
            reference.ContainerValues("40HC", D(60), D(20000), "at most two coils", True),
            MANUAL,
            "x",
        )
        with pytest.raises(approval.Blocked) as refused:
            approval.approve(db, ACTOR, order_id, "x", TODAY)
        assert refused.value.readiness.order == ("constraints_unchecked",)
        # A confirmation of an older text does not count for the new one (review WP7 verify).
        with pytest.raises(approval.Blocked):
            approval.approve(
                db, ACTOR, order_id, "x", TODAY, constraints_seen="at most three coils"
            )
        assert (
            approval.approve(db, ACTOR, order_id, "x", TODAY, constraints_seen="at most two coils")
            == "saved"
        )
