"""Orders and their versions (WP7 slice 1; ORD-04…ORD-06, O04, O05): stored, journalled, never
changed in place. Synthetic data on the world of the run tests (SKU-1 in Main, factory "Plant"
with its default route)."""

import threading
import time
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core.audit.models import AuditLog
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.models import SupplyOrderLine, SupplyOrderVersion
from app.modules.supply_planner.services import logistics, orders, reference, sku
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal
WEEK = date(2027, 3, 15)


def draft(db: Session, world: dict[str, int], quantity: int = 120) -> tuple[int, domain.State]:
    (plant,) = logistics.current_factories(db)
    (route,) = logistics.current_routes(db)
    state = domain.State(
        domain.DRAFT,
        None,
        route.route_id,
        date(2027, 5, 3),
        (domain.Line(world["product"], D(quantity), D(100), D(120)),),
    )
    order_id = orders.create(
        db, ACTOR, plant.factory_id, world["main"], WEEK, state, "from the recommendations"
    )
    return order_id, state


def test_an_order_is_created_with_its_number_lines_and_journal(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        order_id, state = draft(db, world)
        found = orders.get(db, order_id)
        assert found is not None
        assert found.number == f"SP-{order_id:06d}"
        assert found.state == state and found.version.action == "create"
        (entry,) = db.scalars(
            select(AuditLog).where(AuditLog.action == "supply_planner.order_saved")
        ).all()
        assert entry.details["number"] == found.number and entry.details["created"] is True
        assert entry.details["lines"] == 1


def test_every_action_adds_a_version_and_an_approved_order_stays_as_approved(
    engine: Engine, world: dict[str, int]
) -> None:
    """Draft 120 → edited to 144 → approved. Editing the approved order is refused; its lines stay
    144. Reopened (reason), edited to 168, approved again: four versions after creation, every
    one with its lines, the approved one still 144."""
    with Session(engine) as db:
        order_id, state = draft(db, world)
        more = replace(state, lines=(replace(state.lines[0], quantity=D(144)),))
        assert orders.save(db, ACTOR, order_id, more, "edit", "chain asked more") == "saved"
        approved = replace(more, status=domain.APPROVED)
        assert orders.save(db, ACTOR, order_id, approved, "approve", "checked") == "saved"
        changed = replace(approved, lines=(replace(state.lines[0], quantity=D(168)),))
        with pytest.raises(orders.InvalidValue, match="not_editable"):
            orders.save(db, ACTOR, order_id, changed, "edit", "x")
        reopened = replace(approved, status=domain.DRAFT)
        assert orders.save(db, ACTOR, order_id, reopened, "reopen", "new sales") == "saved"
        again = replace(changed, status=domain.DRAFT)
        assert orders.save(db, ACTOR, order_id, again, "edit", "x") == "saved"
        assert (
            orders.save(db, ACTOR, order_id, replace(again, status=domain.APPROVED), "approve", "x")
            == "saved"
        )
        versions = orders.history(db, order_id)
        assert [v.action for v in versions] == [
            "approve",
            "edit",
            "reopen",
            "approve",
            "edit",
            "create",
        ]
        first_approval = versions[3]
        (line,) = db.scalars(
            select(SupplyOrderLine).where(SupplyOrderLine.version_id == first_approval.id)
        ).all()
        assert line.quantity == D(144)
        assert sum(1 for v in versions if v.valid_to is None) == 1


def test_the_same_state_again_adds_nothing(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        order_id, state = draft(db, world)
        assert orders.save(db, ACTOR, order_id, state, "edit", "x") == "unchanged"
        assert len(orders.history(db, order_id)) == 1


def test_a_change_made_meanwhile_refuses_the_older_one(
    engine: Engine, world: dict[str, int]
) -> None:
    """Two planners opened version 1; the first saves 144, the second — who still saw version 1 —
    is refused (it would overwrite 144 unseen)."""
    with Session(engine) as db:
        order_id, state = draft(db, world)
        seen = orders.get(db, order_id).version.id  # type: ignore[union-attr]
        first = replace(state, lines=(replace(state.lines[0], quantity=D(144)),))
        assert orders.save(db, ACTOR, order_id, first, "edit", "x", seen) == "saved"
        second = replace(state, lines=(replace(state.lines[0], quantity=D(96)),))
        with pytest.raises(orders.InvalidValue, match="stale"):
            orders.save(db, ACTOR, order_id, second, "edit", "x", seen)


def test_references_and_reasons_are_checked(engine: Engine, world: dict[str, int]) -> None:
    """A container type that does not exist, a route of another warehouse, a product outside the
    module, an empty reason, a week not starting on Monday: refused, nothing stored."""
    with Session(engine) as db:
        order_id, state = draft(db, world)
        for bad, name in (
            (replace(state, container_type=999), "container_type"),
            (replace(state, route=999), "route"),
            (replace(state, lines=(domain.Line(999, D(1)),)), "product"),
        ):
            with pytest.raises(orders.InvalidValue, match=name):
                orders.save(db, ACTOR, order_id, bad, "edit", "x")
        with pytest.raises(orders.InvalidValue, match="reason"):
            orders.save(db, ACTOR, order_id, state, "edit", "  ")
        (plant,) = logistics.current_factories(db)
        with pytest.raises(orders.InvalidValue, match="order_week"):
            orders.create(db, ACTOR, plant.factory_id, world["main"], date(2027, 3, 16), state, "x")
        assert len(db.scalars(select(SupplyOrderVersion)).all()) == 1


def test_the_eta_keeps_its_history(engine: Engine, world: dict[str, int]) -> None:
    """Approved with ETA 3 May; moved to 17 May, then 24 May: three ETAs in the versions, the
    newest current (ORD-06)."""
    with Session(engine) as db:
        order_id, state = draft(db, world)
        approved = replace(state, status=domain.APPROVED)
        orders.save(db, ACTOR, order_id, approved, "approve", "x")
        for day in (date(2027, 5, 17), date(2027, 5, 24)):
            orders.save(db, ACTOR, order_id, replace(approved, eta=day), "eta", "factory moved it")
        etas = [v.eta for v in orders.history(db, order_id)]
        assert etas == [date(2027, 5, 24), date(2027, 5, 17), date(2027, 5, 3), date(2027, 5, 3)]


def test_a_product_of_another_factory_is_refused(engine: Engine, world: dict[str, int]) -> None:
    """SKU-9 belongs to "Plant 2": it cannot be added to an order of "Plant" (review WP7)."""
    from app.catalog.models import Product

    with Session(engine) as db:
        order_id, state = draft(db, world)
        (plant,) = logistics.current_factories(db)
        _, other = logistics.save_factory(
            db,
            ACTOR,
            None,
            logistics.FactoryValues(plant.manufacturer_id, "Plant 2", None, None, True),
            MANUAL,
            "x",
        )
        foreign = Product(
            source_system="erply", external_id=9, name="P9", code="SKU-9", brand_external_id=18
        )
        db.add(foreign)
        db.flush()
        sku.save(
            db,
            ACTOR,
            foreign.id,
            sku.SkuValues(other, None, None, None, None, None, None, "active"),
            MANUAL,
            "x",
        )
        with pytest.raises(orders.InvalidValue, match="other_factory"):
            orders.save(
                db,
                ACTOR,
                order_id,
                replace(state, lines=(*state.lines, domain.Line(foreign.id, D(24)))),
                "edit",
                "x",
            )


def test_a_container_type_taken_off_later_never_stops_receiving(
    engine: Engine, world: dict[str, int]
) -> None:
    """Approved with "40HC"; the type is then made inactive: the order is still ordered and
    received (it was refused: the type was checked again on every version)."""
    with Session(engine) as db:
        _, container = reference.save_container_type(
            db,
            ACTOR,
            None,
            reference.ContainerValues("40HC", D(60), D(20000), None, True),
            MANUAL,
            "x",
        )
        assert container
        order_id, state = draft(db, world)
        with_type = replace(state, container_type=container)
        orders.save(db, ACTOR, order_id, with_type, "edit", "x")
        orders.save(db, ACTOR, order_id, replace(with_type, status=domain.APPROVED), "approve", "x")
        reference.save_container_type(
            db,
            ACTOR,
            container,
            reference.ContainerValues("40HC", D(60), D(20000), None, False),
            MANUAL,
            "x",
        )
        for status, action in (
            (domain.ORDERED, "order"),
            (domain.SHIPPED, "ship"),
            (domain.RECEIVED, "receive"),
        ):
            assert (
                orders.save(db, ACTOR, order_id, replace(with_type, status=status), action, "x")
                == "saved"
            )


def test_two_orders_linking_one_po_line_go_one_after_the_other(
    engine: Engine, world: dict[str, int]
) -> None:
    """Orders A and B approved; A links PO 500/1 and holds its transaction; B links the same line.
    B waits for the lock of PO links, then sees A's link: refused (both passed, review WP7)."""
    with Session(engine) as db:
        first, state = draft(db, world)
        approved = replace(state, status=domain.APPROVED)
        orders.save(db, ACTOR, first, approved, "approve", "x")
        (plant,) = logistics.current_factories(db)
        second = orders.create(
            db, ACTOR, plant.factory_id, world["main"], date(2027, 3, 22), state, "x"
        )
        orders.save(db, ACTOR, second, approved, "approve", "x")
        db.commit()
    linked = replace(approved, lines=(replace(approved.lines[0], po_line=(500, 1)),))
    holder = Session(engine)
    assert orders.save(holder, ACTOR, first, linked, "po_link", "x") == "saved"
    outcome: list[object] = []

    def other() -> None:
        with Session(engine) as db:
            try:
                outcome.append(orders.save(db, ACTOR, second, linked, "po_link", "x"))
                db.commit()
            except orders.InvalidValue as exc:
                outcome.append(exc)

    worker = threading.Thread(target=other)
    worker.start()
    time.sleep(0.5)
    assert worker.is_alive()  # waiting for the lock of PO links
    holder.commit()
    holder.close()
    worker.join(10)
    assert len(outcome) == 1 and isinstance(outcome[0], orders.InvalidValue)
