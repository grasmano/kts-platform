"""Product parameters of WP6 slice 2 (SUP-02, SUP-11, D-14, D-51, D-62): versions, the factory's
defaults of MOQ and multiple, the price behind ``financials``, parameters per warehouse, the
workbook of bindings to factories, the module's settings. Synthetic data only."""

import io
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.catalog import service as catalog_service
from app.catalog.models import Brand, Product, Warehouse
from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog
from app.core.origin import Origin
from app.core.settings_store import definition
from app.modules.supply_planner.models import RecalcRequest, SkuVersion
from app.modules.supply_planner.services import logistics, recalc, reference, sku
from tests.integration.conftest import csrf_from, make_person, other_client, post_form, sign_in

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")
LIST = "/supply-planner/admin/skus"


def journal(engine: Engine, action: str) -> list[AuditLog]:
    with Session(engine) as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action)).all())


@pytest.fixture
def world(engine: Engine) -> dict[str, int]:
    """One manufacturer in the module (brand 18) with two products and a factory; a planning
    warehouse and one excluded; a product of another brand that is not the module's."""
    with Session(engine) as db:
        db.add(Brand(source_system="erply", external_id=18, name="Brand A"))
        products = [
            Product(
                source_system="erply",
                external_id=i,
                name=f"Heater {i}",
                code=f"SKU-{i}",
                brand_external_id=brand,
            )
            for i, brand in ((1, 18), (2, 18), (3, 99))
        ]
        planning = Warehouse(source_system="erply", external_id=1, name="Main")
        excluded = Warehouse(source_system="erply", external_id=2, name="Outlet")
        db.add_all([*products, planning, excluded])
        db.flush()
        catalog_service.set_warehouse_role(db, ACTOR, planning.id, "planning", MANUAL, "plan")
        catalog_service.set_warehouse_role(db, ACTOR, excluded.id, "excluded", MANUAL, "no")
        _, maker = reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker One", True, (18,), ()), MANUAL, "x"
        )
        assert maker
        _, plant = logistics.save_factory(
            db,
            ACTOR,
            None,
            logistics.FactoryValues(maker, "Plant 1", Decimal(100), Decimal(24), True),
            MANUAL,
            "x",
        )
        _, plant2 = logistics.save_factory(
            db,
            ACTOR,
            None,
            logistics.FactoryValues(maker, "Plant 2", None, None, True),
            MANUAL,
            "x",
        )
        assert plant and plant2
        db.execute(delete(RecalcRequest))
        ids = {
            "p1": products[0].id,
            "p2": products[1].id,
            "foreign": products[2].id,
            "planning": planning.id,
            "excluded": excluded.id,
            "plant": plant,
            "plant2": plant2,
        }
        db.commit()
    return ids


def values(**changes: Any) -> sku.SkuValues:
    base = sku.SkuValues(None, None, None, Decimal("0.134"), Decimal("12.5"), None, None, "active")
    return sku.SkuValues(**{**base.__dict__, **changes})


