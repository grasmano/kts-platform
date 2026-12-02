"""The forecast of a product in a warehouse from the database (WP6 slice 6; SUP-07, SUP-08, SP01,
SP02): demand history, manual plan, parameters, settings N and K, overrides. Expected values by
hand; 1 March 2027 is a Monday."""

from datetime import date, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.catalog import service as catalog_service
from app.catalog.models import Brand, Product, Warehouse
from app.core import settings_store
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.integrations.erply.models import SalesLine
from app.modules.supply_planner.services import forecast, plan, recalc, reference, sku

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")
START = date(2027, 3, 1)
D = Decimal


@pytest.fixture
def world(engine: Engine) -> dict[str, int]:
    """Regular sales of 10, 14 and 12 in the three weeks before 1 March 2027."""
    with Session(engine) as db:
        db.add(Brand(source_system="erply", external_id=18, name="Brand A"))
        product = Product(
            source_system="erply", external_id=1, name="Heater", code="SKU-1", brand_external_id=18
        )
        main = Warehouse(source_system="erply", external_id=1, name="Main")
        db.add_all([product, main])
        db.flush()
        catalog_service.set_warehouse_role(db, ACTOR, main.id, "planning", MANUAL, "plan")
        catalog_service.set_document_class(db, ACTOR, "INVWAYBILL", "demand", MANUAL, "x")
        reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker", True, (18,), ()), MANUAL, "x"
        )
        for i, (day, amount) in enumerate(
            ((date(2027, 2, 9), 10), (date(2027, 2, 16), 14), (date(2027, 2, 23), 12))
        ):
            db.add(
                SalesLine(
                    document_id=i + 1,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=day,
                    warehouse_external_id=1,
                    product_external_id=1,
                    amount=D(amount),
                )
            )
        settings_store.change(db, ACTOR, "supply_planner.history_weeks", "4", None)
        settings_store.change(db, ACTOR, "supply_planner.blend_weeks", "8", None)
        ids = {"product": product.id, "main": main.id}
        db.commit()
    return ids


def pair(db: Session, world: dict[str, int]) -> tuple[object, object]:
    product = next(p for p in sku.module_products(db) if p.id == world["product"])
    warehouse = next(w for w in sku.planning_warehouses(db) if w.id == world["main"])
    return product, warehouse


def test_the_forecast_of_a_pair(engine: Engine, world: dict[str, int]) -> None:
    """N = 4: the weeks of 1, 8, 15 and 22 February; the first is before the first sale, so it is no
    history (D-70): H = (10 + 14 + 12) / 3 = 12; w = 3 / 8 = 0.375; plan 20, manual March 1.5, no
    growth: 0.625·20 + 0.375·12·1.5 = 12.5 + 6.75 = 19.25. An override of -25 in week 1 cuts it to
    zero; taken back, 19.25 again."""
    with Session(engine) as db:
        sku.save_in_warehouse(
            db,
            ACTOR,
            world["product"],
            world["main"],
            sku.WarehouseValues(None, None, None, None, (D(1), D(1), D("1.5")) + (D(1),) * 9, None),
            MANUAL,
            "x",
        )
        plan.save_plan(
            db,
            ACTOR,
            world["product"],
            world["main"],
            {START + timedelta(weeks=i): D(20) for i in range(4)},
            "range",
            MANUAL,
            "x",
        )
        product, warehouse = pair(db, world)
        result = forecast.forecast_of(db, product, warehouse, START, 4)  # type: ignore[arg-type]
        assert (result.h, result.w, result.seasonality_source) == (D(12), D("0.375"), "manual")
        assert [w.forecast for w in result.weeks] == [D("19.25")] * 4
        forecast.save_override(
            db,
            ACTOR,
            None,
            world["product"],
            world["main"],
            START + timedelta(weeks=1),
            START + timedelta(weeks=1),
            "units",
            D(-25),
            True,
            MANUAL,
            "chain delisted",
        )
        db.commit()
        corrected = forecast.forecast_of(db, product, warehouse, START, 4)  # type: ignore[arg-type]
        assert [w.forecast for w in corrected.weeks] == [D("19.25"), D(0), D("19.25"), D("19.25")]
        (only,) = forecast.current_overrides(db, world["product"], world["main"])
        forecast.save_override(
            db,
            ACTOR,
            only.override_id,
            world["product"],
            world["main"],
            only.first_week,
            only.last_week,
            only.kind,
            only.amount,
            False,
            MANUAL,
            "back",
        )
        db.commit()
        back = forecast.forecast_of(db, product, warehouse, START, 4)  # type: ignore[arg-type]
        assert [w.forecast for w in back.weeks] == [D("19.25")] * 4
        assert len(recalc.pending(db)) == 1  # one pending scope: the whole module (no factory)


def test_wrong_overrides_are_refused(engine: Engine, world: dict[str, int]) -> None:
    args = (ACTOR, None, world["product"], world["main"])
    with Session(engine) as db:
        for first, last, kind, amount, name in (
            (START + timedelta(days=1), START + timedelta(days=8), "units", D(1), "weeks"),
            (START + timedelta(weeks=2), START, "units", D(1), "weeks"),
            (START, START, "other", D(1), "kind"),
            (START, START, "value", D(-1), "amount"),
            (START, START, "percent", D(-101), "amount"),
        ):
            with pytest.raises(forecast.InvalidValue, match=name):
                forecast.save_override(db, *args, first, last, kind, amount, True, MANUAL, "x")
        assert (
            forecast.save_override(
                db,
                ACTOR,
                None,
                424242,
                world["main"],
                START,
                START,
                "units",
                D(1),
                True,
                MANUAL,
                "x",
            )
            == "missing"
        )
