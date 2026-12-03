"""XLSX of an approved order (WP7 slice 7; ORD-07, D-46, O08). The order of the screens tests:
120 of SKU-1 for Main, ETA 23 April 2027; SKU-1 priced 100 EUR."""

import io
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app.catalog.models import Product
from app.core.audit.models import AuditLog
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.services import orders, sku
from tests.integration.conftest import make_person, sign_in
from tests.integration.test_supply_planner_order_screens import LIST, at_now, order_id
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, factory, world

pytestmark = pytest.mark.db

__all__ = ["at_now", "factory", "order_id", "world"]

D = Decimal


def approve(engine: Engine, order: int, world: dict[str, int]) -> None:
    with Session(engine) as db:
        found = orders.get(db, order)
        assert found is not None
        orders.save(
            db,
            ACTOR,
            order,
            domain.State(
                domain.APPROVED,
                found.state.container_type,
                found.state.route,
                found.state.eta,
                found.state.lines,
                found.state.containers,
            ),
            "approve",
            "x",
        )
        sku.save_price(db, ACTOR, world["product"], D(100), "EUR", MANUAL, "x")
        db.execute(update(Product).where(Product.id == world["product"]).values(name="=SUM(1)"))
        db.commit()


def rows(content: bytes) -> list[tuple[object, ...]]:
    sheet = load_workbook(io.BytesIO(content), read_only=True).active
    assert sheet is not None
    return [tuple(r) for r in sheet.iter_rows(values_only=True)]


def test_o08_the_export_with_money_and_formulas_neutralised(
    engine: Engine, app: FastAPI, client: TestClient, order_id: int, world: dict[str, int]
) -> None:
    """With financials: number, Erply id 1, code SKU-1, the name kept as text ('=SUM(1) — never a
    formula), 120, Main, 23 April, the assumptions of the result; price 100 EUR, cost 12 000;
    the last row the order's freight (no rate set: "нет данных"). Again — the same number."""
    approve(engine, order_id, world)
    sign_in(
        client,
        make_person(engine, app, "buyer", ("supply_planner.viewer", "supply_planner.financials")),
    )
    first = client.get(f"{LIST}/{order_id}/export.xlsx")
    assert first.status_code == 200
    assert f"SP-{order_id:06d}.xlsx" in first.headers["content-disposition"]
    header, line, total = rows(first.content)
    assert header[0] == "Номер заказа" and "Перевозка по строке" in header
    number = f"SP-{order_id:06d}"
    assert line[:7] == (number, 1, "SKU-1", "'=SUM(1)", 120, "Main", "2027-04-23")
    assert "stock_basis (Q-07)" in str(line[7])  # every run leans on the stock basis
    assert line[8] == (
        "MOQ: ручная настройка; Кратность: ручная настройка; "
        "Срок маршрута: ручная настройка; Упаковка: ручная настройка"
    )  # D-61: the class of each critical input, MOQ and multiple from the factory
    assert line[9:12] == (100, "EUR", 12000)
    assert total[0] == number and total[3] == "Перевозка по заказу" and total[12] == "нет данных"
    again = client.get(f"{LIST}/{order_id}/export.xlsx")
    assert rows(again.content)[1][0] == number
    with Session(engine) as db:
        logged = db.scalars(
            select(AuditLog).where(AuditLog.action == "supply_planner.order_exported")
        ).all()
    assert len(logged) == 2 and logged[0].details == {
        "number": number,
        "status": "approved",
        "financials": True,
    }


def test_without_financials_no_money_and_a_draft_is_not_exported(
    engine: Engine, app: FastAPI, client: TestClient, order_id: int, world: dict[str, int]
) -> None:
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    assert client.get(f"{LIST}/{order_id}/export.xlsx").status_code == 409
    approve(engine, order_id, world)
    header, line = rows(client.get(f"{LIST}/{order_id}/export.xlsx").content)
    assert len(header) == 9 and len(line) == 9 and "Цена" not in header


def test_the_eta_unknown_is_no_data(engine: Engine, world: dict[str, int]) -> None:
    from app.core.i18n import translate
    from app.modules.supply_planner.services import logistics, order_export

    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        state = domain.State(
            domain.DRAFT, None, None, None, (domain.Line(world["product"], D(24)),)
        )
        made = orders.create(
            db, ACTOR, plant.factory_id, world["main"], date(2027, 3, 8), state, "x"
        )
        orders.save(
            db,
            ACTOR,
            made,
            domain.State(domain.APPROVED, None, None, None, state.lines),
            "approve",
            "x",
        )
        found = orders.get(db, made)
        assert found is not None
        content = order_export.export(db, found, False, "ru").content
    assert rows(content)[1][6] == translate("supply_planner.ui.no_data", "ru")
