"""Data quality screen of WP5 (CAT-06, D-69). Expected issues are read off the synthetic products
by hand: zero counts as no data, the price is checked for presence only. The parameters are
judged as the calculation uses them (owner 10.12.2026): the product's own, else the default —
the only factory of its only manufacturer, the package from Erply (an assumption, Q-27)."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.catalog.models import Brand, Product, Supplier, Warehouse
from app.core.audit.journal import Actor
from app.core.credentials import service as credentials
from app.core.origin import Origin
from app.core.security.secret_box import SecretBox
from app.core.types import utc_now
from app.integrations.erply.models import DatasetFreshness, SalesLine, StockState
from app.modules.supply_planner.services import data_quality, logistics, reference, sku
from app.modules.supply_planner.web import data_quality as data_quality_web
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.conftest import make_person, sign_in

pytestmark = pytest.mark.db

PAGE = "/supply-planner/data-quality"
ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")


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
                # Weight only, no dimensions, no package data: nothing stands in for the package.
                product(
                    7,
                    18,
                    length=None,
                    width=None,
                    height=None,
                    volume=None,
                    packages=None,
                ),
                # Nothing in Erply, but the package set for the product: no issue left.
                product(
                    8, 18, gross_weight=None, length=None, width=None, height=None, volume=None
                ),
                Warehouse(source_system="erply", external_id=1, name="Main"),
                Warehouse(source_system="erply", external_id=2, name="Poland"),
                SalesLine(
                    document_id=1,
                    stable_row_id=1,
                    doc_type="INVWAYBILL",
                    doc_date=date(2026, 11, 2),
                    amount=Decimal(1),
                ),
                SalesLine(
                    document_id=2,
                    stable_row_id=1,
                    doc_type="?",
                    doc_date=date(2026, 11, 3),
                    amount=Decimal(1),
                ),
                # Product 6 (no manufacturer of the module): reserving rows sum to 7 at warehouse
                # 1, while Erply's reserve there is 10.
                SalesLine(
                    document_id=3,
                    stable_row_id=1,
                    doc_type="ORDER",
                    doc_date=date(2026, 11, 4),
                    warehouse_external_id=1,
                    product_external_id=6,
                    amount=Decimal(7),
                    reserve_goods=True,
                ),
            ]
        )
        db.flush()
        stock_product = db.scalars(select(Product).where(Product.external_id == 6)).one()
        main = db.scalars(select(Warehouse).where(Warehouse.external_id == 1)).one()
        now = utc_now()
        db.add(
            StockState(
                product_id=stock_product.id,
                warehouse_id=main.id,
                physical=Decimal(20),
                reserved=Decimal(10),
                available=Decimal(10),
                reconstructed_zero=False,
                changed_at=now,
                checked_at=now,
            )
        )
        db.flush()
        _, maker_one = reference.save_manufacturer(
            db,
            ACTOR,
            None,
            reference.ManufacturerValues("Maker One", True, (18,), ()),
            MANUAL,
            "Planning",
        )
        assert maker_one is not None
        # Maker One has one active factory (with MOQ and a multiple), Maker Two none.
        logistics.save_factory(
            db,
            ACTOR,
            None,
            logistics.FactoryValues(maker_one, "Plant", Decimal(50), Decimal(10), True),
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
        own = db.scalars(select(Product).where(Product.external_id == 8)).one()
        sku.save(
            db,
            ACTOR,
            own.id,
            sku.SkuValues(None, None, None, Decimal("0.06"), Decimal(15), None, None, "active"),
            MANUAL,
            "Planning",
        )
        db.commit()


def test_the_report_names_each_missing_parameter(engine: Engine, seeded: None) -> None:
    with Session(engine) as db:
        found = data_quality.report(db)
    assert found.products_checked == 7  # product 6 belongs to no manufacturer of the module
    by_product = {item.product.external_id: item.issues for item in found.products}
    erply = "package_from_product"  # Erply's dimensions or weight stand in (Q-27)
    no_factory = ("no_factory", "no_moq", "no_multiple")
    assert by_product == {
        # Complete: the default factory gives MOQ and the multiple; the package is Erply's.
        1: (erply,),
        2: ("no_weight", erply),
        3: ("no_dimensions", erply),
        # Maker Two has no factory: no MOQ or multiple either; the price is information only.
        4: (*no_factory, erply, "no_price"),
        # Two manufacturers: no default factory is guessed.
        5: (*no_factory, "two_manufacturers", erply),
        7: ("no_dimensions", erply),  # the weight is Erply's
        # 8: nothing in Erply, its own package and the default factory — not listed.
    }
    assert [w.name for w in found.warehouses_without_role] == ["Main", "Poland"]
    assert found.unclassified_types == [("INVWAYBILL", 1), ("ORDER", 1)]
    assert found.untyped_lines == 1  # a document Erply gave without a type: a data error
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
    assert "Исправить" not in page.text  # the fix links lead to admin screens: not for a viewer


def test_the_screen_needs_the_planner_view_permission(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "auditor", ("logistics_audit.viewer",)))
    assert client.get(PAGE).status_code == 403


def test_every_reserve_mismatch_is_shown_before_manufacturers_matter(
    engine: Engine, seeded: None
) -> None:
    """E12: product 6 belongs to no manufacturer of the module, its mismatch is still shown."""
    with Session(engine) as db:
        found = data_quality.report(db)
    assert found.reserve_mismatches == [(6, 1, Decimal(7), Decimal(10))]


def test_long_lists_are_paged_and_counts_stay_whole(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    seeded: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(data_quality_web, "PAGE_SIZE", 2)
    sign_in(client, make_person(engine, app, "sp_admin", ("supply_planner.admin",)))
    first = client.get(PAGE).text
    second = client.get(f"{PAGE}?page=2").text
    assert "P1" in first and "P2" in first and "P3" not in first
    assert "P3" in second and "P4" in second and "P2" not in second
    for text in (first, second):
        assert "С замечаниями: 6." in text  # the count is over every product
    assert "Исправить" in first  # the module administrator gets the links
    assert client.get(f"{PAGE}?page=0").status_code == 422


def test_every_list_of_the_screen_is_paged(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    seeded: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Warehouses without a role and document types without a class are paged like products."""
    monkeypatch.setattr(data_quality_web, "PAGE_SIZE", 1)
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    first = client.get(PAGE).text
    second = client.get(f"{PAGE}?wpage=2&tpage=2").text
    assert "Main" in first and "Poland" not in first
    assert "Poland" in second
    assert "<code>INVWAYBILL</code>" in first and "<code>ORDER</code>" not in first
    assert "<code>ORDER</code>" in second


