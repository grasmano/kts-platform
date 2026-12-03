"""Findings of the WP6 verify review on Astra (docs/reviews/2026-12-02-wp6-verify.md): the run, the
card, the quality report, rules and parameters. Synthetic data on the world of the run tests
(SKU-1 in Main, sales of 20 a week, stock 50, run on Monday 1 March 2027); every expected value
is worked out by hand in the test's docstring."""

import threading
import time
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.core import settings_store
from app.integrations.erply.models import SalesLine
from app.modules.supply_planner.models import (
    AllocationVersion,
    BusinessRule,
    BusinessRuleVersion,
    ConfirmedNeedVersion,
    FactoryVersion,
    PlanningRun,
    RecalcRequest,
    SkuWarehouseVersion,
)
from app.modules.supply_planner.services import logistics, needs, quality, rates, recalc, rules, sku
from app.modules.supply_planner.services import run as planning_run
from app.modules.supply_planner.web import reference as reference_web
from tests.integration.conftest import make_person, post_form, sign_in
from tests.integration.test_supply_planner_review_data import (
    AS_OF,
    W10,
    facts,
    form,
    line,
    second_product,
)
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, NOW, factory, results, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal
REFERENCE = AS_OF - timedelta(weeks=26)  # the report's one reference week: 30 August 2026


@pytest.fixture
def card(world: dict[str, int]) -> str:
    return f"/supply-planner/sku/{world['product']}/{world['main']}"


def weekly_sales(db: Session, first: date, weeks: int, skip: tuple[int, ...] = ()) -> None:
    """20 a week on Tuesdays from the week of ``first``; weeks numbered from 0 in ``skip`` sell
    nothing."""
    db.execute(delete(SalesLine))
    for i in range(weeks):
        if i in skip:
            continue
        db.add(
            SalesLine(
                document_id=7000 + i,
                stable_row_id=1,
                doc_type="INVWAYBILL",
                doc_date=first + timedelta(weeks=i, days=1),
                warehouse_external_id=1,
                product_external_id=1,
                amount=D(20),
            )
        )


# --- the manual allocation


def ambiguous_world(db: Session, world: dict[str, int], shipped_from: int = 1) -> None:
    """Orders 10 and 11 reserve 60 each in Main; need 60 linked to 10/1; shipment 30/1 of 100
    from warehouse ``shipped_from`` based on both: room 120 > 100 — ambiguous."""
    db.add_all(
        [
            line(10, 1, 60, reserve=True),
            line(11, 1, 60, reserve=True),
            SalesLine(
                document_id=30,
                stable_row_id=1,
                doc_type="INVWAYBILL",
                doc_date=date(2027, 2, 10),
                warehouse_external_id=shipped_from,
                product_external_id=1,
                amount=D(100),
                base_documents=[10, 11],
            ),
        ]
    )
    needs.save_need(
        db, ACTOR, None, world["product"], world["main"], W10, D(60), "Chain", True, MANUAL, "x"
    )
    (need,) = needs.current_needs(db, world["product"], world["main"])
    needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(60), True, MANUAL, "x")


