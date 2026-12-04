"""Catalog reference screens of WP5 (D-69, CAT-01, CAT-03, CAT-05): warehouse roles, warehouses
without Erply, classes of sales document types, the legal entity's name."""

from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.catalog.models import (
    DocumentTypeClass,
    LegalEntity,
    LegalEntityName,
    Warehouse,
    WarehouseRole,
)
from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog
from app.core.credentials import service as credentials
from app.core.security.secret_box import SecretBox
from app.integrations.erply.models import SalesLine
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.conftest import make_person, post_form, sign_in

pytestmark = pytest.mark.db

PAGE = "/catalog/reference"
ACTOR = Actor(user_id=None, login="test")
BOX = SecretBox.parse(TEST_SECRET_KEYS)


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


def test_confirmed_needs_who_confirmed_it_and_when(engine: Engine, admin: TestClient) -> None:
    """D-49, D-61: "confirmed by KTS" names who in KTS confirmed it and on what date, apart from
    who saved it; without both, or with a future date, it is refused, never saved as one."""
    wid = warehouse(engine)
    form = {"warehouse_id": str(wid), "role": "planning", "origin": "confirmed", "reason": "Q-03"}
    for incomplete in (
        form,
        {**form, "confirmed_by": "подтвердили"},
        {**form, "confirmed_on": "2026-11-30"},
        {**form, "confirmed_by": "   ", "confirmed_on": "2026-11-30"},
        {**form, "confirmed_by": "Anatoli", "confirmed_on": "2999-01-01"},
        {**form, "confirmed_by": "Anatoli", "confirmed_on": "2026-02-30"},
    ):
        refused = post_form(admin, PAGE, "/catalog/warehouses/role", incomplete)
        assert refused.status_code == 422, incomplete
    with Session(engine) as db:
        assert db.scalars(select(WarehouseRole)).all() == []
    ok = post_form(
        admin,
        PAGE,
        "/catalog/warehouses/role",
        {**form, "confirmed_by": " Anatoli (KTS) ", "confirmed_on": "2026-11-30"},
    )
    assert ok.status_code == 200
    with Session(engine) as db:
        row = db.scalars(select(WarehouseRole)).one()
        assert (row.origin, row.confirmed_by, row.confirmed_on) == (
            "confirmed",
            "Anatoli (KTS)",
            date(2026, 11, 30),
        )
        assert row.created_by_login == "sp_admin"
    # A manual setting never carries a confirmation, even if the fields were filled.
    manual = {**form, "origin": "manual", "role": "excluded", "confirmed_by": "x"}
    assert post_form(admin, PAGE, "/catalog/warehouses/role", manual).status_code == 200
    with Session(engine) as db:
        current = db.scalars(select(WarehouseRole).where(WarehouseRole.valid_to.is_(None))).one()
        assert (current.origin, current.confirmed_by, current.confirmed_on) == (
            "manual",
            None,
            None,
        )


def test_names_and_reasons_of_blanks_are_refused(engine: Engine, admin: TestClient) -> None:
    wid = warehouse(engine)
    blank_reason = {"warehouse_id": str(wid), "role": "planning", "origin": "manual"}
    assert (
        post_form(
            admin, PAGE, "/catalog/warehouses/role", {**blank_reason, "reason": "    "}
        ).status_code
        == 422
    )
    assert post_form(admin, PAGE, "/catalog/warehouses", {"name": "   "}).status_code == 422
    with Session(engine) as db:
        assert db.scalars(select(WarehouseRole)).all() == []
        assert db.scalars(select(Warehouse).where(Warehouse.source_system == "manual")).all() == []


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
        # A creation answers with a redirect: reloading the page repeats a GET, not the POST.
        assert [r.status_code for r in response.history] == [303]
        assert response.status_code == 200 and "Склад добавлен" in response.text
    admin.get(f"{PAGE}?notice=warehouse_added")
    with Session(engine) as db:
        manual = db.scalars(
            select(Warehouse).where(Warehouse.source_system == "manual").order_by(Warehouse.id)
        ).all()
        assert [(w.name, w.external_id, w.code) for w in manual] == [
            ("Spain", 1, "ES"),
            ("Spain 2", 2, "ES"),
        ]
    assert len(journal(engine, "catalog.warehouse_added")) == 2


