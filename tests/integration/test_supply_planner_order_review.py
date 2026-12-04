"""Findings of the WP7 review (docs/reviews/2026-12-03-wp7.md): the approved layout frozen, a
container's own ETA, freight only for what is laid. The world of the approval tests: SKU-1 and
SKU-2 at 0.5 m³ and 5 kg, container "40HC" 60 m³ / 20 000 kg, MOQ 100, multiple 24."""

import secrets
from dataclasses import replace
from datetime import date
from decimal import Decimal
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.integrations.erply.models import PurchaseLine
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.services import (
    approval,
    composition,
    logistics,
    order_cost,
    orders,
    rates,
    reference,
    rules,
    sku,
)
from tests.integration.conftest import make_person, post_form, sign_in
from tests.integration.test_supply_planner_approval import TODAY, at_now, draft, results, second
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, factory, world

pytestmark = pytest.mark.db

__all__ = ["at_now", "factory", "world"]

D = Decimal


def approved(db: Session, world: dict[str, int], products: list[int]) -> int:
    results(db, world, {p: ([], []) for p in products})
    order_id = draft(db, world, products)
    order = orders.get(db, order_id)
    assert order is not None
    orders.save(db, ACTOR, order_id, replace(order.state, containers=len(products)), "edit", "x")
    assert approval.approve(db, ACTOR, order_id, "x", TODAY) == "saved"
    return order_id


def test_the_approved_layout_is_frozen(engine: Engine, world: dict[str, int]) -> None:
    """Approved: 120 units of 0.5 m³ — one container full, 60 m³. The package becomes 1 m³: the
    approved order still shows one container of 60 m³, no overflow (it showed 60 units
    overflowing without a new version, ORD-05)."""
    with Session(engine) as db:
        order_id = approved(db, world, [world["product"]])
        (plant,) = logistics.current_factories(db)
        sku.save(
            db,
            ACTOR,
            world["product"],
            sku.SkuValues(plant.factory_id, None, None, D(1), D(5), None, None, "active"),
            MANUAL,
            "x",
        )
        order = orders.get(db, order_id)
        assert order is not None and len(order.state.boxes) == 1
        found = composition.layout(db, order)
    assert found is not None and not found.overflow
    (only,) = found.containers
    assert (only.volume, only.volume_pct) == (D(60), D(100))


def test_a_container_has_its_own_eta(engine: Engine, world: dict[str, int]) -> None:
    """Two containers approved (SKU-1, SKU-2), ETA 3 May. The vessel of the second is delayed to
    10 May: a version "container_eta"; SKU-1 still arrives on 3 May, SKU-2 on 10 May (T20)."""
    with Session(engine) as db:
        other = second(db, world)
        order_id = approved(db, world, [world["product"], other])
        assert (
            orders.move_container(db, ACTOR, order_id, 2, date(2027, 5, 10), "vessel late")
            == "saved"
        )
        assert orders.history(db, order_id)[0].action == "container_eta"
        assert orders.incoming(db, world["product"], world["main"]) == [(date(2027, 5, 3), D(120))]
        assert orders.incoming(db, other, world["main"]) == [(date(2027, 5, 10), D(120))]
        order = orders.get(db, order_id)
        assert order is not None
        with pytest.raises(orders.InvalidValue, match="boxes"):
            orders.save(
                db,
                ACTOR,
                order_id,
                replace(order.state, boxes=order.state.boxes[:1]),
                "edit",
                "x",
            )


def test_what_overflows_pays_no_freight(engine: Engine, world: dict[str, int]) -> None:
    """One container of 60 m³; SKU-1 120 units (60 m³) laid, SKU-2 120 units overflowing. Rate
    3 000 EUR: all of it on SKU-1, nothing on SKU-2, the estimate marked incomplete (it gave
    SKU-2 a part of the one container's freight)."""
    with Session(engine) as db:
        other = second(db, world)
        results(db, world, {world["product"]: ([], []), other: ([], [])})
        order_id = draft(db, world, [world["product"], other])
        order = orders.get(db, order_id)
        assert order is not None and order.state.container_type is not None
        rates.save_rate(
            db,
            ACTOR,
            None,
            rates.RateValues(
                order.state.route,  # type: ignore[arg-type]
                order.state.container_type,
                date(2027, 1, 1),
                None,
                D(3000),
                "EUR",
                None,
                True,
            ),
            MANUAL,
            "x",
        )
        found = order_cost.cost(db, order)
    assert found.freight.total == D(3000) and found.incomplete == ("overflow",)
    by_product = {x.product: x.freight for x in found.lines}
    assert by_product == {world["product"]: D(3000), other: None}


# --- the verify review (docs/reviews/2026-12-03-wp7-verify.md) --------------------------------


