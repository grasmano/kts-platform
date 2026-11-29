"""The API actions of the main screen: upload by hand, decide on a repeated invoice.

R026: a manual upload takes the one import every file takes. R028: a repeated invoice waits for
the operator's decision. The "Check" button is tested in ``test_api_check``.
``standard_invoice`` has 15 rows (6 + 7 + 2) and 3 shipments, one of them a pickup request
outside the audit (R015); ``standard_orders`` has 3 orders among a blank and a template row, and
``standard_products`` 3 articles. Fictional throughout.
"""

import dataclasses
import hashlib
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers import intake
from app.modules.logistics_audit.models import ImportFile
from app.modules.logistics_audit.services import imports, workflow
from tests.conftest import TEST_ORIGIN
from tests.modules.logistics_audit.builders import (
    standard_invoice,
    standard_orders,
    standard_products,
    write_order_book,
    write_workbook,
)
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ORDER_FILE = "All orders 19.08.2026.xlsx"


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    """The application's own database, upgraded by its start-up."""
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


def other_bytes_same_invoice() -> list[dict[str, Any]]:
    rows = standard_invoice()
    rows[0]["id"] = 777
    return rows


def upload(
    client: TestClient, path: Path, kind: str = "dpd_invoice", name: str | None = None, **kw: Any
) -> Any:
    with path.open("rb") as handle:
        return client.post(
            "/api/logistics-audit/imports",
            data={"kind": kind},
            files={"file": (name or path.name, handle, XLSX)},
            **kw,
        )


def names(folder: Path) -> list[str]:
    return sorted(path.name for path in folder.iterdir() if path.is_file())


# --- manual upload (R026) ---------------------------------------------------------------------


def test_r026_manual_upload_takes_the_import_path(
    client: TestClient, settings: Settings, tmp_path: Path
) -> None:
    path = write_workbook(tmp_path / "BC00000001.xlsx", standard_invoice())
    response = upload(client, path)
    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["duplicate"], body["shipments"], body["rows"]) == (
        "imported",
        False,
        3,
        15,
    )
    again = upload(client, path).json()
    assert (again["id"], again["duplicate"]) == (body["id"], True)
    # Only the stored copy remains: the upload's own temporary file is gone.
    assert names(settings.files_dir) == [f"{hashlib.sha256(path.read_bytes()).hexdigest()}.xlsx"]


def test_r026_manual_upload_of_an_order_file(client: TestClient, tmp_path: Path) -> None:
    path = write_order_book(tmp_path / "orders.xlsx", standard_orders(), standard_products())
    body = upload(client, path, kind="company_orders", name=ORDER_FILE).json()
    assert (body["status"], body["products"], body["skipped_rows"]) == ("imported", 3, 2)


