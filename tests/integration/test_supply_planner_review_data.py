"""Fixes of the WP6 data review on Astra (docs/reviews/2026-12-02-wp6-data.md, 32 [P1], 2 [P2]).
Synthetic data on the world of the run tests: product SKU-1 in warehouse Main, sales of 20 a week,
stock 50, run on Monday 1 March 2027. Every expected value is worked out by hand in the test's
docstring, never read from the code under test."""

import secrets
import threading
import time
from datetime import date, timedelta
from decimal import ROUND_CEILING, Decimal
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.catalog import service as catalog_service
from app.catalog.models import Brand, Product, Warehouse
from app.core import settings_store
from app.core.config import Settings
from app.core.origin import Origin
from app.integrations.erply.models import DatasetFreshness, PurchaseLine, SalesLine, StockState
from app.modules.supply_planner.domain import pipeline
from app.modules.supply_planner.models import (
    FactoryVersion,
    ForecastOverrideVersion,
    HoldingRate,
    ManualPlanVersion,
    PlanningRun,
    RecalcRequest,
)
from app.modules.supply_planner.services import demand as demand_service
from app.modules.supply_planner.services import (
    logistics,
    needs,
    plan,
    quality,
    rates,
    recalc,
    reference,
    rules,
    sku,
    supply,
)
from app.modules.supply_planner.services import run as planning_run
from tests.integration.conftest import csrf_from, make_person, other_client, post_form, sign_in
from tests.integration.test_cli import cli
from tests.integration.test_supply_planner_plan import workbook
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, NOW, factory, results, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal
AS_OF = date(2027, 3, 1)
W10 = date(2027, 3, 8)


def form(**fields: str) -> dict[str, str]:
    return {
        "origin": "manual",
        "reason": "Review fix check",
        "submission": secrets.token_urlsafe(24),
        **fields,
    }


def facts(db: Session, product_id: int, warehouse_id: int) -> tuple[object, object]:
    product = next(p for p in sku.module_products(db) if p.id == product_id)
    warehouse = next(w for w in sku.planning_warehouses(db) if w.id == warehouse_id)
    return product, warehouse


def second_warehouse(engine: Engine, external_id: int = 2, source: str = "erply") -> int:
    with Session(engine) as db:
        found = Warehouse(source_system=source, external_id=external_id, name=f"W{external_id}")
        db.add(found)
        db.flush()
        catalog_service.set_warehouse_role(db, ACTOR, found.id, "planning", MANUAL, "plan")
        db.commit()
        return found.id


def second_product(engine: Engine) -> int:
    """SKU-2: the same as SKU-1 — plant, package, sales of 20 a week, stock 50 in Main."""
    with Session(engine) as db:
        product = Product(
            source_system="erply",
            external_id=2,
            name="Heater 2",
            code="SKU-2",
            brand_external_id=18,
        )
        db.add(product)
        db.flush()
        plant = db.scalars(select(FactoryVersion.factory_id)).first()
        main = db.scalars(select(Warehouse.id).where(Warehouse.external_id == 1)).one()
        sku.save(
            db,
            ACTOR,
            product.id,
            sku.SkuValues(plant, None, None, D("0.134"), None, None, None, "active"),
            MANUAL,
            "x",
        )
        for i in range(8):
            db.add(
                SalesLine(
                    document_id=200 + i,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=date(2027, 1, 5) + timedelta(weeks=i),
                    warehouse_external_id=1,
                    product_external_id=2,
                    amount=D(20),
                )
            )
        db.add(
            StockState(
                product_id=product.id,
                warehouse_id=main,
                physical=D(50),
                reserved=D(0),
                available=D(50),
                reconstructed_zero=False,
                changed_at=NOW,
                checked_at=NOW,
            )
        )
        db.commit()
        return product.id


def line(
    document: int, warehouse: int, amount: int, *, reserve: bool, **extra: object
) -> SalesLine:
    return SalesLine(
        document_id=document,
        stable_row_id=1,
        doc_type="ORDER" if reserve else "INVWAYBILL",
        doc_date=date(2027, 2, 1),
        warehouse_external_id=warehouse,
        product_external_id=1,
        amount=D(amount),
        reserve_goods=reserve,
        **extra,
    )


# --- 1. the command line knows Supply Planner ---------------------------------------------------


def test_the_quality_command_runs_in_its_own_process(settings: Settings, engine: Engine) -> None:
    """``python -m app.cli sp-forecast-quality`` in a fresh process: the module's settings are
    registered there too. An empty database: a report with no case, exit 0 (was 1)."""
    done = cli(settings, "sp-forecast-quality", "--dates", "1")
    assert done.returncode == 0, done.stderr
    assert "Ограничения" in done.stdout


