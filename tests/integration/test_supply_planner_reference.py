"""Manufacturers and container types of WP5 (D-65, D-68, D-69): versions, the module's brand set,
validation and permissions. Two synthetic manufacturers: none is special in code (D-65)."""

from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.catalog.models import Brand, Supplier
from app.core.audit.models import AuditLog
from app.modules.supply_planner.models import ContainerTypeVersion, ManufacturerVersion
from app.modules.supply_planner.services import reference
from tests.integration.conftest import make_person, post_form, sign_in

pytestmark = pytest.mark.db

PAGE = "/supply-planner/admin/reference"


def seed_catalog(engine: Engine) -> None:
    with Session(engine) as db:
        db.add_all(
            [
                Brand(source_system="erply", external_id=18, name="Brand A"),
                Brand(source_system="erply", external_id=19, name="Brand B"),
                Brand(source_system="erply", external_id=20, name="Brand C"),
                Supplier(source_system="erply", external_id=7, name="Factory Supplier"),
            ]
        )
        db.commit()


def journal(engine: Engine, action: str) -> list[AuditLog]:
    with Session(engine) as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action)).all())


@pytest.fixture
def admin(engine: Engine, app: FastAPI, client: TestClient) -> TestClient:
    seed_catalog(engine)
    sign_in(client, make_person(engine, app, "sp_admin", ("supply_planner.admin",)))
    return client


def manufacturer(name: str, brands: list[str], *, in_module: bool = True) -> Any:
    form: dict[str, Any] = {
        "manufacturer_id": "0",
        "name": name,
        "brand_ids": brands,
        "origin": "manual",
        "reason": "Set up for planning",
    }
    if in_module:
        form["in_module"] = "true"
    return form


def test_two_manufacturers_make_the_module_brand_set(engine: Engine, admin: TestClient) -> None:
    page = admin.get(PAGE)
    assert page.status_code == 200 and "Brand A" in page.text
    for form in (
        manufacturer("Maker One", ["18"]),
        {**manufacturer("Maker Two", ["19"]), "supplier_ids": ["7"]},
        manufacturer("Maker Three", ["20"], in_module=False),
    ):
        assert (
            post_form(admin, PAGE, "/supply-planner/admin/manufacturers", form).status_code == 200
        )
    with Session(engine) as db:
        current = reference.current_manufacturers(db)
        assert [
            (m.name, m.in_module, m.brand_external_ids, m.supplier_external_ids) for m in current
        ] == [
            ("Maker One", True, [18], []),
            ("Maker Three", False, [20], []),
            ("Maker Two", True, [19], [7]),
        ]
        # Only manufacturers in the module bring their brands into the set (D-69).
        assert reference.module_brand_ids(db) == {18, 19}
    created = journal(engine, "supply_planner.manufacturer_saved")
    assert [e.details["created"] for e in created] == [True, True, True]
    assert created[1].details["suppliers"] == [7]


def test_a_manufacturer_change_is_a_new_version(engine: Engine, admin: TestClient) -> None:
    post_form(admin, PAGE, "/supply-planner/admin/manufacturers", manufacturer("Maker One", ["18"]))
    with Session(engine) as db:
        mid = reference.current_manufacturers(db)[0].manufacturer_id
    changed = {**manufacturer("Maker One", ["18", "19"]), "manufacturer_id": str(mid)}
    assert post_form(admin, PAGE, "/supply-planner/admin/manufacturers", changed).status_code == 200
    again = post_form(admin, PAGE, "/supply-planner/admin/manufacturers", changed)
    assert "новая версия не создана" in again.text
    with Session(engine) as db:
        rows = db.scalars(select(ManufacturerVersion).order_by(ManufacturerVersion.id)).all()
        assert [(r.brand_external_ids, r.valid_to is None) for r in rows] == [
            ([18], False),
            ([18, 19], True),
        ]
        assert rows[0].valid_to == rows[1].valid_from
    unknown = {**changed, "manufacturer_id": "999999"}
    assert post_form(admin, PAGE, "/supply-planner/admin/manufacturers", unknown).status_code == 404


def test_container_types_keep_exact_values(engine: Engine, admin: TestClient) -> None:
    form = {
        "container_type_id": "0",
        "name": "40HC",
        "volume_m3": "67,7",  # a decimal comma, as typed in Russian
        "max_weight_kg": "26500",
        "constraints": "No stacking",
        "active": "true",
        "origin": "confirmed",
        "confirmed_by": "Julia (KTS)",
        "confirmed_on": "2026-12-01",
        "reason": "Q-27",
    }
    assert post_form(admin, PAGE, "/supply-planner/admin/container-types", form).status_code == 200
    with Session(engine) as db:
        row = db.scalars(select(ContainerTypeVersion)).one()
        assert (row.volume_m3, row.max_weight_kg, row.origin, row.confirmed_by) == (
            Decimal("67.700"),
            Decimal("26500.0"),
            "confirmed",
            "Julia (KTS)",
        )
    entry = journal(engine, "supply_planner.container_type_saved")[0]
    assert (entry.details["volume_m3"], entry.details["created"]) == ("67.7", True)
    # More places than stored, zero, or a confirmation without its source are refused.
    for bad in (
        {**form, "volume_m3": "67.7001"},
        {**form, "max_weight_kg": "26500.55"},
        {**form, "volume_m3": "0"},
        {**form, "confirmed_by": ""},
        {**form, "confirmed_on": ""},
        {**form, "name": "  "},
        {**form, "reason": "   "},
    ):
        assert (
            post_form(admin, PAGE, "/supply-planner/admin/container-types", bad).status_code == 422
        )
    with Session(engine) as db:
        assert len(db.scalars(select(ContainerTypeVersion)).all()) == 1


def test_the_reference_screen_needs_the_module_administrator(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    assert client.get(PAGE).status_code == 403
    refused = client.post(
        "/supply-planner/admin/container-types",
        data={"name": "20DV", "volume_m3": "33", "max_weight_kg": "28000"},
    )
    assert refused.status_code in {403, 401}
    with Session(engine) as db:
        assert db.scalars(select(ContainerTypeVersion)).all() == []


def test_the_settings_section_links_both_reference_screens(
    engine: Engine, admin: TestClient
) -> None:
    page = admin.get("/admin/settings").text
    assert 'href="/supply-planner/admin/reference"' in page
    assert 'href="/catalog/reference"' in page


def test_a_creation_redirects_so_a_reload_does_not_repeat_it(
    engine: Engine, admin: TestClient
) -> None:
    response = post_form(
        admin, PAGE, "/supply-planner/admin/manufacturers", manufacturer("Maker One", ["18"])
    )
    assert [r.status_code for r in response.history] == [303]
    assert "Производитель добавлен" in response.text
    admin.get(f"{PAGE}?notice=manufacturer_added")  # the reload: a GET, nothing created
    with Session(engine) as db:
        assert len(reference.current_manufacturers(db)) == 1


def test_a_mapping_names_only_brands_and_suppliers_of_the_catalog(
    engine: Engine, admin: TestClient
) -> None:
    for form in (
        manufacturer("Maker One", ["18", "424242"]),
        {**manufacturer("Maker One", ["18"]), "supplier_ids": ["424242"]},
        manufacturer("   ", ["18"]),
    ):
        refused = post_form(admin, PAGE, "/supply-planner/admin/manufacturers", form)
        assert refused.status_code == 422, form
    with Session(engine) as db:
        assert reference.current_manufacturers(db) == []
