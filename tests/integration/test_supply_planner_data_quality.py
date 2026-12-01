"""Data quality screen of WP5 (CAT-06, D-69). Expected issues are read off the synthetic products
by hand: zero counts as no data, the price is checked for presence only."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.catalog.models import Brand, Product, Supplier, Warehouse
from app.core.audit.journal import Actor
from app.integrations.erply.models import SalesLine
from app.modules.supply_planner.services import data_quality, reference
from tests.integration.conftest import make_person, sign_in

pytestmark = pytest.mark.db

PAGE = "/supply-planner/data-quality"
ACTOR = Actor(user_id=None, login="test")
MANUAL = reference.Origin("manual")


def product(external_id: int, brand: int, supplier: int | None = None, **values: object) -> Product:
    complete: dict[str, object] = {
        "gross_weight": Decimal("12.5"),
        "length": Decimal("0.5"),
        "width": Decimal("0.4"),
        "height": Decimal("0.3"),
        "reorder_multiple": Decimal(1),
        "purchase_price": Decimal("731.25"),
        "packages": [{"packageType": "box"}],
    }
    complete.update(values)
    return Product(
        source_system="erply",
        external_id=external_id,
        name=f"Product {external_id}",
        code=f"P{external_id}",
        brand_external_id=brand,
        supplier_external_id=supplier,
        **complete,
    )


@pytest.fixture
def seeded(engine: Engine) -> None:
    with Session(engine) as db:
        db.add_all(
            [
                Brand(source_system="erply", external_id=18, name="Brand A"),
                Brand(source_system="erply", external_id=19, name="Brand B"),
                Supplier(source_system="erply", external_id=7, name="Supplier B"),
                product(1, 18),  # complete
                product(2, 18, gross_weight=Decimal(0), net_weight=None),  # zero is no data
                product(3, 18, volume=None, height=Decimal(0)),
                product(4, 19, reorder_multiple=None, purchase_price=None, packages=None),
                product(5, 18, supplier=7),  # brand of one manufacturer, supplier of the other
                product(6, 99),  # a brand of no manufacturer: not checked
                Warehouse(source_system="erply", external_id=1, name="Main"),
                Warehouse(source_system="erply", external_id=2, name="Poland"),
                SalesLine(
                    document_id=1,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=date(2026, 11, 2),
                    amount=Decimal(1),
                ),
            ]
        )
        db.flush()
        reference.save_manufacturer(
            db,
            ACTOR,
            None,
            reference.ManufacturerValues("Maker One", True, (18,), ()),
            MANUAL,
            "Planning",
        )
        reference.save_manufacturer(
            db,
            ACTOR,
            None,
            reference.ManufacturerValues("Maker Two", True, (19,), (7,)),
            MANUAL,
            "Planning",
        )
        db.commit()


def test_the_report_names_each_missing_parameter(engine: Engine, seeded: None) -> None:
    with Session(engine) as db:
        found = data_quality.report(db)
    assert found.products_checked == 5  # product 6 belongs to no manufacturer of the module
    by_product = {item.product.external_id: item.issues for item in found.products}
    assert by_product == {
        2: ("no_weight",),
        3: ("no_dimensions",),
        4: ("no_reorder_multiple", "no_price", "no_packages"),
        5: ("two_manufacturers",),
    }
    assert [w.name for w in found.warehouses_without_role] == ["Main", "Poland"]
    assert found.unclassified_types == [("INVWAYBILL", 1)]
    assert found.counts["no_weight"] == 1 and found.counts["two_manufacturers"] == 1


def test_the_screen_shows_issues_but_never_a_price(
    engine: Engine, app: FastAPI, client: TestClient, seeded: None
) -> None:
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    page = client.get(PAGE)
    assert page.status_code == 200
    assert "нет массы" in page.text and "у двух производителей" in page.text
    assert "Maker One, Maker Two" in page.text
    assert "731" not in page.text  # the price value stays behind supply_planner.financials


def test_the_screen_needs_the_planner_view_permission(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "auditor", ("logistics_audit.viewer",)))
    assert client.get(PAGE).status_code == 403
