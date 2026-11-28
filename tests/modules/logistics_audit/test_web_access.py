"""The module's web layer in the platform (WP3, audit §10.6, §10.8): who may do what, what is
journaled, and the page in the shell. Anonymous access and CSRF on every route are checked for
all routes by the platform's route enumerator (tests/integration/test_web_security.py)."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from tests.conftest import TEST_ORIGIN
from tests.integration.conftest import make_person, sign_in
from tests.modules.logistics_audit.builders import standard_invoice, write_workbook
from tests.modules.logistics_audit.conftest import CSRF_ATTRIBUTE
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory


@pytest.fixture
def factory() -> sessionmaker[Session]:
    return create_session_factory(create_db_engine(None))


def signed_in(app: FastAPI, engine: Engine, login: str, roles: tuple[str, ...]) -> TestClient:
    person = make_person(engine, app, login, roles)
    client = TestClient(app, base_url=TEST_ORIGIN, headers={"Origin": TEST_ORIGIN})
    sign_in(client, person)
    page = client.get("/logistics-audit/")
    found = CSRF_ATTRIBUTE.search(page.text)
    if found:
        client.headers["x-csrf-token"] = found.group(1)
    else:  # no access to the page: take the token from the home page's logout form
        home = client.get("/")
        token = re.search(r'name="csrf_token" value="([^"]+)"', home.text)
        assert token is not None
        client.headers["x-csrf-token"] = token.group(1)
    return client


@pytest.fixture
def people(app: FastAPI, engine: Engine) -> Iterator[dict[str, TestClient]]:
    clients = {
        "viewer": signed_in(app, engine, "viewer", ("logistics_audit.viewer",)),
        "operator": signed_in(app, engine, "operator", ("logistics_audit.operator",)),
        "outsider": signed_in(app, engine, "outsider", ("supply_planner.viewer",)),
    }
    yield clients
    for client in clients.values():
        client.close()


@pytest.mark.parametrize(
    ("who", "method", "path", "body", "status"),
    [
        ("outsider", "GET", "/api/logistics-audit/analyses", None, 403),
        ("outsider", "GET", "/logistics-audit/", None, 403),
        ("viewer", "GET", "/api/logistics-audit/analyses", None, 200),
        ("viewer", "POST", "/api/logistics-audit/analyses", {"files": []}, 403),
        ("viewer", "GET", "/api/logistics-audit/settings/files", None, 403),
        ("operator", "POST", "/api/logistics-audit/analyses", {"files": []}, 422),
        ("operator", "GET", "/api/logistics-audit/settings/files", None, 200),
        (
            "operator",
            "PUT",
            "/api/logistics-audit/settings/weight",
            {"percent": "10", "kg": "1"},
            403,
        ),
        ("operator", "PUT", "/api/logistics-audit/settings/retention", {"days": "30"}, 403),
    ],
)
def test_each_route_needs_its_module_permission(
    people: dict[str, TestClient],
    who: str,
    method: str,
    path: str,
    body: dict[str, object] | None,
    status: int,
) -> None:
    response = people[who].request(method, path, json=body)
    assert response.status_code == status, response.text


def test_a_write_without_the_session_token_is_refused(people: dict[str, TestClient]) -> None:
    client = people["operator"]
    response = client.post(
        "/api/logistics-audit/analyses", json={"files": []}, headers={"x-csrf-token": "wrong"}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "E1004"


def test_opening_a_card_and_exporting_are_journaled(
    client: TestClient, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_workbook(tmp_path / "BC00000001.xlsx", standard_invoice())
    import_dpd_invoice(factory, settings, path, path.name)
    run = run_analysis(factory, settings)
    listing = client.get(f"/api/logistics-audit/analyses/{run}/shipments").json()
    shipment = listing["shipments"][0]["id"]
    assert (
        client.get(f"/api/logistics-audit/analyses/{run}/shipments/{shipment}").status_code == 200
    )
    assert client.get(f"/api/logistics-audit/analyses/{run}/export").status_code == 200
    with factory() as session:
        entries = session.scalars(
            select(AuditLog)
            .where(AuditLog.module == "logistics_audit")
            .where(AuditLog.action.in_(["shipment.viewed", "report.exported"]))
            .order_by(AuditLog.id)
        ).all()
    assert [(e.action, e.object_type, e.object_id, e.actor_login) for e in entries] == [
        ("shipment.viewed", "shipment", str(shipment), "operator"),
        ("report.exported", "analysis", str(run), "operator"),
    ]
    assert all(e.details == {} for e in entries)  # no personal data in the journal


def test_the_page_is_in_the_shell_with_the_module_texts_and_no_inline_script(
    client: TestClient,
) -> None:
    page = client.get("/logistics-audit/")
    html = page.text
    assert page.status_code == 200
    assert 'id="tab-check"' in html and 'id="la-root"' in html
    # Data for the scripts via data-* only: no inline script, no event handler attribute.
    assert re.search(r"<script(?![^>]*\bsrc=)", html) is None
    assert re.search(r"\son[a-z]+=", html) is None
    assert "ui.check.drop" in html  # the module's texts reach the scripts (data-ui-text)
    assert "logistics_audit." not in re.sub(r"data-ui-text=\'[^\']*\'", "", html)
    for asset in (
        "/logistics-audit/static/js/screen.js",
        "/logistics-audit/static/js/check.js",
        "/logistics-audit/static/js/settings.js",
        "/logistics-audit/static/css/logistics-audit.css",
    ):
        assert asset in html
        assert client.get(asset).status_code == 200


def test_the_shell_lists_the_module_as_available(client: TestClient) -> None:
    home = client.get("/")
    assert 'href="/logistics-audit/"' in home.text