def test_the_page_shows_where_it_is(admin: TestClient) -> None:
    """Breadcrumbs (owner, 04.12.2026): home, settings, the settings section, the page itself."""
    page = admin.get(PAGE).text
    nav = page[page.index('<ol class="breadcrumb">') : page.index("</ol>")]
    assert '<a href="/">Главная</a>' in nav
    assert '<a href="/admin/settings">Настройки</a>' in nav
    assert '<a href="/admin/settings#section-supply_planner">Планирование закупок</a>' in nav
    assert 'aria-current="page">' in nav and nav.count("<a ") == 3


def test_document_types_come_from_the_data_and_get_classes(
    engine: Engine, admin: TestClient
) -> None:
    sales_line(engine, "INVWAYBILL", 1, date(2026, 11, 2))
    sales_line(engine, "INVWAYBILL", 2, date(2026, 11, 5))
    sales_line(engine, "CREDITINVOICE", 3, date(2026, 10, 1))
    page = admin.get(PAGE).text
    assert "INVWAYBILL" in page and "CREDITINVOICE" in page and "05.11.2026" in page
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
    # Only types the data has can be classified; the form takes them as the import stores them.
    unknown = {**form, "doc_type": "NOTINDATA"}
    assert post_form(admin, PAGE, "/catalog/document-types/class", unknown).status_code == 404


def test_any_stored_type_is_classified_and_a_missing_type_is_a_data_error(
    engine: Engine, admin: TestClient
) -> None:
    sales_line(engine, "SALE-V2", 1, date(2026, 11, 2))
    sales_line(engine, "?", 2, date(2026, 11, 3))
    page = admin.get(PAGE).text
    assert "Тип не указан в Erply" in page
    assert 'name="doc_type" value="?"' not in page  # no form for a type Erply did not give
    form = {"doc_type": "SALE-V2", "doc_class": "ignore", "origin": "manual", "reason": "Test"}
    assert post_form(admin, PAGE, "/catalog/document-types/class", form).status_code == 200
    missing = {**form, "doc_type": "?"}
    assert post_form(admin, PAGE, "/catalog/document-types/class", missing).status_code == 404
    with Session(engine) as db:
        assert [r.doc_type for r in db.scalars(select(DocumentTypeClass)).all()] == ["SALE-V2"]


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


def test_the_legal_entity_name_is_versioned_and_bound_to_the_erply_account(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "admin", ("core.admin",)))
    with Session(engine) as db:
        credentials.replace(db, BOX, ACTOR, "erply", credentials.Credentials("123456", "r", "pw"))
        db.commit()
    path = "/catalog/legal-entity"
    assert client.get(path).status_code == 200
    assert post_form(client, path, path, {"name": "KTS OÜ", "reason": "  "}).status_code == 422
    first = post_form(client, path, path, {"name": " KTS OÜ ", "reason": "From the contract"})
    assert first.status_code == 200 and "KTS OÜ" in first.text
    second = post_form(client, path, path, {"name": "KTS Baltic OÜ", "reason": "Renamed"})
    assert second.status_code == 200
    with Session(engine) as db:
        names = db.scalars(select(LegalEntityName).order_by(LegalEntityName.id)).all()
        assert [(n.name, n.erply_account, n.reason, n.valid_to is None) for n in names] == [
            ("KTS OÜ", "123456", "From the contract", False),
            ("KTS Baltic OÜ", "123456", "Renamed", True),
        ]
    entries = journal(engine, "catalog.legal_entity_named")
    assert [e.details for e in entries] == [
        {"changed": True, "reason": "From the contract", "account_bound": True},
        {"changed": True, "reason": "Renamed", "account_bound": True},
    ]
    # Another account becomes active: the name is shown as given for the previous one.
    with Session(engine) as db:
        credentials.replace(db, BOX, ACTOR, "erply", credentials.Credentials("654321", "r", "pw"))
        db.commit()
    assert "Имя задано для другого аккаунта Erply" in client.get(path).text
    # The settings screen links the legal entity for the platform administrator only.
    settings = client.get("/admin/settings").text
    assert 'href="/catalog/legal-entity"' in settings
    assert 'href="/catalog/reference"' not in settings  # core.admin is no planning administrator


def test_the_planning_screen_does_not_show_the_legal_entity_name(
    engine: Engine, admin: TestClient
) -> None:
    with Session(engine) as db:
        entity = db.scalars(select(LegalEntity)).one()
        db.add(
            LegalEntityName(
                legal_entity_id=entity.id, name="Secret Name OÜ", reason="Set", created_by_login="x"
            )
        )
        db.commit()
    assert "Secret Name OÜ" not in admin.get(PAGE).text  # D-63: core.settings only