def test_an_allocation_over_a_line_is_refused_before_it_is_saved(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    """50 + 50 on line 10/1, which holds 60: refused by the form (422), no version saved (it was
    saved and the calculation failed with calc_error)."""
    with Session(engine) as db:
        ambiguous_world(db, world)
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        answer = post_form(
            client,
            card,
            f"{card}/allocations",
            form(document_id="30", stable_row_id="1", parts="10/1=50; 10/1=50"),
        )
    assert answer.status_code == 422
    with Session(engine) as db:
        assert db.scalars(select(AllocationVersion)).first() is None


def test_a_shipment_from_another_warehouse_is_allocated_on_the_card_that_shows_it(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    """The shipment left from warehouse 2 but was based on Main's orders: Main's card shows the
    form and accepts it — 10/1=60; 11/1=40 is saved (it was 404)."""
    with Session(engine) as db:
        ambiguous_world(db, world, shipped_from=2)
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    assert f'action="{card}/allocations"' in client.get(card).text
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        answer = post_form(
            client,
            card,
            f"{card}/allocations",
            form(document_id="30", stable_row_id="1", parts="10/1=60; 11/1=40"),
        )
    assert answer.status_code == 200
    with Session(engine) as db:
        assert len(db.scalars(select(AllocationVersion)).all()) == 1


def test_a_refused_form_can_be_corrected_and_sent_again(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int], card: str
) -> None:
    """A need of -1 is refused (422); the same form corrected to 10 is then saved — the token
    was given back with the refusal (it answered "sent already")."""
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    data = form(day="2027-03-08", quantity="-1", source="Chain")
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        assert post_form(client, card, f"{card}/needs", data).status_code == 422
        again = post_form(client, card, f"{card}/needs", {**data, "quantity": "10"})
    assert again.status_code == 200 and "уже была отправлена" not in again.text
    with Session(engine) as db:
        assert len(db.scalars(select(ConfirmedNeedVersion)).all()) == 1


# --- the quality report


def test_the_report_starts_the_history_at_the_first_sale_not_at_the_window(
    engine: Engine, world: dict[str, int]
) -> None:
    """N = 156. Sales from 160 weeks before the reference, none in the first week of the window
    read (156 weeks before it). The history began 160 weeks before: 156 weeks count — one case
    (the window's second week was taken for the start: 155 weeks, none)."""
    first = REFERENCE - timedelta(weeks=160)
    with Session(engine) as db:
        weekly_sales(db, first, 160 + 26, skip=(1, 2, 3, 4))  # week 4 = 156 weeks before
        settings_store.change(db, ACTOR, "supply_planner.history_weeks", "156", None)
        db.flush()
        assert len(quality.cases(db, AS_OF, 1, 4)) == 1


def test_the_report_leaves_out_sales_of_confirmed_needs(
    engine: Engine, world: dict[str, int]
) -> None:
    """20 a week; in the week after the reference 100 were sold, 80 of them for a confirmed need:
    the actual demand of the first 4 weeks is 4 x 20 = 80, not 160."""
    first = REFERENCE - timedelta(weeks=20)
    with Session(engine) as db:
        weekly_sales(db, first, 46)
        db.execute(update(SalesLine).where(SalesLine.document_id == 7021).values(amount=D(100)))
        needs.save_need(
            db, ACTOR, None, world["product"], world["main"], W10, D(80), "Chain", True, MANUAL, "x"
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 7021, 1, D(80), True, MANUAL, "x")
        db.flush()
        (case,) = quality.cases(db, AS_OF, 1, 4)
    assert case.actual[4] == D(80)


def test_an_arrival_on_the_same_monday_is_a_lead_of_week_0(
    engine: Engine, world: dict[str, int]
) -> None:
    """A default route with every stage 0 days: ordering on Monday 1 March arrives the same day —
    a_min is week 0 in the run, and in the report the lead time is 0 weeks too (it was 1)."""
    with Session(engine) as db:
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
                (0, 0, 0, 0, 0, 0, 0),
            ),
            MANUAL,
            "no stages",
        )
        weekly_sales(db, REFERENCE - timedelta(weeks=20), 46)
        db.flush()
        (case,) = quality.cases(db, AS_OF, 1, 4)
    assert case.lead_weeks == 0


# --- the run