# --- 2. the stock of a warehouse without Erply ---------------------------------------------------


def test_a_warehouse_without_erply_plans_from_its_counted_stock(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """Spain (no Erply) with a count of 40 on 26 February: its result starts from 40 — physical
    40, no "no stock". Main, a warehouse of Erply, refuses a typed stock."""
    spain = second_warehouse(engine, 900, "manual")
    with Session(engine) as db:
        outcome = supply.save_stock(
            db, ACTOR, world["product"], spain, date(2027, 2, 26), D(40), D(0), MANUAL, "count"
        )
        assert outcome == "saved"
        with pytest.raises(supply.InvalidValue):
            supply.save_stock(
                db, ACTOR, world["product"], world["main"], AS_OF, D(1), D(0), MANUAL, "x"
            )
        db.commit()
    run = planning_run.run_all(factory, "test", NOW)
    (spain_row,) = [r for r in results(engine, run) if r.warehouse_id == spain]
    assert spain_row.result["table"]["physical"] == "40"
    assert "no_stock" not in spain_row.result["incomplete"]
    assert spain_row.inputs["sources"]["stock"]["source"] == "manual"


# --- 3. a fractional quantity is stored ----------------------------------------------------------


def test_a_fractional_recommendation_is_stored_not_failed(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """No MOQ and no multiple anywhere; N = 7 and one sale of 21: H = 141/7 = 20.142857…, so Q
    has more than six places. The pair is stored (no calc_error); the column keeps Q rounded UP
    to six places, the result keeps it exact."""
    with Session(engine) as db:
        plant = db.scalars(select(FactoryVersion)).one()
        logistics.save_factory(
            db,
            ACTOR,
            plant.factory_id,
            logistics.FactoryValues(plant.manufacturer_id, "Plant", None, None, True),
            MANUAL,
            "no defaults",
        )
        settings_store.change(db, ACTOR, "supply_planner.history_weeks", "7", None)
        db.execute(update(SalesLine).where(SalesLine.document_id == 107).values(amount=D(21)))
        db.commit()
    (only,) = results(engine, planning_run.run_all(factory, "test", NOW))
    assert "calc_error" not in only.flags
    exact = D(only.result["quantity"])
    assert exact.as_tuple().exponent < -6  # type: ignore[operator]
    assert only.quantity == exact.quantize(D("0.000001"), rounding=ROUND_CEILING)
    assert only.quantity >= exact


# --- 4. one pair failing anywhere is isolated ----------------------------------------------------


def test_a_database_error_of_one_pair_never_stops_the_run(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """SKU-1 fails with an SQL error while its sales are read (after its inputs): its savepoint
    is rolled back, it is stored as calc_error, SKU-2 is calculated and the run is done."""
    second = second_product(engine)
    real = demand_service.sales_lines

    def failing(db: Session, product: object, *args: object) -> object:
        if product.id == world["product"]:  # type: ignore[attr-defined]
            db.execute(text("SELECT 1 / 0"))
        return real(db, product, *args)  # type: ignore[arg-type]

    with mock.patch.object(demand_service, "sales_lines", failing):
        run = planning_run.run_all(factory, "test", NOW)
    found = {r.product_id: r for r in results(engine, run)}
    assert found[world["product"]].flags == ["calc_error"]
    assert "calc_error" not in found[second].flags and found[second].quantity == D(168)
    with Session(engine) as db:
        assert db.get(PlanningRun, run).status == "done"  # type: ignore[union-attr]


# --- 5. an expired or cancelled reserve extinguishes nothing -------------------------------------


@pytest.mark.parametrize(
    "extra",
    [{"reserve_until": date(2027, 2, 20)}, {"invoice_state": "CANCELLED"}],
    ids=["expired", "cancelled"],
)
def test_a_dead_reserve_does_not_extinguish_the_need(
    engine: Engine, world: dict[str, int], extra: dict[str, object]
) -> None:
    """Need 300 linked to a reserving line of 300, nothing shipped. The reserve expired on
    20 February (or the order was cancelled): on 1 March it holds nothing, so 300 stays to
    cover (SP08 (5)); a live reserve would extinguish all 300 on the available basis."""
    with Session(engine) as db:
        db.add(line(10, 1, 300, reserve=True, **extra))
        needs.save_need(
            db,
            ACTOR,
            None,
            world["product"],
            world["main"],
            W10,
            D(300),
            "Chain",
            True,
            MANUAL,
            "x",
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(300), True, MANUAL, "x")
        product, warehouse = facts(db, world["product"], world["main"])
        (state,) = needs.state(db, product, warehouse, "available", AS_OF).needs  # type: ignore[arg-type]
        assert state.rest == D(300)
        db.execute(update(SalesLine).values(reserve_until=None, invoice_state=None))
        (live,) = needs.state(db, product, warehouse, "available", AS_OF).needs  # type: ignore[arg-type]
        assert live.rest == D(0)


# --- 6. one shipment of two warehouses' reservations is allocated once ---------------------------


def test_a_shipment_based_on_two_warehouses_is_allocated_once(
    engine: Engine, world: dict[str, int]
) -> None:
    """Shipment 100 based on order 10 (Main, reserve 150) and order 20 (Second, reserve 150);
    both lines linked to needs of 150 in the same week. Allocated once: both linked, the same
    need week, so by document — 100 to order 10. Physical basis: Main's need 150 - 100 = 50,
    Second's stays 150; 100 extinguished in all (it was 0: each warehouse gave the shipment to
    the other's line as "unlinked")."""
    second = second_warehouse(engine)
    with Session(engine) as db:
        db.add_all(
            [
                line(10, 1, 150, reserve=True),
                line(20, 2, 150, reserve=True),
                SalesLine(
                    document_id=30,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=date(2027, 2, 10),
                    warehouse_external_id=1,
                    product_external_id=1,
                    amount=D(100),
                    base_documents=[10, 20],
                ),
            ]
        )
        for warehouse, document in ((world["main"], 10), (second, 20)):
            needs.save_need(
                db,
                ACTOR,
                None,
                world["product"],
                warehouse,
                W10,
                D(150),
                "Chain",
                True,
                MANUAL,
                "x",
            )
            (need,) = needs.current_needs(db, world["product"], warehouse)
            needs.save_link(
                db, ACTOR, None, need.confirmed_need_id, document, 1, D(150), True, MANUAL, "x"
            )
        rest = {}
        for warehouse in (world["main"], second):
            product, found = facts(db, world["product"], warehouse)
            state = needs.state(db, product, found, "physical", AS_OF)  # type: ignore[arg-type]
            (own,) = [s for s in state.needs if s.need.warehouse == warehouse]
            rest[warehouse] = own.rest
    assert rest == {world["main"]: D(50), second: D(150)}


# --- 7. one receipt is taken off the orders once -------------------------------------------------


def test_one_receipt_is_spread_over_the_orders_of_both_warehouses(
    engine: Engine, world: dict[str, int]
) -> None:
    """Orders of 100 for Main (ETA 5 April) and Second (ETA 12 April); one receipt of 100 based
    on both. Spread by ETA: Main's order is received, Second's is still open — in transit 0 in
    Main and 100 in Second (it was 0 and 0)."""
    second = second_warehouse(engine)
    with Session(engine) as db:
        for document, warehouse, eta in ((50, 1, date(2027, 4, 5)), (60, 2, date(2027, 4, 12))):
            db.add(
                PurchaseLine(
                    document_id=document,
                    stable_row_id=1,
                    doc_type="PRCORDER",
                    status="PENDING",
                    doc_date=date(2027, 2, 1),
                    warehouse_external_id=warehouse,
                    product_external_id=1,
                    amount=D(100),
                    delivery_date=eta,
                )
            )
        db.add(
            PurchaseLine(
                document_id=70,
                stable_row_id=1,
                doc_type="PRCWAYBILL",
                doc_date=date(2027, 2, 20),
                warehouse_external_id=1,
                product_external_id=1,
                amount=D(100),
                base_documents=[50, 60],
            )
        )
        db.flush()
        totals = {}
        for warehouse in (world["main"], second):
            product, found = facts(db, world["product"], warehouse)
            incoming = supply.incoming(db, product, found, AS_OF, 104, AS_OF)  # type: ignore[arg-type]
            totals[warehouse] = sum((i.quantity for i in incoming), D(0))
    assert totals == {world["main"]: D(0), second: D(100)}


# --- 8, 9, 10. the card: allocation, editing a need, one send ------------------------------------


@pytest.fixture
def card(world: dict[str, int]) -> str:
    return f"/supply-planner/sku/{world['product']}/{world['main']}"


def test_the_planner_allocates_an_ambiguous_shipment_on_the_card(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    """Shipment 30/1 of 100 based on orders 10 (150, linked to the need of 150) and 11 (150,
    unlinked): the draft gives the 100 to the unlinked line — "ambiguous shipment". The planner
    allocates 10/1=100: the need gets 100 shipped and 50 still reserved, nothing left on the
    available basis; the mark is gone (the allocation covers the whole shipment)."""
    with Session(engine) as db:
        db.add_all(
            [
                line(10, 1, 150, reserve=True),
                line(11, 1, 150, reserve=True),
                SalesLine(
                    document_id=30,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=date(2027, 2, 10),
                    warehouse_external_id=1,
                    product_external_id=1,
                    amount=D(100),
                    base_documents=[10, 11],
                ),
            ]
        )
        needs.save_need(
            db,
            ACTOR,
            None,
            world["product"],
            world["main"],
            W10,
            D(150),
            "Chain",
            True,
            MANUAL,
            "x",
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(150), True, MANUAL, "x")
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    viewer = other_client(app)
    sign_in(viewer, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    refused = post_form(
        viewer,
        card,
        f"{card}/allocations",
        form(document_id="30", stable_row_id="1", parts="10/1=100"),
    )
    assert refused.status_code == 403
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    page = client.get(card)
    assert f'action="{card}/allocations"' in page.text
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        done = post_form(
            client,
            card,
            f"{card}/allocations",
            form(document_id="30", stable_row_id="1", parts="10/1=100"),
        )
    assert done.status_code == 200
    with Session(engine) as db:
        current = planning_run.current_result(db, world["product"], world["main"])
        product, warehouse = facts(db, world["product"], world["main"])
        (state,) = needs.state(db, product, warehouse, "available", AS_OF).needs  # type: ignore[arg-type]
    assert current is not None and "ambiguous_shipment" not in current.flags
    assert (state.links[0].shipped, state.links[0].reserved, state.rest) == (D(100), D(50), D(0))


def test_a_confirmed_need_is_corrected_not_doubled(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int], card: str
) -> None:
    """The customer's order went from 100 to 60: the need is corrected to 60 — one need of 60,
    not 100 + 60; then taken off (inactive)."""
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        post_form(
            client, card, f"{card}/needs", form(day="2027-03-08", quantity="100", source="Chain")
        )
        with Session(engine) as db:
            (need,) = needs.current_needs(db, world["product"], world["main"])
        edited = post_form(
            client,
            card,
            f"{card}/needs/edit",
            form(
                need_id=str(need.confirmed_need_id),
                day="2027-03-08",
                quantity="60",
                source="Chain",
                active="true",
            ),
        )
        assert edited.status_code == 200
        with Session(engine) as db:
            (corrected,) = needs.current_needs(db, world["product"], world["main"])
        assert (corrected.confirmed_need_id, corrected.quantity, corrected.active) == (
            need.confirmed_need_id,
            D(60),
            True,
        )
        post_form(
            client,
            card,
            f"{card}/needs/edit",
            form(
                need_id=str(need.confirmed_need_id), day="2027-03-08", quantity="60", source="Chain"
            ),
        )
    with Session(engine) as db:
        (off,) = needs.current_needs(db, world["product"], world["main"])
    assert off.active is False


def test_the_same_card_form_sent_twice_changes_once(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int], card: str
) -> None:
    """An override of +10 sent twice with the same form (the same token): one override, not
    two; the second answer says the form was sent already."""
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    data = form(first_day="2027-03-01", last_day="2027-03-08", kind="units", amount="10")
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        first = post_form(client, card, f"{card}/overrides", data)
        again = post_form(client, card, f"{card}/overrides", data)
    assert first.status_code == again.status_code == 200
    assert "уже была отправлена" in again.text
    with Session(engine) as db:
        count = len(db.scalars(select(ForecastOverrideVersion)).all())
    assert count == 1


# --- 11. a change made during a run is not lost --------------------------------------------------


def test_a_change_during_the_run_asks_for_a_new_run(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """A request of everything waits; the run takes it. While the run calculates, the MOQ of the
    plant changes — the same scope. It makes a NEW request (the taken one is closed by the run),
    so the results are out of date after the run: "requested" (it was None)."""
    with Session(engine) as db:
        recalc.request(db, ACTOR, recalc.Scope.all(), "before")
        db.commit()
    real = planning_run._calculate

    def changing(*args: object, **kwargs: object) -> object:
        found = real(*args, **kwargs)  # type: ignore[arg-type]
        with Session(engine) as other:
            plant = other.scalars(select(FactoryVersion)).one()
            logistics.save_factory(
                other,
                ACTOR,
                plant.factory_id,
                logistics.FactoryValues(plant.manufacturer_id, "Plant", D(200), D(24), True),
                MANUAL,
                "moq changed",
            )
            other.commit()
        return found

    with mock.patch.object(planning_run, "_calculate", changing):
        planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        waiting = db.scalars(select(RecalcRequest).where(RecalcRequest.done_at.is_(None))).all()
        assert [r.cause for r in waiting] == ["factory"]
        assert planning_run.out_of_date(db, NOW) == "requested"


# --- 12. changes of the reference data of WP5 ask for a recalculation ----------------------------


def test_a_container_or_manufacturer_change_asks_for_a_recalculation(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        assert planning_run.out_of_date(db, NOW) is None
        reference.save_container_type(
            db,
            ACTOR,
            None,
            reference.ContainerValues("40HC", D(76), D(26000), None, True),
            MANUAL,
            "x",
        )
        assert planning_run.out_of_date(db, NOW) == "requested"
        assert [r.cause for r in recalc.pending(db)] == ["container_type"]
        db.rollback()
        (maker,) = reference.current_manufacturers(db)
        reference.save_manufacturer(
            db,
            ACTOR,
            maker.manufacturer_id,
            reference.ManufacturerValues("Maker", True, (18, 19), ()),
            MANUAL,
            "brand added",
        )
        assert [r.cause for r in recalc.pending(db)] == ["manufacturer"]


# --- 13. the comparison is with each pair's previous result --------------------------------------


def test_the_comparison_skips_an_immediate_run_of_another_pair(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """Full run; an immediate recalculation of SKU-1; SKU-2's stock falls from 50 to 10. The next
    full run compares SKU-2 with its own last result: risk from 15 March (J: 30, 10, -10) moves to
    1 March (J: -10) — "risk_earlier" (it had no previous result: the immediate run has only
    SKU-1)."""
    second = second_product(engine)
    planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        planning_run.recalculate_pair(db, *facts(db, world["product"], world["main"]), NOW)  # type: ignore[arg-type]
        db.execute(
            update(StockState)
            .where(StockState.product_id == second)
            .values(physical=D(10), available=D(10))
        )
        db.commit()
    run = planning_run.run_all(factory, "test", NOW)
    (row,) = [r for r in results(engine, run) if r.product_id == second]
    assert row.risk_week == AS_OF and "risk_earlier" in row.changes


# --- 14. an immediate result before the first full run -------------------------------------------


def test_an_immediate_result_is_shown_before_the_first_full_run(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int], card: str
) -> None:
    """No full run yet; the planner saves a need: the card shows the pair's new result at once
    (quantity 168 + the need), not "no result"."""
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        answer = post_form(
            client, card, f"{card}/needs", form(day="2027-03-08", quantity="10", source="Chain")
        )
    assert answer.status_code == 200 and "Расчёта для этой пары ещё нет" not in answer.text
    with Session(engine) as db:
        assert planning_run.latest(db) is None
        current = planning_run.current_result(db, world["product"], world["main"])
        assert current is not None and len(planning_run.current_results(db)) == 1


# --- 15. stock freshness per warehouse -----------------------------------------------------------


def test_stale_stock_of_one_warehouse_marks_only_its_results(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """The last stock run failed on Second: the data set's last success is three days old, but
    Main was read in full just now. Main's result is not "stale"; Second's is (both were)."""
    second = second_warehouse(engine)
    with Session(engine) as db:
        db.add(
            StockState(
                product_id=world["product"],
                warehouse_id=second,
                physical=D(5),
                reserved=D(0),
                available=D(5),
                reconstructed_zero=False,
                changed_at=NOW - timedelta(days=3),
                checked_at=NOW - timedelta(days=3),
            )
        )
        db.execute(
            update(DatasetFreshness)
            .where(DatasetFreshness.dataset == "stock")
            .values(last_success_at=NOW - timedelta(days=3))
        )
        db.commit()
    found = {r.warehouse_id: r for r in results(engine, planning_run.run_all(factory, "test", NOW))}
    assert "stale" not in found[world["main"]].flags
    assert "stale" in found[second].flags


# --- 16, 17. the hash of the stored result; where the parameters came from -----------------------


def test_the_result_hash_covers_what_is_stored_and_the_snapshot_its_sources(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """Confirming the rules changes only the "assumption" marks: the stored result differs, so
    its hash differs. The snapshot keeps the sales of the table: 4 sales of 20 in the 30 days up
    to 1 March (2, 9, 16, 23 February) = 80, all 8 = 160 in 90 days; and where MOQ came from —
    the plant's default (typed by hand), then the product's own MOQ."""
    first = results(engine, planning_run.run_all(factory, "test", NOW))[0]
    confirmed = Origin("confirmed", "KTS purchasing", date(2027, 2, 1))
    with Session(engine) as db:
        for rule in rules.RULES:
            rules.save(db, ACTOR, rule.code, rule.values[0], confirmed, "confirmed in writing")
        db.commit()
    second = results(engine, planning_run.run_all(factory, "test", NOW))[0]
    assert first.inputs_hash != second.inputs_hash  # the rules' status is a snapshot input
    assert first.result_hash != second.result_hash
    assert second.result_hash == pipeline.digest(second.result)
    assert first.inputs["sales_days"] == {"sales_30": "80", "sales_90": "160", "sales_365": "160"}
    assert first.inputs["sources"]["moq"]["from"] == "factory"
    assert first.inputs["sources"]["moq"]["version"]["origin"] == "manual"
    with Session(engine) as db:
        plant = db.scalars(select(FactoryVersion.factory_id)).one()
        sku.save(
            db,
            ACTOR,
            world["product"],
            sku.SkuValues(plant, D(100), None, D("0.134"), None, None, None, "active"),
            MANUAL,
            "own moq",
        )
        db.commit()
    third = results(engine, planning_run.run_all(factory, "test", NOW))[0]
    assert third.quantity == first.quantity  # the same MOQ 100 …
    assert third.inputs["sources"]["moq"]["from"] == "product"  # … from somewhere else


# --- 18. a manual choice of a rule is its own class ----------------------------------------------


def test_a_rule_chosen_by_hand_is_a_manual_setting_not_an_assumption(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """Q-32-F chosen by the administrator with a reason: status "manual"; the result lists it
    as a manual setting and not as an assumption."""
    with Session(engine) as db:
        rules.save(db, ACTOR, "q32_f", "deferred", MANUAL, "chosen with the purchasing team")
        assert rules.current(db)["q32_f"].status == "manual"
        db.commit()
    (only,) = results(engine, planning_run.run_all(factory, "test", NOW))
    assert "q32_f" in only.result["manual_rules"]
    assert "q32_f" not in only.result["assumptions"]


# --- 19. the price and the other parameters do not undo each other -------------------------------


def test_a_parallel_price_and_moq_keep_both(engine: Engine, world: dict[str, int]) -> None:
    """The financial administrator saves price 99 EUR and holds the transaction; meanwhile the
    administrator saves MOQ 50. The MOQ save waits for the lock and keeps the new price: in the
    end price 99 and MOQ 50 (the price was lost)."""
    with Session(engine) as db:
        plant = db.scalars(select(FactoryVersion.factory_id)).one()
    price_session = Session(engine)
    sku.save_price(price_session, ACTOR, world["product"], D(99), "EUR", MANUAL, "offer")

    def save_moq() -> None:
        with Session(engine) as db:
            sku.save(
                db,
                ACTOR,
                world["product"],
                sku.SkuValues(plant, D(50), None, D("0.134"), None, None, None, "active"),
                MANUAL,
                "moq",
            )
            db.commit()

    worker = threading.Thread(target=save_moq)
    worker.start()
    time.sleep(0.5)
    assert worker.is_alive()  # waiting for the product's lock
    price_session.commit()
    price_session.close()
    worker.join(10)
    with Session(engine) as db:
        current = sku.current(db, world["product"])
    assert current is not None and (current.purchase_price, current.moq) == (D(99), D(50))


# --- 20. a factory of another manufacturer is refused --------------------------------------------


def test_a_product_takes_only_a_factory_of_its_manufacturer(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        db.add(Brand(source_system="erply", external_id=19, name="Brand B"))
        db.flush()
        _, other = reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Other", True, (19,), ()), MANUAL, "x"
        )
        assert other
        _, foreign = logistics.save_factory(
            db,
            ACTOR,
            None,
            logistics.FactoryValues(other, "Plant B", None, None, True),
            MANUAL,
            "x",
        )
        with pytest.raises(sku.InvalidValue, match="foreign_factory"):
            sku.save(
                db,
                ACTOR,
                world["product"],
                sku.SkuValues(foreign, None, None, None, None, None, None, "active"),
                MANUAL,
                "x",
            )
        imported = sku.import_bindings(db, ACTOR, [(2, "SKU-1", "Plant B")], MANUAL, "file")
    assert imported.errors == ((2, "foreign_factory"),) and imported.saved == 0


# --- 21. the analog's history without sales of confirmed needs -----------------------------------


def test_the_analog_history_leaves_out_sales_of_confirmed_needs(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    """SKU-2 copies the regular sales of SKU-1 over the last 52 weeks, coefficient 1. One week of
    SKU-1 sold 100 of which 80 are linked to a confirmed need: the plan gets 20 there, not 100;
    the other weeks 20 each."""
    second = second_product(engine)
    with Session(engine) as db:
        db.execute(update(SalesLine).where(SalesLine.document_id == 107).values(amount=D(100)))
        needs.save_need(
            db, ACTOR, None, world["product"], world["main"], W10, D(80), "Chain", True, MANUAL, "x"
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 107, 1, D(80), True, MANUAL, "x")
        db.commit()
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    page = f"/supply-planner/plans/{second}/{world['main']}"
    with mock.patch("app.modules.supply_planner.web.plans.today", return_value=AS_OF):
        answer = post_form(
            client,
            page,
            f"{page}/analog",
            {
                "origin": "manual",
                "reason": "like SKU-1",
                "source_product_id": str(world["product"]),
                "source": "history",
                "coefficient": "1",
                "shift_weeks": "0",
            },
        )
    assert answer.status_code == 200
    with Session(engine) as db:
        weeks = db.scalars(select(ManualPlanVersion.weeks)).one()
    # Sales on Tuesdays from 5 January: the weeks of 4 January … 22 February.
    assert weeks["2027-02-22"] == "20" and set(weeks.values()) == {"20"}


# --- 24, 25, 26. forms: permission before the body, the full set of fields, digits -------------


def test_a_malformed_body_is_refused_as_forbidden_without_the_permission(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    """A planner without ``financials`` posts a broken multipart body to the holding rate and
    to the purchase price: 403 both times — the permission is checked before the body is read."""
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.admin",)))
    token = csrf_from(client.get("/supply-planner/admin/skus").text)
    headers = {"Content-Type": "multipart/form-data; boundary=xyz", "X-CSRF-Token": token}
    for path in (
        "/supply-planner/admin/rates/holding",
        f"/supply-planner/admin/skus/{world['product']}/price",
    ):
        answer = client.post(path, content=b"--xyz\r\nbroken", headers=headers)
        assert answer.status_code == 403, path


def test_an_upload_with_a_field_the_route_does_not_take_is_refused(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    token = csrf_from(client.get("/supply-planner/plans").text)
    answer = client.post(
        "/supply-planner/plans/import",
        data={"origin": "manual", "reason": "file", "csrf_token": token, "extra": "1"},
        files={"workbook": ("p.xlsx", workbook([("SKU-1", "Main", date(2027, 3, 1), 5)]))},
    )
    assert answer.status_code == 422
    with Session(engine) as db:
        assert db.scalars(select(ManualPlanVersion)).first() is None


def test_numbers_with_more_places_than_their_column_are_refused(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    """Freight 10.125 (the column keeps 2 places) and a package mass of 1.2345 kg (3 places):
    422 from the form, never a database error."""
    buyer = client
    sign_in(
        buyer,
        make_person(engine, app, "buyer", ("supply_planner.admin", "supply_planner.financials")),
    )
    with Session(engine) as db:
        route = logistics.current_routes(db)[0].route_id
        _, forty = reference.save_container_type(
            db,
            ACTOR,
            None,
            reference.ContainerValues("40HC", D(76), D(26000), None, True),
            MANUAL,
            "x",
        )
        db.commit()
    page = "/supply-planner/admin/rates"
    freight = post_form(
        buyer,
        page,
        f"{page}/freight",
        {
            "freight_rate_id": "0",
            "route_id": str(route),
            "container_type_id": str(forty),
            "period_start": "2027-01-01",
            "amount": "10.125",
            "currency": "EUR",
            "origin": "manual",
            "reason": "offer",
        },
    )
    assert freight.status_code == 422
    sku_page = f"/supply-planner/admin/skus/{world['product']}"
    mass = post_form(
        buyer, sku_page, sku_page, {"pack_weight_kg": "1.2345", "origin": "manual", "reason": "x"}
    )
    assert mass.status_code == 422


# --- 27, 28, 29, 30. the screens


def test_the_table_is_paged_on_the_server(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
) -> None:
    """Two pairs, one per page sorted by code: page 1 shows SKU-1 only, page 2 SKU-2 only; a
    page of 501 is refused."""
    second_product(engine)
    planning_run.run_all(factory, "test", NOW)
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    first = client.get("/supply-planner/?sort=code&limit=1&page=1")
    assert "SKU-1" in first.text and "SKU-2" not in first.text and "Страница 1 из 2" in first.text
    second = client.get("/supply-planner/?sort=code&limit=1&page=2")
    assert "SKU-2" in second.text and "SKU-1</a>" not in second.text
    assert client.get("/supply-planner/?limit=501").status_code == 422


def test_the_card_shows_freshness_week_components_and_cost_with_freight(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    """A viewer's card: data freshness, the calculation time, P, S, G of every week (no plan:
    P = 0; no seasonality: S = 1; no growth: G = 1). With ``financials`` the cost with freight
    is shown too; the plans screen shows the freshness as well."""
    planning_run.run_all(factory, "test", NOW)
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    page = client.get(card)
    assert "Свежесть данных" in page.text and "Расчёт:" in page.text
    assert "<th>P</th><th>S</th><th>G</th>" in page.text
    assert "<td>2027-03-01</td><td>0</td><td>1</td><td>1</td>" in page.text
    assert "С перевозкой" not in page.text
    buyer = other_client(app)
    sign_in(
        buyer,
        make_person(engine, app, "buyer", ("supply_planner.editor", "supply_planner.financials")),
    )
    assert "С перевозкой" in buyer.get(card).text
    assert "Свежесть данных" in buyer.get("/supply-planner/plans").text


# --- 31. one holding rate


def test_the_holding_rate_stays_one_row(engine: Engine, world: dict[str, int]) -> None:
    """Two first saves: one row with two versions; a second row is refused by the database."""
    with Session(engine) as db:
        rates.save_holding_rate(db, ACTOR, D(8), MANUAL, "first")
        db.commit()
    with Session(engine) as db:
        rates.save_holding_rate(db, ACTOR, D(9), MANUAL, "second")
        db.commit()
        assert len(db.scalars(select(HoldingRate)).all()) == 1
        current = rates.holding_rate(db)
        assert current is not None and current.percent_a_year == D(9)
        db.add(HoldingRate())
        with pytest.raises(IntegrityError):
            db.flush()


# --- 32. enough history for the report


def test_the_quality_report_reads_history_for_n_of_156(
    engine: Engine, world: dict[str, int]
) -> None:
    """N = 156, one date: the reference week is 26 weeks before 1 March 2027 (30 August 2026).
    Sales every week from 160 weeks before it: 156 weeks exist before the reference — one case
    (it was none: the history was read from 156 weeks before today only)."""
    reference_week = date(2027, 3, 1) - timedelta(weeks=26)
    with Session(engine) as db:
        db.execute(delete(SalesLine))
        start = reference_week - timedelta(weeks=160)
        for i in range(160 + 26):
            db.add(
                SalesLine(
                    document_id=5000 + i,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=start + timedelta(weeks=i, days=1),
                    warehouse_external_id=1,
                    product_external_id=1,
                    amount=D(20),
                )
            )
        settings_store.change(db, ACTOR, "supply_planner.history_weeks", "156", None)
        db.flush()
        found = quality.cases(db, AS_OF, 1, 4)
    assert len(found) == 1


# --- P2. the week limit of an import; one text for one coefficient --------------------------------


def test_an_import_past_the_week_limit_is_refused_before_anything_is_saved(
    engine: Engine, world: dict[str, int]
) -> None:
    """500 weeks planned already, 21 new weeks in the file: 521 > 520 — refused with the reason,
    nothing saved (it was a 500 error)."""
    first = date(2027, 3, 1)
    with Session(engine) as db:
        existing = {first + timedelta(weeks=i): D(1) for i in range(500)}
        plan.save_plan(db, ACTOR, world["product"], world["main"], existing, "range", MANUAL, "x")
        rows = [(2 + i, "SKU-1", "Main", first + timedelta(weeks=500 + i), 5) for i in range(21)]
        found = plan.import_rows(db, ACTOR, rows, MANUAL, "file")
        assert found.errors == ((0, "too_many_weeks"),)
        assert len(db.scalars(select(ManualPlanVersion)).all()) == 1


def test_the_same_seasonality_typed_differently_adds_no_version(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        values = sku.WarehouseValues(None, "units", D(0), None, tuple([D(1)] * 12), None)
        assert (
            sku.save_in_warehouse(db, ACTOR, world["product"], world["main"], values, MANUAL, "x")
            == "saved"
        )
        again = sku.WarehouseValues(None, "units", D(0), None, tuple([D("1.00")] * 12), None)
        assert (
            sku.save_in_warehouse(db, ACTOR, world["product"], world["main"], again, MANUAL, "x")
            == "unchanged"
        )
