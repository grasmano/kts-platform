"""Catalog reference screens of WP5 (D-69, CAT-01, CAT-03, CAT-05): warehouse roles, warehouses
without Erply, classes of sales document types, the legal entity's name."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.catalog.models import DocumentTypeClass, LegalEntity, Warehouse, WarehouseRole
from app.core.audit.models import AuditLog
from app.integrations.erply.models import SalesLine
from tests.integration.conftest import make_person, post_form, sign_in

pytestmark = pytest.mark.db

PAGE = "/catalog/reference"


def warehouse(engine: Engine, external_id: int = 1, name: str = "Main") -> int:
    with Session(engine) as db:
        row = Warehouse(source_system="erply", external_id=external_id, name=name)
        db.add(row)
        db.commit()
        return row.id


def sales_line(engine: Engine, doc_type: str, doc_id: int, day: date) -> None:
    with Session(engine) as db:
        db.add(
            SalesLine(
                document_id=doc_id,
                stable_row_id=1,
                doc_type=doc_type,
                doc_date=day,
                amount=Decimal(1),
            )
        )
        db.commit()


def journal(engine: Engine, action: str) -> list[AuditLog]:
    with Session(engine) as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action)).all())


@pytest.fixture
def admin(engine: Engine, app: FastAPI, client: TestClient) -> TestClient:
    sign_in(client, make_person(engine, app, "sp_admin", ("supply_planner.admin",)))
    return client


def test_a_role_change_is_a_new_version_with_author_reason_and_journal(
    engine: Engine, admin: TestClient
) -> None:
    wid = warehouse(engine)
    page = admin.get(PAGE)
    assert page.status_code == 200
    assert "Main" in page.text and "нет данных" in page.text  # no role yet: no data, no default
    form = {"warehouse_id": str(wid), "origin": "manual", "reason": "Main stock for planning"}
    first = post_form(admin, PAGE, "/catalog/warehouses/role", {**form, "role": "planning"})
    assert first.status_code == 200
    second = post_form(admin, PAGE, "/catalog/warehouses/role", {**form, "role": "excluded"})
    assert second.status_code == 200
    with Session(engine) as db:
        rows = db.scalars(select(WarehouseRole).order_by(WarehouseRole.id)).all()
        assert [(r.role, r.valid_to is None) for r in rows] == [
            ("planning", False),
            ("excluded", True),
        ]
        assert rows[0].valid_to == rows[1].valid_from
        assert {r.created_by_login for r in rows} == {"sp_admin"}
        assert {r.reason for r in rows} == {"Main stock for planning"}
    entries = journal(engine, "catalog.warehouse_role_set")
    assert [(e.details["before"], e.details["after"]) for e in entries] == [
        (None, "planning"),
        ("planning", "excluded"),
    ]
    assert {e.module for e in entries} == {"catalog"}


def test_the_same_value_again_adds_no_version(engine: Engine, admin: TestClient) -> None:
    wid = warehouse(engine)
    form = {"warehouse_id": str(wid), "role": "planning", "origin": "manual", "reason": "Planning"}
    post_form(admin, PAGE, "/catalog/warehouses/role", form)
    again = post_form(admin, PAGE, "/catalog/warehouses/role", form)
    assert "новая версия не создана" in again.text
    with Session(engine) as db:
        assert len(db.scalars(select(WarehouseRole)).all()) == 1
    assert len(journal(engine, "catalog.warehouse_role_set")) == 1


def test_confirmed_needs_who_confirmed_it(engine: Engine, admin: TestClient) -> None:
    """D-49, D-61: "confirmed by KTS" names its source; without one it is refused, not saved as
    a confirmation."""
    wid = warehouse(engine)
    form = {"warehouse_id": str(wid), "role": "planning", "origin": "confirmed", "reason": "Q-03"}
    refused = post_form(admin, PAGE, "/catalog/warehouses/role", form)
    assert refused.status_code == 422
    with Session(engine) as db:
        assert db.scalars(select(WarehouseRole)).all() == []
    ok = post_form(
        admin,
        PAGE,
        "/catalog/warehouses/role",
        {**form, "confirmed_source": "Anatoli, e-mail 01.12.2026"},
    )
    assert ok.status_code == 200
    with Session(engine) as db:
        row = db.scalars(select(WarehouseRole)).one()
        assert (row.origin, row.confirmed_source) == ("confirmed", "Anatoli, e-mail 01.12.2026")


def test_unknown_values_and_fields_are_refused(engine: Engine, admin: TestClient) -> None:
    wid = warehouse(engine)
    base = {"warehouse_id": str(wid), "origin": "manual", "reason": "Planning"}
    assert (
        post_form(admin, PAGE, "/catalog/warehouses/role", {**base, "role": "hub"}).status_code
        == 422
    )
    extra = {**base, "role": "planning", "is_admin": "1"}
    assert post_form(admin, PAGE, "/catalog/warehouses/role", extra).status_code == 422
    missing = {**base, "role": "planning", "warehouse_id": "999999"}
    assert post_form(admin, PAGE, "/catalog/warehouses/role", missing).status_code == 404
    with Session(engine) as db:
        assert db.scalars(select(WarehouseRole)).all() == []


def test_a_warehouse_without_erply_is_added_and_kept_apart(
    engine: Engine, admin: TestClient
) -> None:
    warehouse(engine, external_id=1)
    for name in ("Spain", "Spain 2"):
        response = post_form(admin, PAGE, "/catalog/warehouses", {"name": name, "code": "ES"})
        assert response.status_code == 200
    with Session(engine) as db:
        manual = db.scalars(
            select(Warehouse).where(Warehouse.source_system == "manual").order_by(Warehouse.id)
        ).all()
        assert [(w.name, w.external_id, w.code) for w in manual] == [
            ("Spain", 1, "ES"),
            ("Spain 2", 2, "ES"),
        ]
    assert len(journal(engine, "catalog.warehouse_added")) == 2


def test_document_types_come_from_the_data_and_get_classes(
    engine: Engine, admin: TestClient
) -> None:
    sales_line(engine, "INVWAYBILL", 1, date(2026, 11, 2))
    sales_line(engine, "INVWAYBILL", 2, date(2026, 11, 5))
    sales_line(engine, "CREDITINVOICE", 3, date(2026, 10, 1))
    page = admin.get(PAGE).text
    assert "INVWAYBILL" in page and "CREDITINVOICE" in page and "2026-11-05" in page
    form = {"doc_type": "INVWAYBILL", "doc_class": "demand", "origin": "manual", "reason": "Sale"}
    assert post_form(admin, PAGE, "/catalog/document-types/class", form).status_code == 200
    changed = {**form, "doc_class": "ignore", "reason": "Not a sale after all"}
    assert post_form(admin, PAGE, "/catalog/document-types/class", changed).status_code == 200
    with Session(engine) as db:
        rows = db.scalars(select(DocumentTypeClass).order_by(DocumentTypeClass.id)).all()
        assert [(r.doc_type, r.doc_class, r.valid_to is None) for r in rows] == [
            ("INVWAYBILL", "demand", False),
            ("INVWAYBILL", "ignore", True),
        ]
    entries = journal(engine, "catalog.document_class_set")
    assert [e.details["after"] for e in entries] == ["demand", "ignore"]
    bad = {**form, "doc_type": "INV WAYBILL"}
    assert post_form(admin, PAGE, "/catalog/document-types/class", bad).status_code == 422


def test_the_reference_screens_need_their_permissions(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    viewer = make_person(engine, app, "viewer", ("supply_planner.viewer",))
    sign_in(client, viewer)
    assert client.get(PAGE).status_code == 403
    assert client.get("/catalog/legal-entity").status_code == 403
    denials = journal(engine, "auth.access_denied")
    assert {d.details["permission"] for d in denials} == {
        "supply_planner.admin",
        "core.settings",
    }


def test_the_legal_entity_is_named_by_the_platform_administrator(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "admin", ("core.admin",)))
    page = client.get("/catalog/legal-entity")
    assert page.status_code == 200
    saved = post_form(client, "/catalog/legal-entity", "/catalog/legal-entity", {"name": "KTS OÜ"})
    assert saved.status_code == 200
    with Session(engine) as db:
        entity = db.scalars(select(LegalEntity)).one()
        assert (entity.name, entity.updated_by_login) == ("KTS OÜ", "admin")
    # The journal keeps that the name changed, not the name.
    entries = journal(engine, "catalog.legal_entity_named")
    assert [e.details for e in entries] == [{"changed": True}]
    # The settings screen links both reference screens for whoever may use them.
    settings = client.get("/admin/settings").text
    assert 'href="/catalog/legal-entity"' in settings
    assert 'href="/catalog/reference"' not in settings  # core.admin is no planning administrator