def test_the_run_holds_the_queue_lock_while_it_reads_its_context(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """While the run reads its context, another connection cannot take the queue's lock: a
    change saved then waits and is either taken whole or asked anew."""
    real = planning_run.context
    free: list[bool] = []

    def watched(db: Session, *args: object) -> object:
        with engine.connect() as other:
            free.append(
                bool(other.scalar(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": recalc.LOCK}))
            )
            other.rollback()
        return real(db, *args)  # type: ignore[arg-type]

    with mock.patch.object(planning_run, "context", watched):
        planning_run.run_all(factory, "test", NOW)
    assert free == [False]


def test_a_failed_read_of_the_previous_result_fails_only_its_pair(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """Reading SKU-1's previous result fails with an SQL error: SKU-1 is calc_error, SKU-2 is
    calculated, the run is done (the whole run failed)."""
    second = second_product(engine)
    real = planning_run.previous_result

    def failing(db: Session, product_id: int, *args: object) -> object:
        if product_id == world["product"]:
            db.execute(text("SELECT 1 / 0"))
        return real(db, product_id, *args)  # type: ignore[arg-type]

    with mock.patch.object(planning_run, "previous_result", failing):
        run = planning_run.run_all(factory, "test", NOW)
    found = {r.product_id: r for r in results(engine, run)}
    assert found[world["product"]].flags == ["calc_error"] and found[second].quantity == D(168)
    with Session(engine) as db:
        assert db.get(PlanningRun, run).status == "done"  # type: ignore[union-attr]


def test_a_failure_while_closing_the_run_gives_the_requests_back(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """Closing the taken requests fails: the run is "failed" and the request waits again for the
    next run — out of date: "requested" (it stayed taken by a run left "running")."""
    with Session(engine) as db:
        db.execute(delete(RecalcRequest))
        recalc.request(db, ACTOR, recalc.Scope.all(), "before")
        db.commit()
    with (
        mock.patch.object(recalc, "close", side_effect=RuntimeError("close")),
        pytest.raises(RuntimeError),
    ):
        planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        (run,) = db.scalars(select(PlanningRun)).all()
        (request,) = db.scalars(select(RecalcRequest)).all()
        assert run.status == "failed"
        assert (request.run_id, request.done_at) == (None, None)
        assert recalc.waiting(db)


def test_an_immediate_result_made_during_a_full_run_stays_current(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """A full run starts at 10:00; before it reaches SKU-1 a planner's change recalculates SKU-1
    at once at 10:01. The full run then stores SKU-1 later, but from older data: the current
    result is the immediate one (it was the full run's row, inserted last)."""
    real = planning_run._calculate
    done: list[int] = []

    def meanwhile(*args: object, **kwargs: object) -> object:
        if not done:
            done.append(1)
            with Session(engine) as other:
                product, warehouse = facts(other, world["product"], world["main"])
                planning_run.recalculate_pair(other, product, warehouse, NOW + timedelta(minutes=1))  # type: ignore[arg-type]
                other.commit()
        return real(*args, **kwargs)  # type: ignore[arg-type]

    with mock.patch.object(planning_run, "_calculate", meanwhile):
        planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        current = planning_run.current_result(db, world["product"], world["main"])
        assert current is not None
        assert db.get(PlanningRun, current.run_id).trigger == "immediate"  # type: ignore[union-attr]


def test_the_rates_and_their_versions_come_from_one_read(
    engine: Engine, world: dict[str, int]
) -> None:
    """The context reads the current freight rates once: the calculation's rates and the
    versions named in the snapshot are the same rows."""
    real = rates.current_rates
    calls: list[int] = []

    def counted(db: Session) -> object:
        calls.append(1)
        return real(db)

    with Session(engine) as db, mock.patch.object(rates, "current_rates", counted):
        planning_run.context(db, AS_OF, NOW)
    assert len(calls) == 1


# --- rules and parameters


def test_a_rule_chosen_by_hand_before_the_manual_class_is_read_as_manual(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """A version stored by the earlier code: origin "manual", status "assumption". It is read as
    a manual setting, and the result lists it so — not as an assumption."""
    with Session(engine) as db:
        rule = BusinessRule(code="q32_f")
        db.add(rule)
        db.flush()
        db.add(
            BusinessRuleVersion(
                business_rule_id=rule.id,
                value="deferred",
                status="assumption",
                origin="manual",
                reason="chosen before 0025",
                created_by_login="test",
            )
        )
        db.commit()
        assert rules.current(db)["q32_f"].status == "manual"
    (only,) = results(engine, planning_run.run_all(factory, "test", NOW))
    assert "q32_f" in only.result["manual_rules"] and "q32_f" not in only.result["assumptions"]


def test_an_import_reads_the_owners_once(engine: Engine, world: dict[str, int]) -> None:
    """Two rows of a binding import: the module's products are read twice in all — once for the
    codes, once for the owners — not once more for every row."""
    second_product(engine)
    real = sku.module_products
    calls: list[int] = []

    def counted(db: Session) -> object:
        calls.append(1)
        return real(db)

    with Session(engine) as db:
        plant = db.scalars(select(FactoryVersion)).one()
        rows = [(2, "SKU-1", plant.name), (3, "SKU-2", plant.name)]
        with mock.patch.object(sku, "module_products", counted):
            found = sku.import_bindings(db, ACTOR, rows, MANUAL, "file")
    assert found.errors == () and len(calls) == 2


def test_a_screen_reads_the_freshness_in_its_own_session(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int], card: str
) -> None:
    """The card renders its freshness without asking the pool for a second connection."""
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    with mock.patch.object(reference_web, "_freshness", side_effect=AssertionError("second")):
        page = client.get(card)
    assert page.status_code == 200 and "Свежесть данных" in page.text


def test_coefficients_stored_as_1_00_equal_the_same_typed_as_1(
    engine: Engine, world: dict[str, int]
) -> None:
    """A version stored before the canonical form holds "1.00" twelve times: saving 1 twelve
    times again adds no version."""
    with Session(engine) as db:
        values = sku.WarehouseValues(None, "units", D(0), None, tuple([D(1)] * 12), None)
        sku.save_in_warehouse(db, ACTOR, world["product"], world["main"], values, MANUAL, "x")
        db.execute(update(SkuWarehouseVersion).values(seasonality=["1.00"] * 12))
        db.flush()
        outcome = sku.save_in_warehouse(
            db, ACTOR, world["product"], world["main"], values, MANUAL, "x"
        )
        assert outcome == "unchanged"


# --- the narrow check of the verify fixes (docs/reviews/2026-12-03-wp6-verify-2.md) ---------


def two_shipments(db: Session, world: dict[str, int]) -> None:
    """Reserves A (10/1, linked to a need of 60) and B (11/1, unlinked) of 60 each; shipments
    30/1 and 31/1 of 50, both based on orders 10 and 11."""
    db.add_all([line(10, 1, 60, reserve=True), line(11, 1, 60, reserve=True)])
    for document in (30, 31):
        db.add(
            SalesLine(
                document_id=document,
                stable_row_id=1,
                doc_type="INVWAYBILL",
                doc_date=date(2027, 2, 10),
                warehouse_external_id=1,
                product_external_id=1,
                amount=D(50),
                base_documents=[10, 11],
            )
        )
    needs.save_need(
        db, ACTOR, None, world["product"], world["main"], W10, D(60), "Chain", True, MANUAL, "x"
    )
    (need,) = needs.current_needs(db, world["product"], world["main"])
    needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(60), True, MANUAL, "x")


def test_a_part_on_a_reserve_shipped_in_full_is_refused_before_saving(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int], card: str
) -> None:
    """The only reserve A (10/1) of 60, linked to a need of 60; shipments 30/1 of 60 and 31/1 of
    10, both on order 10, in this order. Through the card's form: 30/1 = 60 on A — saved, A is
    shipped in full; 31/1 = 10 on A — nothing is open on A: 422, still one version (review WP6
    verify 3: the test asked 50 of the 10 left, which passed before the fix too)."""
    with Session(engine) as db:
        db.add(line(10, 1, 60, reserve=True))
        for document, amount in ((30, 60), (31, 10)):
            db.add(
                SalesLine(
                    document_id=document,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=date(2027, 2, 10),
                    warehouse_external_id=1,
                    product_external_id=1,
                    amount=D(amount),
                    base_documents=[10],
                )
            )
        needs.save_need(
            db, ACTOR, None, world["product"], world["main"], W10, D(60), "Chain", True, MANUAL, "x"
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(60), True, MANUAL, "x")
        db.commit()
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        first = post_form(
            client,
            card,
            f"{card}/allocations",
            form(document_id="30", stable_row_id="1", parts="10/1=60"),
        )
        assert first.status_code == 200
        second = post_form(
            client,
            card,
            f"{card}/allocations",
            form(document_id="31", stable_row_id="1", parts="10/1=10"),
        )
    assert second.status_code == 422
    with Session(engine) as db:
        assert len(db.scalars(select(AllocationVersion)).all()) == 1


def test_two_planners_allocating_one_product_go_one_after_the_other(
    engine: Engine, world: dict[str, int]
) -> None:
    """Planner 1 puts 30/1 = 50 on A and holds the transaction; planner 2 puts 31/1 = 50 on A.
    Planner 2 waits for the product's lock, then sees 50 of A's 60 taken: refused (both passed
    and together asked 100 of 60)."""
    with Session(engine) as db:
        two_shipments(db, world)
        db.commit()
    first = Session(engine)
    assert needs.allocate(first, ACTOR, 30, 1, [((10, 1), D(50))], True, MANUAL, "x") == "saved"
    outcome: list[object] = []

    def second() -> None:
        with Session(engine) as db:
            try:
                outcome.append(
                    needs.allocate(db, ACTOR, 31, 1, [((10, 1), D(50))], True, MANUAL, "x")
                )
                db.commit()
            except needs.InvalidValue as exc:
                outcome.append(exc)

    worker = threading.Thread(target=second)
    worker.start()
    time.sleep(0.5)
    assert worker.is_alive()  # waiting for the product's lock
    first.commit()
    first.close()
    worker.join(10)
    assert len(outcome) == 1 and isinstance(outcome[0], needs.InvalidValue)


def test_an_immediate_run_with_a_smaller_id_but_a_later_start_stays_current(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int]
) -> None:
    """An immediate run started at 10:01 gets its id first; the full run started at 10:00 (it
    waited for the queue's lock) gets a larger id. The current result is the immediate one: the
    choice and the order are both by the start."""
    with Session(engine) as db:
        product, warehouse = facts(db, world["product"], world["main"])
        planning_run.recalculate_pair(db, product, warehouse, NOW + timedelta(minutes=1))  # type: ignore[arg-type]
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        current = planning_run.current_result(db, world["product"], world["main"])
        assert current is not None
        assert db.get(PlanningRun, current.run_id).trigger == "immediate"  # type: ignore[union-attr]


def test_a_form_answered_not_found_can_be_corrected_and_sent_again(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int], card: str
) -> None:
    """A link to a row that does not exist: 404; the same form with the right row is saved."""
    with Session(engine) as db:
        db.add(line(10, 1, 60, reserve=True))
        needs.save_need(
            db, ACTOR, None, world["product"], world["main"], W10, D(60), "Chain", True, MANUAL, "x"
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        need_id = need.confirmed_need_id
        db.commit()
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    data = form(need_id=str(need_id), document_id="10", stable_row_id="9", quantity="60")
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        assert post_form(client, card, f"{card}/links", data).status_code == 404
        again = post_form(client, card, f"{card}/links", {**data, "stable_row_id": "1"})
    assert again.status_code == 200 and "уже была отправлена" not in again.text
    with Session(engine) as db:
        assert len(needs.current_links(db, [need_id])) == 1


# --- the narrow check of the verify-2 fixes (docs/reviews/2026-12-03-wp6-verify-3.md) ---------


def allocated_then_synchronised(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
    earlier_bases: list[int],
    earlier_amount: int,
) -> None:
    """Reserves A (10/1, linked to a need of 60) and B (11/1, unlinked) of 60 each; shipment 31/1
    of 10 of 10 February based on orders 10 and 11: room 120 > 10 — ambiguous, the card shows the
    form. The planner allocates 31/1 = 10 on A through it: saved, complete — no mark. Then the
    synchronisation brings shipment 30/1 of ``earlier_amount`` of 5 February based on
    ``earlier_bases``: it goes first and takes A in full, so 10 on A can no longer be applied."""
    with Session(engine) as db:
        db.add_all([line(10, 1, 60, reserve=True), line(11, 1, 60, reserve=True)])
        db.add(
            SalesLine(
                document_id=31,
                stable_row_id=1,
                doc_type="INVWAYBILL",
                doc_date=date(2027, 2, 10),
                warehouse_external_id=1,
                product_external_id=1,
                amount=D(10),
                base_documents=[10, 11],
            )
        )
        needs.save_need(
            db, ACTOR, None, world["product"], world["main"], W10, D(60), "Chain", True, MANUAL, "x"
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(60), True, MANUAL, "x")
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    assert f'action="{card}/allocations"' in client.get(card).text
    with mock.patch.object(planning_run, "utc_now", return_value=NOW + timedelta(minutes=1)):
        saved = post_form(
            client,
            card,
            f"{card}/allocations",
            form(document_id="31", stable_row_id="1", parts="10/1=10"),
        )
    assert saved.status_code == 200
    with Session(engine) as db:
        current = planning_run.current_result(db, world["product"], world["main"])
        assert current is not None and not {"ambiguous_shipment", "allocation_conflict"} & set(
            current.flags
        )
        db.add(
            SalesLine(
                document_id=30,
                stable_row_id=1,
                doc_type="INVWAYBILL",
                doc_date=date(2027, 2, 5),
                warehouse_external_id=1,
                product_external_id=1,
                amount=D(earlier_amount),
                base_documents=earlier_bases,
            )
        )
        db.commit()


def current_flags(engine: Engine, world: dict[str, int]) -> list[str]:
    with Session(engine) as db:
        current = planning_run.current_result(db, world["product"], world["main"])
        assert current is not None
        return list(current.flags)


def test_an_allocation_made_impossible_by_the_synchronisation_is_marked_and_removed_on_the_card(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    """The earlier shipment 30/1 of 120 on orders 10 and 11 takes A 60 and B 60. The run after
    the synchronisation: no calc_error (it was — the pair lost its result), the saved 10 on A is
    left out and the pair is marked "allocation conflict"; the card shows the form and the button
    to remove it. Sending 10 on A again is still refused (422). Removing it: saved as a second,
    inactive version, the pair recalculated at once — no mark, no error."""
    allocated_then_synchronised(engine, app, client, factory, world, card, [10, 11], 120)
    planning_run.run_all(factory, "test", NOW + timedelta(minutes=2))
    flags = current_flags(engine, world)
    assert "calc_error" not in flags and "allocation_conflict" in flags
    page = client.get(card).text
    assert f'action="{card}/allocations/off"' in page and "распределение не применимо" in page
    with mock.patch.object(planning_run, "utc_now", return_value=NOW + timedelta(minutes=3)):
        again = post_form(
            client,
            card,
            f"{card}/allocations",
            form(document_id="31", stable_row_id="1", parts="10/1=10"),
        )
        assert again.status_code == 422
        removed = post_form(
            client,
            card,
            f"{card}/allocations/off",
            form(document_id="31", stable_row_id="1"),
        )
    assert removed.status_code == 200
    flags = current_flags(engine, world)
    assert not {"calc_error", "allocation_conflict"} & set(flags)
    with Session(engine) as db:
        versions = db.scalars(select(AllocationVersion).order_by(AllocationVersion.id)).all()
        assert [v.active for v in versions] == [True, False]
        assert needs.manual_allocations(db) == {}


def test_an_allocation_made_impossible_by_the_synchronisation_is_corrected_on_the_card(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    """The earlier shipment 30/1 of 60 on order 10 only takes A in full; B keeps 60 open. The
    saved 10 on A is left out, the pair marked. The planner corrects it on the card to 10 on B:
    saved — B is open — and the pair recalculated at once without the mark."""
    allocated_then_synchronised(engine, app, client, factory, world, card, [10], 60)
    planning_run.run_all(factory, "test", NOW + timedelta(minutes=2))
    flags = current_flags(engine, world)
    assert "calc_error" not in flags and "allocation_conflict" in flags
    with mock.patch.object(planning_run, "utc_now", return_value=NOW + timedelta(minutes=3)):
        corrected = post_form(
            client,
            card,
            f"{card}/allocations",
            form(document_id="31", stable_row_id="1", parts="11/1=10"),
        )
    assert corrected.status_code == 200
    assert not {"calc_error", "allocation_conflict", "ambiguous_shipment"} & set(
        current_flags(engine, world)
    )
    with Session(engine) as db:
        assert needs.manual_allocations(db) == {(31, 1): [((11, 1), D(10))]}


def test_an_allocation_that_would_make_another_impossible_is_refused(
    engine: Engine, world: dict[str, int]
) -> None:
    """A (linked to a need of 60) and B (unlinked) of 60; shipment 30/1 of 60 of 5 February and
    31/1 of 10 of 10 February, both on orders 10 and 11. The draft gives 30/1 to B (unlinked
    first), so 10 of 31/1 on A is saved. Then 30/1 by hand as 60 on A would leave nothing on A
    for the saved 10 of 31/1 — a new conflict: refused, still one version."""
    with Session(engine) as db:
        db.add_all([line(10, 1, 60, reserve=True), line(11, 1, 60, reserve=True)])
        for document, day, amount in ((30, date(2027, 2, 5), 60), (31, date(2027, 2, 10), 10)):
            db.add(
                SalesLine(
                    document_id=document,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=day,
                    warehouse_external_id=1,
                    product_external_id=1,
                    amount=D(amount),
                    base_documents=[10, 11],
                )
            )
        needs.save_need(
            db, ACTOR, None, world["product"], world["main"], W10, D(60), "Chain", True, MANUAL, "x"
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(60), True, MANUAL, "x")
        assert needs.allocate(db, ACTOR, 31, 1, [((10, 1), D(10))], True, MANUAL, "x") == "saved"
        with pytest.raises(needs.InvalidValue):
            needs.allocate(db, ACTOR, 30, 1, [((10, 1), D(60))], True, MANUAL, "x")
        assert len(db.scalars(select(AllocationVersion)).all()) == 1


# --- the narrow check of the verify-3 fix (docs/reviews/2026-12-03-wp6-verify-4.md) -----------


def saved_on_a(engine: Engine, world: dict[str, int]) -> None:
    """A (10/1, linked to a need of 60) and B (11/1) of 60; shipment 31/1 of 10 of 10 February on
    orders 10 and 11, saved by hand as 10 on A."""
    with Session(engine) as db:
        db.add_all([line(10, 1, 60, reserve=True), line(11, 1, 60, reserve=True)])
        db.add(
            SalesLine(
                document_id=31,
                stable_row_id=1,
                doc_type="INVWAYBILL",
                doc_date=date(2027, 2, 10),
                warehouse_external_id=1,
                product_external_id=1,
                amount=D(10),
                base_documents=[10, 11],
            )
        )
        needs.save_need(
            db, ACTOR, None, world["product"], world["main"], W10, D(60), "Chain", True, MANUAL, "x"
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(60), True, MANUAL, "x")
        assert needs.allocate(db, ACTOR, 31, 1, [((10, 1), D(10))], True, MANUAL, "x") == "saved"
        db.commit()


def test_a_shipment_no_longer_based_on_the_named_line_is_shown_on_the_marked_card(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    """The synchronisation leaves order 11 the only base of 31/1: 10 on A cannot be applied, the
    draft gives 10 to B. A's pair is marked "allocation conflict", and its card shows 31/1 with
    the button to remove it (it found nothing: the shipment is no longer based on order 10).
    Removed: no mark."""
    saved_on_a(engine, world)
    with Session(engine) as db:
        db.execute(update(SalesLine).where(SalesLine.document_id == 31).values(base_documents=[11]))
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    assert "allocation_conflict" in current_flags(engine, world)
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    page = client.get(card).text
    assert f'action="{card}/allocations/off"' in page and "распределение не применимо" in page
    with mock.patch.object(planning_run, "utc_now", return_value=NOW + timedelta(minutes=1)):
        removed = post_form(
            client,
            card,
            f"{card}/allocations/off",
            form(document_id="31", stable_row_id="1"),
        )
    assert removed.status_code == 200
    assert not {"calc_error", "allocation_conflict"} & set(current_flags(engine, world))


def test_an_allocation_is_removed_whatever_amount_the_synchronisation_gave_the_line(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    """The synchronisation turns 31/1 into -1: the saved 10 on A cannot be applied, the pair is
    marked. Removing it through the card is saved (it was 422: 0 > -1 was checked first) and the
    mark goes."""
    saved_on_a(engine, world)
    with Session(engine) as db:
        db.execute(update(SalesLine).where(SalesLine.document_id == 31).values(amount=D(-1)))
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    assert "allocation_conflict" in current_flags(engine, world)
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    with mock.patch.object(planning_run, "utc_now", return_value=NOW + timedelta(minutes=1)):
        removed = post_form(
            client,
            card,
            f"{card}/allocations/off",
            form(document_id="31", stable_row_id="1"),
        )
    assert removed.status_code == 200
    assert not {"calc_error", "allocation_conflict"} & set(current_flags(engine, world))
    with Session(engine) as db:
        assert needs.manual_allocations(db) == {}


def test_removing_one_allocation_is_saved_even_when_it_makes_a_later_one_a_conflict(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    world: dict[str, int],
    card: str,
) -> None:
    """D-70: A (linked) and B of 60; shipment 30/1 of 60 of 5 February and 31/1 of 10 of 10
    February, both on orders 10 and 11. By hand: 30/1 — 5 on A (incomplete: the pair is marked
    ambiguous, the card shows it), 31/1 — 10 on B (B has 60 open: 30/1 took only A's 5). Removing
    30/1 through the card: its draft gives all 60 to B (unlinked first), so 10 of 31/1 on B can no
    longer be applied. The removal is saved anyway; 31/1 is a conflict, the pair is marked."""
    with Session(engine) as db:
        db.add_all([line(10, 1, 60, reserve=True), line(11, 1, 60, reserve=True)])
        for document, day, amount in ((30, date(2027, 2, 5), 60), (31, date(2027, 2, 10), 10)):
            db.add(
                SalesLine(
                    document_id=document,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=day,
                    warehouse_external_id=1,
                    product_external_id=1,
                    amount=D(amount),
                    base_documents=[10, 11],
                )
            )
        needs.save_need(
            db, ACTOR, None, world["product"], world["main"], W10, D(60), "Chain", True, MANUAL, "x"
        )
        (need,) = needs.current_needs(db, world["product"], world["main"])
        needs.save_link(db, ACTOR, None, need.confirmed_need_id, 10, 1, D(60), True, MANUAL, "x")
        assert needs.allocate(db, ACTOR, 30, 1, [((10, 1), D(5))], True, MANUAL, "x") == "saved"
        assert needs.allocate(db, ACTOR, 31, 1, [((11, 1), D(10))], True, MANUAL, "x") == "saved"
        db.commit()
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        removed = post_form(
            client,
            card,
            f"{card}/allocations/off",
            form(document_id="30", stable_row_id="1"),
        )
    assert removed.status_code == 200
    assert "allocation_conflict" in current_flags(engine, world)
    with Session(engine) as db:
        assert needs.manual_allocations(db) == {(31, 1): [((11, 1), D(10))]}


# --- the narrow check of the verify-4 fixes (docs/reviews/2026-12-03-wp6-verify-5.md) ----------


def test_a_shipment_left_without_any_reserving_base_is_shown_and_removed_on_the_card(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    """The synchronisation makes order 99 — no reserving line — the only base of 31/1. The
    shipment is still read for its active allocation (it fell out of the inputs, the saved 10 on
    A stayed active, unseen): no candidate, so 10 on A is a conflict touching A; A's pair is
    marked, its card shows the button; removed — no mark, no active allocation."""
    saved_on_a(engine, world)
    with Session(engine) as db:
        db.execute(update(SalesLine).where(SalesLine.document_id == 31).values(base_documents=[99]))
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    assert "allocation_conflict" in current_flags(engine, world)
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    page = client.get(card).text
    assert f'action="{card}/allocations/off"' in page and "распределение не применимо" in page
    with mock.patch.object(planning_run, "utc_now", return_value=NOW + timedelta(minutes=1)):
        removed = post_form(
            client,
            card,
            f"{card}/allocations/off",
            form(document_id="31", stable_row_id="1"),
        )
    assert removed.status_code == 200
    assert not {"calc_error", "allocation_conflict"} & set(current_flags(engine, world))
    with Session(engine) as db:
        assert needs.manual_allocations(db) == {}


def test_removing_with_parts_is_refused_and_keeps_the_allocation(
    engine: Engine, world: dict[str, int]
) -> None:
    """Removing stores no parts: a removal that names 10 on A is refused, the saved 10 on A stays
    active, still one version."""
    saved_on_a(engine, world)
    with Session(engine) as db:
        with pytest.raises(needs.InvalidValue):
            needs.allocate(db, ACTOR, 31, 1, [((10, 1), D(10))], False, MANUAL, "x")
        assert needs.manual_allocations(db) == {(31, 1): [((10, 1), D(10))]}
        assert len(db.scalars(select(AllocationVersion)).all()) == 1


# --- the deferred [P2] of the narrow check 6 (docs/reviews/2026-12-03-wp6-verify-6.md) ---------


def test_allocations_of_other_products_cost_no_query_each(
    engine: Engine, world: dict[str, int]
) -> None:
    """Thirty active allocations of another product's shipments: reading SKU-1's inputs reads no
    line one by one for them (it made thirty queries); the product's own lines come in one query."""
    from app.integrations.erply import read as erply_read
    from app.modules.supply_planner.models import Allocation

    with Session(engine) as db:
        for document in range(900, 930):
            entity = Allocation(document_id=document, stable_row_id=1)
            db.add(entity)
            db.flush()
            db.add(
                AllocationVersion(
                    allocation_id=entity.id,
                    parts=[{"document_id": 1, "stable_row_id": 1, "quantity": "1"}],
                    active=True,
                    origin="manual",
                    reason="x",
                    created_by_login="test",
                )
            )
        db.flush()
        product, _warehouse = facts(db, world["product"], world["main"])
        with mock.patch.object(erply_read, "sales_row", side_effect=AssertionError("one by one")):
            found = needs.product_inputs(db, product, AS_OF)  # type: ignore[arg-type]
    assert found.shipments == []