def test_r034_uploaded_name_is_data_not_a_path(
    client: TestClient, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    path = write_workbook(tmp_path / "x.xlsx", standard_invoice())
    body = upload(client, path, name="..\\..\\BC00000001.xlsx").json()
    with factory() as session:
        stored = session.get(ImportFile, body["id"])
        assert stored is not None
        assert stored.original_name == "BC00000001.xlsx"


def test_r045_upload_that_is_not_a_workbook_is_refused(
    client: TestClient, settings: Settings, tmp_path: Path
) -> None:
    path = tmp_path / "fake.xlsx"
    path.write_bytes(b"not a workbook")
    response = upload(client, path, headers={"Accept-Language": "ru"})
    assert (response.status_code, response.json()["error"]["code"]) == (415, "E2002")
    assert names(settings.files_dir) == []


@pytest.mark.parametrize(("kind", "with_file"), [("tariff", True), ("dpd_invoice", False)])
def test_r046_upload_without_a_known_kind_or_a_file_is_a_validation_error(
    client: TestClient, tmp_path: Path, kind: str, with_file: bool
) -> None:
    path = write_workbook(tmp_path / "BC00000001.xlsx", standard_invoice())
    if with_file:
        response = upload(client, path, kind=kind)
    else:
        response = client.post("/api/logistics-audit/imports", data={"kind": kind})
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E1003")


def test_r031_upload_over_the_limit_is_refused(
    client: TestClient, app: FastAPI, settings: Settings, tmp_path: Path
) -> None:
    settings = dataclasses.replace(settings, max_upload_bytes=1000)
    app.state.logistics_audit_settings = settings
    path = write_workbook(tmp_path / "BC00000001.xlsx", standard_invoice())
    assert path.stat().st_size > 1000
    response = upload(client, path)
    assert (response.status_code, response.json()["error"]["code"]) == (413, "E2001")
    assert names(settings.files_dir) == []


def test_r031_upload_declared_far_over_the_limit_is_refused_before_it_is_read(
    client: TestClient,
    app: FastAPI,
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The declared length alone refuses it: the body never reaches the import's intake."""
    settings = dataclasses.replace(settings, max_upload_bytes=1000)
    app.state.logistics_audit_settings = settings
    path = tmp_path / "big.xlsx"
    path.write_bytes(b"x" * 200_000)

    def never(*_: Any, **__: Any) -> None:
        raise AssertionError("the intake must not see a file refused by its length")

    monkeypatch.setattr(intake, "accept", never)
    response = upload(client, path)
    assert (response.status_code, response.json()["error"]["code"]) == (413, "E2001")
    engine = create_db_engine(settings)
    with create_session_factory(engine)() as session:
        actions = [entry.action for entry in session.scalars(select(AuditLog))]
    engine.dispose()
    assert "import.rejected" in actions


def test_r031_upload_without_a_declared_length_is_refused(
    client: TestClient, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """A chunked body has no length to check in advance; browsers always declare one."""
    data = write_workbook(tmp_path / "BC00000001.xlsx", standard_invoice()).read_bytes()
    boundary = "fictional-boundary"
    body = (
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="kind"\r\n\r\n'
            "dpd_invoice\r\n"
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="BC00000001.xlsx"\r\n'
            f"Content-Type: {XLSX}\r\n\r\n"
        ).encode()
        + data
        + f"\r\n--{boundary}--\r\n".encode()
    )
    response = client.post(
        "/api/logistics-audit/imports",
        content=iter([body]),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E1003")
    with factory() as session:
        assert session.scalars(select(ImportFile)).all() == []


# --- repeated invoice (R028) ------------------------------------------------------------------


def test_r028_simultaneous_uploads_of_one_invoice_leave_one_waiting(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two versions of one invoice uploaded at once: the second still waits for a decision.

    The look-up of an earlier import is slowed down so that the two imports overlap for sure;
    without serialisation both would find none and both would enter the analysis.
    """
    original = imports._earlier_import_of_same_invoice

    def slow(session: Session, invoice_nos: frozenset[str]) -> int | None:
        found = original(session, invoice_nos)
        time.sleep(0.3)
        return found

    monkeypatch.setattr(imports, "_earlier_import_of_same_invoice", slow)
    first = write_workbook(tmp_path / "a.xlsx", standard_invoice())
    second = write_workbook(tmp_path / "b.xlsx", other_bytes_same_invoice())
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(
            pool.map(lambda path: upload(client, path).json()["status"], [first, second])
        )
    assert sorted(statuses) == ["imported", "pending_review"]


@pytest.mark.parametrize("kind", ["dpd_invoice", "company_orders"])
def test_r027_same_file_uploaded_twice_at_once_is_a_duplicate_not_an_error(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """The look-up of the same bytes is slowed down so that the two uploads overlap for sure."""
    original = imports._existing_import

    def slow(*args: Any) -> imports.ImportResult | None:
        found = original(*args)
        time.sleep(0.3)
        return found

    monkeypatch.setattr(imports, "_existing_import", slow)
    if kind == "dpd_invoice":
        path = write_workbook(tmp_path / "BC00000001.xlsx", standard_invoice())
    else:
        path = write_order_book(tmp_path / ORDER_FILE, standard_orders(), standard_products())
    with ThreadPoolExecutor(max_workers=2) as pool:
        bodies = list(pool.map(lambda _: upload(client, path, kind=kind).json(), range(2)))
    assert {body.get("duplicate") for body in bodies} == {False, True}
    assert bodies[0]["id"] == bodies[1]["id"]


# --- requests from other pages ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "kwargs"),
    [
        ("post", "/api/logistics-audit/analyses", {}),
        ("post", "/api/logistics-audit/imports", {"data": {"kind": "dpd_invoice"}}),
    ],
)
def test_action_from_another_site_is_refused(
    client: TestClient, method: str, path: str, kwargs: dict[str, Any]
) -> None:
    """A page on another site could make the browser post to the local server; it is refused."""
    response = client.request(
        method.upper(), path, headers={"Origin": "http://evil.example"}, **kwargs
    )
    assert (response.status_code, response.json()["error"]["code"]) == (403, "E1004")


def test_action_from_the_application_page_is_allowed(client: TestClient) -> None:
    """The application's own page passes the origin check; the empty choice is then refused.
    The own origin is the platform's public origin (SECURITY_BASELINE §7)."""
    response = client.post(
        "/api/logistics-audit/analyses", json={"files": []}, headers={"Origin": TEST_ORIGIN}
    )
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E2042")


# --- rate limit (CORE-03) ---------------------------------------------------------------------


def test_uploads_over_the_minutes_quota_are_refused_before_the_body_is_read(
    client: TestClient,
    factory: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CORE-03: a person's uploads are limited per minute; over the quota the request is
    refused with 429 before the intake reads anything, and the refusal is journaled."""
    monkeypatch.setattr(workflow, "UPLOADS_PER_MINUTE", 2)
    path = write_workbook(tmp_path / "BC00000001.xlsx", standard_invoice())
    assert upload(client, path).status_code == 200
    assert upload(client, path).status_code == 200  # a duplicate, still an upload

    def never(*_: Any, **__: Any) -> None:
        raise AssertionError("the body of an upload over the quota must not be parsed")

    # Not even the multipart form is parsed: the quota comes before it (review WP3, cycle 2).
    monkeypatch.setattr(Request, "form", never)
    response = upload(client, path)
    assert (response.status_code, response.json()["error"]["code"]) == (429, "E1008")
    with factory() as session:
        details = session.scalars(
            select(AuditLog.details).where(AuditLog.action == "import.rejected")
        ).all()
    assert details == [{"error_code": "E1008"}]


@pytest.mark.parametrize("length", ["²", "٣٠", "", "1e3"])
def test_a_declared_length_in_other_digits_is_a_validation_error(
    factory: sessionmaker[Session], settings: Settings, length: str
) -> None:
    """ "²" is a digit to str.isdigit() and int() refuses it; "٣٠" passes both. A length is ASCII
    digits only: anything else is refused as invalid, never a 500 (review WP3). Headers arrive
    decoded as Latin-1, so such a value can reach the check."""
    with pytest.raises(AppError) as caught:
        workflow.check_upload_length(factory, settings, length)
    assert caught.value.code is ErrorCode.VALIDATION_FAILED