def test_parameters_are_versions_and_queue_their_factory(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        first = sku.save(db, ACTOR, world["p1"], values(factory_id=world["plant"]), MANUAL, "set")
        same = sku.save(db, ACTOR, world["p1"], values(factory_id=world["plant"]), MANUAL, "again")
        moved = sku.save(db, ACTOR, world["p1"], values(factory_id=world["plant2"]), MANUAL, "mv")
        db.commit()
        rows = db.scalars(select(SkuVersion).order_by(SkuVersion.id)).all()
        pending = [r.scope for r in recalc.pending(db)]
    assert (first, same, moved) == ("saved", "unchanged", "saved")
    assert [(r.factory_id, r.valid_to is None) for r in rows] == [
        (world["plant"], False),
        (world["plant2"], True),
    ]
    # The move touches both factories; the first save asked for the first one alone.
    assert pending == [
        {"all": False, "factories": [world["plant"]], "pairs": []},
        {"all": False, "factories": sorted([world["plant"], world["plant2"]]), "pairs": []},
    ]


def test_the_products_own_moq_wins_over_the_factory_default(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        plant = logistics.current_factories(db)[0]
        assert plant.name == "Plant 1"
        own = sku.save(db, ACTOR, world["p1"], values(moq=Decimal(50)), MANUAL, "x")
        assert own == "saved"
        rule = sku.order_rule(sku.current(db, world["p1"]), plant)
        assert (rule.moq, rule.moq_source, rule.multiple, rule.multiple_source) == (
            Decimal(50),
            "product",
            Decimal(24),
            "factory",
        )
        nothing = sku.order_rule(None, None)
        assert (nothing.moq, nothing.moq_source) == (None, "none")


def test_wrong_parameters_are_refused(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        for wrong, name in (
            (values(moq=Decimal(0)), "moq"),
            (values(pack_volume_m3=Decimal(-1)), "pack_volume_m3"),
            (values(lifecycle="dead"), "lifecycle"),
            (values(analog_product_id=world["p1"], analog_coefficient=Decimal(1)), "analog_self"),
            (values(analog_product_id=world["foreign"], analog_coefficient=Decimal(1)), "analog"),
            (values(analog_product_id=world["p2"]), "analog_pair"),
            (values(factory_id=424242), "factory"),
        ):
            with pytest.raises(sku.InvalidValue, match=name):
                sku.save(db, ACTOR, world["p1"], wrong, MANUAL, "x")
        # A product outside the module's manufacturers is not planned here.
        assert sku.save(db, ACTOR, world["foreign"], values(), MANUAL, "x") == "missing"


def test_the_price_stays_when_other_parameters_change_and_never_reaches_the_journal(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        sku.save_price(db, ACTOR, world["p1"], Decimal("731.25"), "EUR", MANUAL, "price list")
        sku.save(db, ACTOR, world["p1"], values(moq=Decimal(60)), MANUAL, "MOQ")
        with pytest.raises(sku.InvalidValue, match="currency"):
            sku.save_price(db, ACTOR, world["p1"], Decimal(1), "eur", MANUAL, "x")
        with pytest.raises(sku.InvalidValue, match="price_pair"):
            sku.save_price(db, ACTOR, world["p1"], Decimal(1), None, MANUAL, "x")
        db.commit()
        row = sku.current(db, world["p1"])
    assert row is not None and (row.purchase_price, row.currency, row.moq) == (
        Decimal("731.25"),
        "EUR",
        Decimal(60),
    )
    entries = journal(engine, "supply_planner.sku_saved")
    assert [e.details["price_changed"] for e in entries] == [True, False]
    assert all("731" not in str(e.details) for e in entries)


def test_parameters_in_a_warehouse(engine: Engine, world: dict[str, int]) -> None:
    good = sku.WarehouseValues(
        None, "weeks", Decimal(4), Decimal("10.5"), tuple(Decimal(1) for _ in range(12)), None
    )
    with Session(engine) as db:
        sku.save(db, ACTOR, world["p1"], values(factory_id=world["plant"]), MANUAL, "x")
        db.execute(delete(RecalcRequest))
        assert (
            sku.save_in_warehouse(db, ACTOR, world["p1"], world["planning"], good, MANUAL, "x")
            == "saved"
        )
        # Only planning warehouses are planned.
        assert (
            sku.save_in_warehouse(db, ACTOR, world["p1"], world["excluded"], good, MANUAL, "x")
            == "missing"
        )
        for wrong, name in (
            (sku.WarehouseValues(None, "weeks", None, None, None, None), "reserve_pair"),
            (sku.WarehouseValues(None, "units", Decimal(-1), None, None, None), "reserve_value"),
            (sku.WarehouseValues(None, None, None, Decimal(-100), None, None), "growth_pct"),
            (sku.WarehouseValues(None, None, None, None, None, Decimal("1.5")), "blend_weight"),
            (
                sku.WarehouseValues(None, None, None, None, (Decimal(1),) * 11, None),
                "seasonality",
            ),
        ):
            with pytest.raises(sku.InvalidValue, match=name):
                sku.save_in_warehouse(db, ACTOR, world["p1"], world["planning"], wrong, MANUAL, "x")
        db.commit()
        stored = sku.current_in_warehouses(db, world["p1"])[world["planning"]]
        pending = [r.scope for r in recalc.pending(db)]
    assert (stored.reserve_kind, stored.reserve_value, stored.growth_pct) == (
        "weeks",
        Decimal(4),
        Decimal("10.5"),
    )
    assert stored.seasonality == ["1"] * 12
    assert pending == [
        {"all": False, "factories": [], "pairs": [[world["plant"], world["planning"]]]}
    ]


def test_settings_of_the_calculation_recalculate_and_default_to_the_assumption() -> None:
    basis = definition("supply_planner.stock_basis")
    assert (basis.default, basis.choices, basis.recalculates) == (
        "available",
        ("available", "physical"),
        True,
    )
    for key, default in (("history_weeks", 52), ("blend_weeks", 26), ("order_window_weeks", 4)):
        item = definition(f"supply_planner.{key}")
        assert (item.default, item.integer, item.recalculates) == (default, True, True)


# --- binding workbook ----------------------------------------------------------------------------


def workbook(rows: list[tuple[object, object]]) -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["code", "factory"])
    for row in rows:
        sheet.append(list(row))
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_a_workbook_binds_products_to_factories(engine: Engine, world: dict[str, int]) -> None:
    rows = sku.read_bindings("bind.xlsx", workbook([("SKU-1", "Plant 1"), ("SKU-2", " plant 2 ")]))
    with Session(engine) as db:
        result = sku.import_bindings(db, ACTOR, rows, MANUAL, "factory list")
        db.commit()
        bound = {p: r.factory_id for p, r in sku.current_all(db).items()}
    assert (result.rows, result.saved, result.errors) == (2, 2, ())
    assert bound == {world["p1"]: world["plant"], world["p2"]: world["plant2"]}
    assert len(journal(engine, "supply_planner.sku_factories_imported")) == 1


def test_one_bad_row_saves_nothing(engine: Engine, world: dict[str, int]) -> None:
    data = workbook(
        [
            ("SKU-1", "Plant 1"),
            ("SKU-3", "Plant 1"),  # not a product of the module
            ("SKU-2", "Plant 9"),
            ("SKU-1", "Plant 2"),  # the same product to another factory
        ]
    )
    with Session(engine) as db:
        result = sku.import_bindings(db, ACTOR, sku.read_bindings("b.xlsx", data), MANUAL, "x")
        db.commit()
        assert sku.current_all(db) == {}
    assert result.errors == (
        (3, "unknown_product"),
        (4, "unknown_factory"),
        (5, "conflicting_rows"),
    )


# --- screens -----------------------------------------------------------------------------------


@pytest.fixture
def admin(engine: Engine, app: FastAPI, client: TestClient) -> TestClient:
    sign_in(client, make_person(engine, app, "sp_admin", ("supply_planner.admin",)))
    return client


def origin_form(**fields: str) -> dict[str, str]:
    return {"origin": "manual", "reason": "Set up for planning", **fields}


def test_the_price_needs_financials(
    engine: Engine, world: dict[str, int], app: FastAPI, client: TestClient
) -> None:
    with Session(engine) as db:
        sku.save_price(db, ACTOR, world["p1"], Decimal("731.25"), "EUR", MANUAL, "x")
        db.commit()
    card = f"{LIST}/{world['p1']}"
    sign_in(client, make_person(engine, app, "sp_admin", ("supply_planner.admin",)))
    page = client.get(card)
    assert page.status_code == 200 and "731" not in page.text and "Закупочная цена" not in page.text
    refused = post_form(
        client, card, f"{card}/price", origin_form(purchase_price="1", currency="EUR")
    )
    assert refused.status_code == 403
    other = other_client(app)
    sign_in(
        other,
        make_person(engine, app, "buyer", ("supply_planner.admin", "supply_planner.financials")),
    )
    shown = other.get(card)
    assert "731.25" in shown.text
    # Financials alone do not open the administration of parameters.
    alone = other_client(app)
    sign_in(alone, make_person(engine, app, "finance", ("supply_planner.financials",)))
    assert (
        post_form(alone, "/", f"{card}/price", origin_form(purchase_price="1", currency="EUR"))
    ).status_code == 403
    saved = post_form(
        other, card, f"{card}/price", origin_form(purchase_price="742,5", currency="eur")
    )
    assert saved.status_code == 200
    with Session(engine) as db:
        row = sku.current(db, world["p1"])
    assert row is not None and (row.purchase_price, row.currency) == (Decimal("742.5"), "EUR")


def test_the_card_saves_parameters_and_refuses_partial_seasonality(
    engine: Engine, world: dict[str, int], admin: TestClient
) -> None:
    card = f"{LIST}/{world['p1']}"
    saved = post_form(
        admin,
        card,
        card,
        origin_form(factory_id=str(world["plant"]), moq="", order_multiple="12", lifecycle="new"),
    )
    assert saved.status_code == 200
    # MOQ from the factory (100), multiple of the product (12).
    assert "MOQ 100 (умолчание завода), кратность 12 (товара)" in saved.text
    target = f"{card}/warehouses/{world['planning']}"
    partial = post_form(
        admin, card, target, origin_form(s1="1.2", reserve_kind="units", reserve_value="10")
    )
    assert partial.status_code == 422 and "все 12 коэффициентов" in partial.text
    # Owner, UAT of Gate 5: the two reserve fields had one label; each has its own now, and the
    # refusal of a value without its kind names both.
    assert "Резерв: в чём" in partial.text and "Резерв: сколько" in partial.text
    half = post_form(admin, card, target, origin_form(reserve_value="2"))
    assert half.status_code == 422
    assert "«Резерв: в чём» (штуки или недели покрытия) и «Резерв: сколько»" in half.text
    excluded = post_form(admin, card, f"{card}/warehouses/{world['excluded']}", origin_form())
    assert excluded.status_code == 404
    for bad in ({"moq": "1e3"}, {"extra": "1"}, {"lifecycle": "dead"}):
        assert post_form(admin, card, card, origin_form(**bad)).status_code == 422, bad


def test_the_import_screen(engine: Engine, world: dict[str, int], admin: TestClient) -> None:
    page = admin.get(LIST)
    token = csrf_from(page.text)
    good = admin.post(
        f"{LIST}/import",
        data={**origin_form(), "csrf_token": token},
        files={"workbook": ("bind.xlsx", workbook([("SKU-1", "Plant 1")]))},
    )
    assert good.status_code == 200 and "Привязка загружена" in good.text
    not_a_book = admin.post(
        f"{LIST}/import",
        data={**origin_form(), "csrf_token": token},
        files={"workbook": ("bind.xlsx", b"not a workbook")},
    )
    assert not_a_book.status_code == 422
    bad = admin.post(
        f"{LIST}/import",
        data={**origin_form(), "csrf_token": token},
        files={"workbook": ("bind.xlsx", workbook([("SKU-404", "Plant 1")]))},
    )
    assert bad.status_code == 422 and "не найден среди товаров модуля" in bad.text


def test_the_screens_need_the_module_administrator(
    engine: Engine, world: dict[str, int], app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    assert client.get(LIST).status_code == 403
    assert client.get(f"{LIST}/{world['p1']}").status_code == 403
    refused = client.post(f"{LIST}/{world['p1']}", data=origin_form(lifecycle="new"))
    assert refused.status_code in {401, 403}
    with Session(engine) as db:
        assert sku.current_all(db) == {}


def test_growth_and_seasonality_of_a_group(
    engine: Engine, world: dict[str, int], admin: TestClient
) -> None:
    """D-13: both products of group 5 get the group's growth in the planning warehouse; a reserve
    set on one of them stays."""
    from app.catalog.models import ProductGroup

    with Session(engine) as db:
        db.add(ProductGroup(source_system="erply", external_id=5, name="Water heaters"))
        for product in db.scalars(select(Product).where(Product.external_id.in_([1, 2]))):
            product.group_external_id = 5
        sku.save_in_warehouse(
            db,
            ACTOR,
            world["p1"],
            world["planning"],
            sku.WarehouseValues(None, "units", Decimal(10), None, None, None),
            MANUAL,
            "x",
        )
        db.commit()
    form = {
        "group_id": "5",
        "warehouse_id": str(world["planning"]),
        "growth_pct": "12,5",
        "origin": "manual",
        "reason": "Group plan 2027",
    }
    response = post_form(admin, LIST, f"{LIST}/group", form)
    assert response.status_code == 200 and "Записано товарам группы" in response.text
    with Session(engine) as db:
        one = sku.current_in_warehouses(db, world["p1"])[world["planning"]]
        two = sku.current_in_warehouses(db, world["p2"])[world["planning"]]
    assert (one.growth_pct, one.reserve_value) == (Decimal("12.5"), Decimal(10))
    assert two.growth_pct == Decimal("12.5")
    missing = post_form(admin, LIST, f"{LIST}/group", {**form, "group_id": "77"})
    assert missing.status_code == 404
