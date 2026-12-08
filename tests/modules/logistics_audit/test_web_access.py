"""The module's web layer in the platform (WP3, audit §10.6, §10.8): who may do what, what is
journaled, and the page in the shell. Anonymous access and CSRF on every route are checked for
all routes by the platform's route enumerator (tests/integration/test_web_security.py)."""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from app.modules.logistics_audit.web import api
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
        "/logistics-audit/static/css/logistics-audit.css",
    ):
        assert asset in html
        assert client.get(asset).status_code == 200
    # The settings are a page of the platform settings (owner, UAT of Gate 5), with its script.
    assert "/logistics-audit/static/js/settings.js" not in html
    settings = client.get("/logistics-audit/settings").text
    assert "/logistics-audit/static/js/settings.js" in settings
    assert 'data-settings-page="1"' in settings and 'id="settings-view"' in settings
    assert re.search(r"<script(?![^>]*\bsrc=)", settings) is None


def test_the_settings_page_is_in_the_platform_settings_for_operators(
    people: dict[str, TestClient],
) -> None:
    """The operator deletes loaded files there, so the page and the settings section open for
    the operator; the viewer gets neither (the thresholds stay the administrator's, web/api.py)."""
    operator = people["operator"]
    page = operator.get("/logistics-audit/settings")
    assert page.status_code == 200
    side = page.text[page.text.index('<nav class="card side-menu"') :]
    assert 'active" href="/admin/settings/logistics_audit" aria-current="page"' in side
    # The section holds this one page only: it opens the page itself (owner, UAT of Gate 5).
    section = operator.get("/admin/settings/logistics_audit", follow_redirects=False)
    assert section.status_code == 303
    assert section.headers["location"] == "/logistics-audit/settings"
    viewer = people["viewer"]
    assert viewer.get("/logistics-audit/settings").status_code == 403
    assert 'href="/admin/settings"' not in viewer.get("/logistics-audit/").text


def test_the_shell_lists_the_module_as_available(client: TestClient) -> None:
    home = client.get("/")
    assert 'href="/logistics-audit/"' in home.text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/api/logistics-audit/settings/weight", {"percent": "5", "kg": "2", "charge": "x"}),
        (
            "PUT",
            "/api/logistics-audit/settings/tolerances",
            {"percent": "5", "absolute": "1", "kind": "x"},
        ),
        ("PUT", "/api/logistics-audit/settings/retention", {"days": "30", "files": [1]}),
        ("POST", "/api/logistics-audit/analyses", {"files": [1], "all": True}),
    ],
)
def test_an_unknown_field_refuses_the_change_instead_of_being_ignored(
    client: TestClient, factory: sessionmaker[Session], method: str, path: str, body: dict[str, Any]
) -> None:
    """SECURITY_BASELINE §7: a misplaced field must not let the rest of the body change
    something else (review WP3)."""
    before = client.get("/api/logistics-audit/settings/tolerances").json()
    response = client.request(method, path, json=body)
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E1003")
    assert client.get("/api/logistics-audit/settings/tolerances").json() == before
    with factory() as session:
        assert (
            session.scalars(
                select(AuditLog.action).where(AuditLog.module == "logistics_audit")
            ).all()
            == []
        )


def test_a_long_check_runs_with_no_transaction_of_the_request_left_open(
    client: TestClient, migrated_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An analysis may outlast the database's idle-in-transaction timeout: the sign-in's short
    transaction is over before it starts (review WP3)."""
    seen: list[int] = []

    def checking(*_: Any) -> dict[str, Any]:
        with migrated_engine.connect() as connection:
            seen.append(
                connection.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()"
                        " AND state = 'idle in transaction'"
                    )
                ).scalar_one()
            )
        return {"analysis_id": 1, "invoices": []}

    monkeypatch.setattr(api, "check", checking)
    response = client.post("/api/logistics-audit/analyses", json={"files": [1]})
    assert response.status_code == 200, response.text
    assert seen == [0]


def test_an_upload_takes_its_token_from_the_header_only(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A token in the form would have the body parsed, with the default limits, before the
    declared length and the permission are checked (review WP3): it is not looked for there."""
    token = client.headers.pop("x-csrf-token")

    async def never(*_: Any, **__: Any) -> None:
        raise AssertionError("the form must not be parsed to find a token")

    monkeypatch.setattr(Request, "form", never)
    response = client.post(
        "/api/logistics-audit/imports",
        data={"csrf_token": token, "kind": "dpd_invoice"},
        files={"file": ("BC00000001.xlsx", b"PK\x03\x04", "application/octet-stream")},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (403, "E1004")
