"""Defaults instead of typing hundreds of products (owner 10.12.2026; D-73, slice 9). The world and
its hand calculation are those of ``test_supply_planner_run`` (168 to order), but the product has
nothing of its own: the factory is the maker's only one (MOQ 100, multiple 24 — its defaults), the
package is Erply's box 500 x 400 x 300 mm = 0.06 m³ with the gross weight 25 kg (rule Q-27, an
assumption), the reserve is the module's default 0 units. The calculation is the same: 168. The
product's own values win and lift the assumption."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Product
from app.core import settings_store
from app.modules.supply_planner.models import PlanningResult
from app.modules.supply_planner.services import (
    approval,
    composition,
    drafts,
    logistics,
    order_origin,
    orders,
    sku,
)
from app.modules.supply_planner.services import run as planning_run
from tests.integration.conftest import make_person, sign_in
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, NOW, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal


@pytest.fixture
def bare(engine: Engine, world: dict[str, int]) -> dict[str, int]:
    """The product with nothing of its own; Erply's box and gross weight; the default reserve."""
    with Session(engine) as db:
        db.execute(
            update(Product)
            .where(Product.id == world["product"])
            .values(
                length=D(500),
                width=D(400),
                height=D(300),
                gross_weight=D(25),
                net_weight=D(22),
                volume=D(4200),  # Erply's own volume: its unit is unknown, not used
            )
        )
        sku.save(db, ACTOR, world["product"], sku.EMPTY, MANUAL, "defaults")
        sku.save_in_warehouse(
            db,
            ACTOR,
            world["product"],
            world["main"],
            sku.WarehouseValues(None, None, None, None, None, None),
            MANUAL,
            "defaults",
        )
        settings_store.change(db, ACTOR, "supply_planner.default_reserve_kind", "units", None)
        settings_store.change(db, ACTOR, "supply_planner.default_reserve_value", "0", None)
        db.commit()
    return world


def only(engine: Engine, run_id: int) -> PlanningResult:
    with Session(engine) as db:
        (found,) = planning_run.results(db, run_id)
        return found


def test_the_run_takes_the_defaults_and_names_their_sources(
    engine: Engine, factory: sessionmaker[Session], bare: dict[str, int]
) -> None:
    found = only(engine, planning_run.run_all(factory, "test", NOW))
    assert (found.quantity, found.deadline) == (D(168), date(2027, 3, 1))
    assert found.inputs["package_volume"] == "0.06"
    assert (found.inputs["reserve_kind"], found.inputs["reserve_value"]) == ("units", "0")
    sources = found.result["sources"]
    assert sources["factory_from"] == "default"
    assert sources["moq"]["from"] == "factory" and sources["multiple"]["from"] == "factory"
    assert sources["package"] == {"volume": "erply", "weight": "erply"}
    assert sources["reserve"] == {"from": "setting"}
    # The package rests on Erply: the rule Q-27 is used, still an assumption (D-49).
    assert "package_dimensions" in found.result["assumptions"]
    assert "no_package" not in found.result["incomplete"]


def test_without_a_default_reserve_the_reserve_is_missing(
    engine: Engine, factory: sessionmaker[Session], bare: dict[str, int]
) -> None:
    with Session(engine) as db:
        settings_store.change(db, ACTOR, "supply_planner.default_reserve_kind", "none", None)
        db.commit()
    found = only(engine, planning_run.run_all(factory, "test", NOW))
    assert found.inputs["reserve_kind"] is None
    assert found.result["sources"]["reserve"] == {"from": "none"}
    assert "no_reserve" in found.result["incomplete"]


def test_the_products_own_values_win_and_lift_the_assumption(
    engine: Engine, factory: sessionmaker[Session], bare: dict[str, int]
) -> None:
    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        sku.save(
            db,
            ACTOR,
            bare["product"],
            sku.SkuValues(plant.factory_id, None, None, D("0.134"), D(30), None, None, "active"),
            MANUAL,
            "measured",
        )
        sku.save_in_warehouse(
            db,
            ACTOR,
            bare["product"],
            bare["main"],
            sku.WarehouseValues(None, "units", D(0), None, None, None),
            MANUAL,
            "own",
        )
        db.commit()
    found = only(engine, planning_run.run_all(factory, "test", NOW))
    assert found.inputs["package_volume"] == "0.134"
    sources = found.result["sources"]
    assert sources["factory_from"] == "product"
    assert sources["package"] == {"volume": "product", "weight": "product"}
    assert sources["reserve"] == {"from": "product"}
    assert "package_dimensions" not in found.result["rules_used"]


def test_a_draft_lays_erplys_package_and_approval_waits_for_q27(
    engine: Engine, factory: sessionmaker[Session], bare: dict[str, int]
) -> None:
    planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        (order_id,) = drafts.build(db, ACTOR, "x").created
        order = orders.get(db, order_id)
        assert order is not None and order.factory_id == plant.factory_id
        (item,) = composition.items_of(db, order.factory_id, order.state.lines)
        assert (item.unit_volume, item.unit_weight, item.multiple) == (D("0.06"), D(25), D(24))
        line = order_origin.origins(db, order)[bare["product"]]
        assert line.package == "erply" and "package_dimensions" in line.assumptions
        reasons = approval.readiness(db, order, date(2027, 3, 1)).lines[bare["product"]]
        assert "assumption:package_dimensions" in reasons
        assert "no_package" not in reasons and "no_moq" not in reasons
        db.rollback()


def test_the_screens_show_where_each_value_comes_from(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    bare: dict[str, int],
) -> None:
    planning_run.run_all(factory, "test", NOW)
    sign_in(
        client,
        make_person(engine, app, "sp_admin", ("supply_planner.admin", "supply_planner.viewer")),
    )
    params = client.get(f"/supply-planner/admin/skus/{bare['product']}").text
    assert "завод Plant (единственный завод производителя)" in params
    assert "объём 0.06 м³ (из Erply (допущение))" in params
    assert "масса 25 кг (из Erply (допущение))" in params
    assert "Резерв не задан — действует умолчание модуля: 0 (штук)." in params
    listed = client.get("/supply-planner/admin/skus").text
    assert "(по умолчанию)" in listed and ">Erply</span>" in listed
    card = client.get(f"/supply-planner/sku/{bare['product']}/{bare['main']}").text
    assert "завод — единственный завод производителя" in card
    assert "Объём упаковки, м³ — из Erply (допущение)" in card
    assert "Минимальный резерв — по умолчанию модуля" in card