def test_an_order_approved_through_the_form_lives_on_through_the_forms(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    """Approved through the form (its layout frozen); then through the forms: the order's ETA,
    the container's ETA, reopened, approved again, ordered, linked to PO 500/1, shipped — and,
    with its container type taken off, received. Every step a version (each was refused with
    "boxes" or "one_change": the forms dropped the frozen containers)."""
    with Session(engine) as db:
        # Every rule set by hand: the real recalculation each approval makes at once (D-41) leaves
        # nothing that blocks the second approval.
        for definition in rules.RULES:
            rules.save(db, ACTOR, definition.code, definition.values[0], MANUAL, "chosen")
        results(db, world, {world["product"]: ([], [])})
        order_id = draft(db, world, [world["product"]])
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
                delivery_date=date(2027, 5, 3),
            )
        )
        db.commit()
    sign_in(client, make_person(engine, app, "boss", ("supply_planner.approver",)))
    base = f"/supply-planner/orders/{order_id}"

    def send(path: str, **fields: str) -> int:
        with Session(engine) as db:
            version = str(orders.get(db, order_id).version.id)  # type: ignore[union-attr]
        data = {"reason": "step", "submission": secrets.token_urlsafe(24), "version": version}
        return int(post_form(client, base, f"{base}{path}", {**data, **fields}).status_code)

    assert send("/approve") in (200, 303)
    with Session(engine) as db:
        assert len(orders.get(db, order_id).state.boxes) == 1  # type: ignore[union-attr]
    assert send("/eta", eta="2027-05-10") in (200, 303)
    assert send("/containers/eta", position="1", eta="2027-05-17") in (200, 303)
    assert send("/status", status="draft") in (200, 303)
    assert send("/approve") in (200, 303)
    assert send("/status", status="ordered") in (200, 303)
    assert send(
        "/po-link", product_id=str(world["product"]), document_id="500", stable_row_id="1"
    ) in (200, 303)
    assert send("/status", status="shipped") in (200, 303)
    with Session(engine) as db:
        order = orders.get(db, order_id)
        assert order is not None and order.state.container_type is not None
        reference.save_container_type(
            db,
            ACTOR,
            order.state.container_type,
            reference.ContainerValues("40HC", D(60), D(20000), None, False),
            MANUAL,
            "x",
        )
        db.commit()
    assert send("/status", status="received") in (200, 303)
    with Session(engine) as db:
        actions = [v.action for v in reversed(orders.history(db, order_id))]
        final = orders.get(db, order_id)
    assert actions == [
        "create",
        "approve",
        "eta",
        "container_eta",
        "reopen",
        "approve",
        "order",
        "po_link",
        "ship",
        "receive",
    ]
    assert final is not None and final.state.status == domain.RECEIVED
    assert final.state.lines[0].po_line == (500, 1) and len(final.state.boxes) == 1


def test_the_layout_frozen_is_the_one_judged_ready(engine: Engine, world: dict[str, int]) -> None:
    """The package grows from 0.5 to 1 m³ while the approval runs, after its readiness was
    judged: the frozen layout is still the judged one — 120 units in one container, none lost
    from the receipts (it froze 48 and lost 72)."""
    with Session(engine) as db:
        results(db, world, {world["product"]: ([], [])})
        order_id = draft(db, world, [world["product"]])
        real = approval.readiness
        (plant,) = logistics.current_factories(db)

        def judged_then_changed(*args: object, **kwargs: object) -> object:
            found = real(*args, **kwargs)  # type: ignore[arg-type]
            sku.save(
                db,
                ACTOR,
                world["product"],
                sku.SkuValues(plant.factory_id, None, None, D(1), D(5), None, None, "active"),
                MANUAL,
                "x",
            )
            return found

        with mock.patch.object(approval, "readiness", judged_then_changed):
            assert approval.approve(db, ACTOR, order_id, "x", TODAY) == "saved"
        order = orders.get(db, order_id)
        assert order is not None
        (box,) = order.state.boxes
        assert box.parts == ((world["product"], D(120)),)
        assert orders.incoming(db, world["product"], world["main"]) == [(date(2027, 5, 3), D(120))]


def test_a_route_with_a_stage_without_days_is_no_data(
    engine: Engine, world: dict[str, int]
) -> None:
    """The route's sea stage has no days: its lead time is "no data", not the route's class."""
    from app.modules.supply_planner.services import order_origin

    with Session(engine) as db:
        order_id = draft(db, world, [world["product"]])
        (route,) = logistics.current_routes(db)
        logistics.save_route(
            db,
            ACTOR,
            route.route_id,
            logistics.RouteValues(
                route.factory_id,
                route.port_from_id,
                route.port_to_id,
                route.warehouse_id,
                "Sea",
                True,
                True,
                (0, 10, 0, None, 0, 0, 0),
            ),
            MANUAL,
            "x",
        )
        found = order_origin.origins(db, orders.get(db, order_id))  # type: ignore[arg-type]
    origin = found[world["product"]]
    assert (origin.lead_time, origin.moq, origin.moq_value, origin.multiple_value) == (
        "no_data",
        "manual",
        D(100),
        D(24),
    )


