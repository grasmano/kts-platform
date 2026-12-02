"""Manual plans of WP6 slice 5 (SUP-06, B13): versions of the whole plan, the tools on the screen,
the workbook (all or nothing, its weeks replace those weeks), permissions. Expected values by
hand; 4 January 2027 is a Monday."""

import io
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.catalog import service as catalog_service
from app.catalog.models import Brand, Product, Warehouse
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.integrations.erply.models import SalesLine
from app.modules.supply_planner.models import ManualPlanVersion, RecalcRequest
from app.modules.supply_planner.services import plan, recalc, reference
from app.modules.supply_planner.web import plans as plans_web
from tests.integration.conftest import csrf_from, make_person, post_form, sign_in

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")
W1 = date(2027, 1, 4)
D = Decimal


@pytest.fixture
def world(engine: Engine) -> dict[str, int]:
    with Session(engine) as db:
        db.add(Brand(source_system="erply", external_id=18, name="Brand A"))
        new = Product(
            source_system="erply",
            external_id=1,
            name="New heater",
            code="NEW-1",
            brand_external_id=18,
        )
        old = Product(
            source_system="erply",
            external_id=2,
            name="Old heater",
            code="OLD-2",
            brand_external_id=18,
        )
        main = Warehouse(source_system="erply", external_id=1, name="Main")
        db.add_all([new, old, main])
        db.flush()
        catalog_service.set_warehouse_role(db, ACTOR, main.id, "planning", MANUAL, "plan")
        catalog_service.set_document_class(db, ACTOR, "INVWAYBILL", "demand", MANUAL, "x")
        reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker", True, (18,), ()), MANUAL, "x"
        )
        # The old product sold 20 in the week of 28 December 2026.
        db.add(
            SalesLine(
                document_id=1,
                stable_row_id=1,
                doc_type="INVWAYBILL",
                doc_date=date(2026, 12, 29),
                warehouse_external_id=1,
                product_external_id=2,
                amount=D(20),
            )
        )
        db.execute(delete(RecalcRequest))
        ids = {"new": new.id, "old": old.id, "main": main.id}
        db.commit()
    return ids


def test_a_plan_is_versioned_as_a_whole(engine: Engine, world: dict[str, int]) -> None:
    first = {W1: D(10), W1 + timedelta(weeks=1): D("2.5")}
    with Session(engine) as db:
        assert (
            plan.save_plan(db, ACTOR, world["new"], world["main"], first, "range", MANUAL, "x")
            == "saved"
        )
        # The same weeks by another tool are the same plan.
        assert (
            plan.save_plan(db, ACTOR, world["new"], world["main"], first, "import", MANUAL, "x")
            == "unchanged"
        )
        assert (
            plan.save_plan(
                db, ACTOR, world["new"], world["main"], {W1: D(10)}, "range", MANUAL, "x"
            )
            == "saved"
        )
        for wrong in ({W1: D(-1)}, {W1 + timedelta(days=1): D(1)}):
            with pytest.raises(plan.InvalidValue):
                plan.save_plan(db, ACTOR, world["new"], world["main"], wrong, "range", MANUAL, "x")
        db.commit()
        versions = db.scalars(select(ManualPlanVersion).order_by(ManualPlanVersion.id)).all()
        pending = recalc.pending(db)
    assert [v.weeks for v in versions] == [
        {"2027-01-04": "10", "2027-01-11": "2.5"},
        {"2027-01-04": "10"},
    ]
    assert len(pending) == 1 and pending[0].scope["all"] is True  # no factory set: everything