def erply_freshness(engine: Engine, **last_success: datetime | None) -> None:
    """Working Erply credentials and the given last success per data set."""
    box = SecretBox.parse(TEST_SECRET_KEYS)
    with Session(engine) as db:
        credentials.replace(
            db, box, ACTOR, "erply", credentials.Credentials("123456", "reader", "pw")
        )
        for dataset, success in last_success.items():
            db.add(DatasetFreshness(account="123456", dataset=dataset, last_success_at=success))
        db.commit()


def test_the_screen_shows_when_each_data_set_was_last_read_and_what_is_stale(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    """E03: the module's screen shows the last successful synchronisation of each data set and
    marks the stale ones, as the Integrations page does."""
    now = utc_now()
    erply_freshness(engine, catalog=now, stock=now - timedelta(days=30), sales=now, purchases=now)
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    page = client.get(PAGE)
    assert page.status_code == 200
    assert "Свежесть данных" in page.text and "Остатки и резервы" in page.text
    assert page.text.count(">устарели</span>") == 1  # stock only
    assert "Часть данных устарела" in page.text


def test_fresh_data_carries_no_stale_mark(engine: Engine, app: FastAPI, client: TestClient) -> None:
    now = utc_now()
    erply_freshness(engine, catalog=now, stock=now, sales=now, purchases=now)
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    page = client.get(PAGE)
    assert "Последняя успешная" in page.text
    assert ">устарели</span>" not in page.text and "Часть данных устарела" not in page.text


def test_without_synchronisation_every_data_set_is_stale(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    page = client.get(PAGE)
    assert page.text.count(">устарели</span>") == 4
    assert "Часть данных устарела" in page.text