def test_the_card_shows_each_container_freight_and_eta_history(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    """Two containers approved, ETA 3 May (shipped 3 April): rate 3 000 EUR until 30 April, 4 000
    from 1 May. The second container's ETA moves to 3 June, then 10 June (shipped 11 May, 4 000):
    the card shows 7 000 EUR as 3000 + 4000 (it showed "2 x 3000"), and the history shows
    container 2 on 10 June in the newest version and on 3 June in the one before (review WP7
    verify 2, 3)."""
    with Session(engine) as db:
        other = second(db, world)
        order_id = approved(db, world, [world["product"], other])
        order = orders.get(db, order_id)
        assert order is not None and order.state.route and order.state.container_type
        for start, end, amount in (
            (date(2027, 1, 1), date(2027, 4, 30), 3000),
            (date(2027, 5, 1), None, 4000),
        ):
            rates.save_rate(
                db,
                ACTOR,
                None,
                rates.RateValues(
                    order.state.route,
                    order.state.container_type,
                    start,
                    end,
                    D(amount),
                    "EUR",
                    None,
                    True,
                ),
                MANUAL,
                "x",
            )
        orders.move_container(db, ACTOR, order_id, 2, date(2027, 6, 3), "vessel late")
        orders.move_container(db, ACTOR, order_id, 2, date(2027, 6, 10), "later still")
        db.commit()
    sign_in(
        client,
        make_person(engine, app, "buyer", ("supply_planner.viewer", "supply_planner.financials")),
    )
    page = client.get(f"/supply-planner/orders/{order_id}").text
    assert "7000 EUR (3000 + 4000)" in page
    # Each version shows the container's ETA it had: 3 June in the first move, 10 June in the
    # second — never today's ETA in all of them (review WP7 verify 3).
    history = page[page.index('id="order-history"') :]
    assert history.index("2 — 2027-06-10") < history.index("2 — 2027-06-03")


def test_the_package_is_judged_on_the_layout_that_is_frozen(
    engine: Engine, world: dict[str, int]
) -> None:
    """Two SKUs of 120 in two containers; SKU-2 has no package when the layout is prepared, and
    gets 0.5 m³ right after. The check reads the package of the prepared layout: "no package" —
    refused; nothing frozen without SKU-2's place (it passed and froze one container, review WP7
    verify 2)."""
    with Session(engine) as db:
        other = second(db, world)
        results(db, world, {world["product"]: ([], []), other: ([], [])})
        order_id = draft(db, world, [world["product"], other])
        order = orders.get(db, order_id)
        assert order is not None
        orders.save(db, ACTOR, order_id, replace(order.state, containers=2), "edit", "x")
        (plant,) = logistics.current_factories(db)
        sku.save(
            db,
            ACTOR,
            other,
            sku.SkuValues(plant.factory_id, None, None, None, None, None, None, "active"),
            MANUAL,
            "x",
        )
        real = approval.prepare

        def prepared_then_packed(*args: object, **kwargs: object) -> object:
            found = real(*args, **kwargs)  # type: ignore[arg-type]
            sku.save(
                db,
                ACTOR,
                other,
                sku.SkuValues(plant.factory_id, None, None, D("0.5"), D(5), None, None, "active"),
                MANUAL,
                "x",
            )
            return found

        with (
            mock.patch.object(approval, "prepare", prepared_then_packed),
            pytest.raises(approval.Blocked) as refused,
        ):
            approval.approve(db, ACTOR, order_id, "x", TODAY)
    assert "no_package" in refused.value.readiness.lines[other]


def test_no_layout_given_is_no_layout_not_a_second_reading(
    engine: Engine, world: dict[str, int]
) -> None:
    """The variant's layout came out None: the cost uses that — "no container", no freight —
    and never lays the order a second time (review WP7 verify 3: a container type made active
    in between gave 3 000 EUR with no layout of its own)."""
    with Session(engine) as db:
        order_id = draft(db, world, [world["product"]])
        order = orders.get(db, order_id)
        assert order is not None
        with mock.patch.object(composition, "layout", side_effect=AssertionError("second")):
            found = order_cost.cost(db, order, None)
    assert found.freight.missing == ("no_container",) and found.freight.total is None