def workbook(rows: list[tuple[object, ...]]) -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["code", "warehouse", "week", "quantity"])
    for row in rows:
        sheet.append(list(row))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_a_workbook_replaces_its_weeks_and_keeps_the_others(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        plan.save_plan(
            db,
            ACTOR,
            world["new"],
            world["main"],
            {W1: D(10), W1 + timedelta(weeks=1): D(5)},
            "range",
            MANUAL,
            "x",
        )
        rows = plan.read_rows(
            "p.xlsx",
            workbook(
                [
                    ("NEW-1", "main", date(2027, 1, 13), 7),  # Wednesday of week 2
                    ("OLD-2", "Main", "2027-01-04", "3,5"),
                ]
            ),
        )
        result = plan.import_rows(db, ACTOR, rows, MANUAL, "sales plan 2027")
        db.commit()
        new = plan.current_plan(db, world["new"], world["main"])
        old = plan.current_plan(db, world["old"], world["main"])
    assert (result.plans, result.saved, result.errors) == (2, 2, ())
    assert new == {W1: D(10), W1 + timedelta(weeks=1): D(7)}
    assert old == {W1: D("3.5")}


def test_one_bad_row_saves_no_plan(engine: Engine, world: dict[str, int]) -> None:
    rows = plan.read_rows(
        "p.xlsx",
        workbook(
            [
                ("NEW-1", "Main", date(2027, 1, 4), 7),
                ("NEW-1", "Nowhere", date(2027, 1, 4), 7),
                ("NEW-1", "Main", "not a day", 7),
                ("NEW-1", "Main", date(2027, 1, 11), -1),
                ("NEW-1", "Main", date(2027, 1, 5), 8),  # the same week as row 2, another value
            ]
        ),
    )
    with Session(engine) as db:
        result = plan.import_rows(db, ACTOR, rows, MANUAL, "x")
        db.commit()
        assert plan.current_plan(db, world["new"], world["main"]) == {}
    assert result.errors == (
        (3, "unknown_warehouse"),
        (4, "bad_day"),
        (5, "bad_quantity"),
        (6, "conflicting_rows"),
    )


# --- screen ------------------------------------------------------------------------------------


@pytest.fixture
def planner(engine: Engine, app: FastAPI, client: TestClient) -> TestClient:
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    return client


def origin(**fields: str) -> dict[str, str]:
    return {"origin": "manual", "reason": "Plan for the launch", **fields}


def test_the_tools_on_the_screen(
    engine: Engine, world: dict[str, int], planner: TestClient
) -> None:
    page = f"/supply-planner/plans/{world['new']}/{world['main']}"
    with mock.patch.object(plans_web, "today", return_value=date(2027, 1, 6)):
        even = post_form(
            planner, page, f"{page}/even", origin(total="5200", first_day="2027-01-06")
        )
        assert even.status_code == 200 and "Сумма на 104 недели: 5200" in even.text
        months = post_form(
            planner,
            page,
            f"{page}/months",
            origin(
                total="1200",
                first_day="2027-01-04",
                m1="60",
                m2="40",
                **{f"m{m}": "0" for m in range(3, 13)},
            ),
        )
        assert months.status_code == 200
        bad_shares = post_form(
            planner,
            page,
            f"{page}/months",
            origin(total="1200", first_day="2027-01-04", **{f"m{m}": "10" for m in range(1, 13)}),
        )
        assert bad_shares.status_code == 422
        ranged = post_form(
            planner,
            page,
            f"{page}/range",
            origin(first_day="2027-03-01", last_day="2027-03-08", quantity="9"),
        )
        assert ranged.status_code == 200
        started = post_form(planner, page, f"{page}/start", origin(start_day="2027-01-12"))
        assert started.status_code == 200
        # The analog's regular demand of the last 52 weeks (20 in the week of 28 December 2026)
        # times 0.5, moved 52 weeks ahead.
        analog = post_form(
            planner,
            page,
            f"{page}/analog",
            origin(
                source_product_id=str(world["old"]),
                source="history",
                coefficient="0.5",
                shift_weeks="52",
            ),
        )
        assert analog.status_code == 200
    with Session(engine) as db:
        versions = db.scalars(select(ManualPlanVersion).order_by(ManualPlanVersion.id)).all()
    assert [v.tool for v in versions] == ["even", "months", "range", "start", "history"]
    assert versions[1].weeks["2027-01-04"] == "180" and versions[1].weeks["2027-02-01"] == "120"
    assert versions[2].weeks["2027-03-01"] == versions[2].weeks["2027-03-08"] == "9"
    assert "2027-01-04" not in versions[3].weeks and versions[3].weeks["2027-01-11"] == "180"
    assert versions[4].weeks == {"2027-12-27": "10"}


def test_the_import_screen_and_permissions(
    engine: Engine, world: dict[str, int], app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    assert client.get("/supply-planner/plans").status_code == 403
    planner = TestClient(app, base_url=str(client.base_url), headers=dict(client.headers))
    planner.cookies.clear()
    sign_in(planner, make_person(engine, app, "planner", ("supply_planner.editor",)))
    token = csrf_from(planner.get("/supply-planner/plans").text)
    response = planner.post(
        "/supply-planner/plans/import",
        data={**origin(), "csrf_token": token},
        files={"workbook": ("p.xlsx", workbook([("NEW-1", "Main", date(2027, 1, 4), 5)]))},
    )
    assert response.status_code == 200 and "Планы загружены" in response.text
