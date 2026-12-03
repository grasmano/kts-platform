"""Orders and their versions (WP7 slice 1; ORD-04…ORD-06, O04, O05): stored, journalled, never
changed in place. Synthetic data on the world of the run tests (SKU-1 in Main, factory "Plant"
with its default route)."""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core.audit.models import AuditLog
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.models import SupplyOrderLine, SupplyOrderVersion
from app.modules.supply_planner.services import logistics, orders
from tests.integration.test_supply_planner_run import ACTOR, factory, world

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
