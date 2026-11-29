"""The "Check" screen's API (slice 4R-1, owner 28.09.2026): the person picks files, the program
tells an invoice from an order file by itself, and the analysis takes exactly the chosen files.

R108: the check takes exactly the chosen invoice and order files. R028 as changed 28.09: choosing a
new version of a loaded invoice is the operator's decision; it is checked and journaled, and two
versions of one invoice cannot be checked together. S03: folders are no longer taken.

``standard_invoice`` holds invoice BC00000001 (three shipments, one a pickup request outside the
audit, R015); its first shipment carries reference REF-1 and article SKU-A. ``invoice_b_only`` is
invoice BC00000002, one shipment of 12.00. The order book below holds the order REF-1 for SKU-A,
so a shipment finds its order only when that book is among the chosen files. Fictional throughout.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit import locks
from app.modules.logistics_audit.config import Settings
from tests.modules.logistics_audit.builders import (
    header,
    order,
    product,
    standard_invoice,
    write_order_book,
    write_workbook,
)
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
ORDER_FILE = "All orders 19.08.2026.xlsx"


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


def invoice_b_only() -> list[dict[str, Any]]:
    return [
        header(
            "3000000000001", "Domestic services", 12, 12, invoice="BC00000002", destination="WA2"
        )
    ]


def other_bytes_same_invoice() -> list[dict[str, Any]]:
    rows = standard_invoice()
    rows[0]["id"] = 777
    return rows


def matching_orders(path: Path) -> Path:
    return write_order_book(path, [order("REF-1", "SKU-A")], [product("SKU-A", 60, 40, 30, 14)])


def send(client: TestClient, path: Path, name: str | None = None) -> Any:
    """Upload without saying what the file is: the program tells it by itself."""
    with path.open("rb") as handle:
        return client.post(
            "/api/logistics-audit/imports", files={"file": (name or path.name, handle, XLSX)}
        )


def check(client: TestClient, files: list[int]) -> Any:
    return client.post("/api/logistics-audit/analyses", json={"files": files})


def card_of(client: TestClient, run_id: int, consignment: str) -> dict[str, Any]:
    listed = client.get(f"/api/logistics-audit/analyses/{run_id}/shipments").json()["shipments"]
    [shipment_id] = [item["id"] for item in listed if item["consignment_no"] == consignment]
    card: dict[str, Any] = client.get(
        f"/api/logistics-audit/analyses/{run_id}/shipments/{shipment_id}"
    ).json()
    return card


def journal(factory: sessionmaker[Session]) -> list[tuple[str, str | None]]:
    with factory() as session:
        return [(item.action, item.object_id) for item in session.scalars(select(AuditLog))]


# --- the program tells the kind of a file by itself (R108) ------------------------------------


def test_r108_an_invoice_is_recognised_without_being_named(
    client: TestClient, tmp_path: Path
) -> None:
    response = send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice()))
    assert response.status_code == 200
    body = response.json()
    assert (body["kind"], body["name"], body["invoices"], body["replaces"]) == (
        "dpd_invoice",
        "a.xlsx",
        ["BC00000001"],
        None,
    )


def test_r115_an_invoice_names_its_carrier_and_its_period(
    client: TestClient, tmp_path: Path
) -> None:
    """The fictional invoice's shipments were all serviced on 20.08.2026."""
    body = send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice())).json()
    assert (body["carrier"], body["service_from"], body["service_to"]) == (
        "dpd",
        "2026-08-20",
        "2026-08-20",
    )


def test_r108_an_order_file_is_recognised_without_being_named(
    client: TestClient, tmp_path: Path
) -> None:
    path = matching_orders(tmp_path / "orders.xlsx")
    body = send(client, path, name=ORDER_FILE).json()
    assert (body["kind"], body["name"], body["day"], body["day_source"], body["orders"]) == (
        "company_orders",
        ORDER_FILE,
        "2026-08-19",
        "name",
        1,
    )


def test_r108_a_workbook_of_neither_kind_is_refused_and_journaled(
    client: TestClient, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["Name", "Amount"])
    sheet.append(["Fictional", 1])
    path = tmp_path / "notes.xlsx"
    workbook.save(path)
    response = send(client, path)
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E2041")
    # Neither the stored copy nor the upload's temporary file remains.
    assert list(settings.files_dir.glob("*")) == []
    assert ("import.rejected", None) in journal(factory)


def test_r108_a_single_line_tax_invoice_is_named_and_refused(
    client: TestClient, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """The carrier's one-line tax invoice (FV) has its own columns (DATA_FINDINGS, "Второй формат
    файла"); it is not the invoice export the check needs, and the refusal says so."""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.append(["Invoice_no", "Invoice_date", "Client_ID", "Payer_Name", "Service_No",
                  "Service_name", "Remarks", "Price"])  # fmt: skip
    sheet.append(["FV000000001", "2026-08-31", "400001", "Fictional Payer", "1",
                  "Fictional service", "", 1])  # fmt: skip
    path = tmp_path / "FV000000001.xlsx"
    workbook.save(path)
    response = send(client, path)
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E2045")
    assert ("import.rejected", None) in journal(factory)


def test_r108_an_invoice_whose_only_sheet_has_the_order_sheet_name_is_an_invoice(
    client: TestClient, tmp_path: Path
) -> None:
    """The invoice importer takes any name for its one sheet; an order book has two sheets."""
    path = write_workbook(tmp_path / "a.xlsx", standard_invoice())
    workbook = openpyxl.load_workbook(path)
    workbook.worksheets[0].title = "DPD import"
    workbook.save(path)
    body = send(client, path).json()
    assert (body.get("kind"), body.get("invoices")) == ("dpd_invoice", ["BC00000001"])


def test_r028_a_new_version_names_the_file_it_repeats(client: TestClient, tmp_path: Path) -> None:
    first = send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice())).json()
    second = send(client, write_workbook(tmp_path / "b.xlsx", other_bytes_same_invoice())).json()
    assert second["replaces"]["id"] == first["id"]
    assert second["replaces"]["name"] == "a.xlsx"
    assert second["replaces"]["imported_at"]


def test_r027_the_same_file_again_is_the_same_loaded_file(
    client: TestClient, tmp_path: Path
) -> None:
    path = write_workbook(tmp_path / "a.xlsx", standard_invoice())
    first = send(client, path).json()
    again = send(client, path).json()
    assert (again["id"], again["duplicate"], again["kind"]) == (first["id"], True, "dpd_invoice")


# --- the check takes exactly the chosen files (R108) ------------------------------------------


def test_r108_only_the_chosen_invoice_file_is_checked(client: TestClient, tmp_path: Path) -> None:
    send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice()))
    chosen = send(client, write_workbook(tmp_path / "b.xlsx", invoice_b_only())).json()
    response = check(client, [chosen["id"]])
    assert response.status_code == 200
    body = response.json()
    assert body["invoices"] == ["BC00000002"]
    summary = client.get(f"/api/logistics-audit/analyses/{body['analysis_id']}").json()
    assert (summary["invoices"], summary["shipments"]) == (
        [{"invoice_no": "BC00000002", "total": "12.00"}],
        1,
    )


def test_r108_an_invoice_checked_before_is_checked_again_when_chosen(
    client: TestClient, tmp_path: Path
) -> None:
    chosen = send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice())).json()
    first = check(client, [chosen["id"]]).json()
    second = check(client, [chosen["id"]]).json()
    assert second["analysis_id"] != first["analysis_id"]
    assert second["invoices"] == ["BC00000001"]


def test_r108_orders_come_only_from_the_chosen_order_files(
    client: TestClient, tmp_path: Path
) -> None:
    """The order book is loaded in both cases; the shipment finds its order only when chosen."""
    invoice = send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice())).json()
    orders = send(client, matching_orders(tmp_path / "o.xlsx"), name=ORDER_FILE).json()
    without = check(client, [invoice["id"]]).json()["analysis_id"]
    assert card_of(client, without, "1000000000001")["order"] is None
    with_orders = check(client, [invoice["id"], orders["id"]]).json()["analysis_id"]
    assert card_of(client, with_orders, "1000000000001")["order"]["customer_ref"] == "REF-1"


def test_r028_a_chosen_new_version_is_checked_and_journaled(
    client: TestClient, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice()))
    second = send(client, write_workbook(tmp_path / "b.xlsx", other_bytes_same_invoice())).json()
    response = check(client, [second["id"]])
    assert response.status_code == 200
    assert response.json()["invoices"] == ["BC00000001"]
    assert ("import.new_version_checked", str(second["id"])) in journal(factory)


def test_r028_two_versions_of_one_invoice_are_not_checked_together(
    client: TestClient, tmp_path: Path
) -> None:
    first = send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice())).json()
    second = send(client, write_workbook(tmp_path / "b.xlsx", other_bytes_same_invoice())).json()
    response = check(client, [first["id"], second["id"]])
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E2043")
    # The two files by their numbers; the invoice number, a cell of the file, is not repeated.
    message = response.json()["error"]["message"]
    assert f"{first['id']}, {second['id']}" in message and "BC00000001" not in message
    assert client.get("/api/logistics-audit/analyses").json() == {"analyses": []}


@pytest.mark.parametrize("only_orders", [True, False])
def test_r046_a_check_without_an_invoice_is_refused(
    client: TestClient, tmp_path: Path, only_orders: bool
) -> None:
    files = []
    if only_orders:
        files = [send(client, matching_orders(tmp_path / "o.xlsx"), name=ORDER_FILE).json()["id"]]
    response = check(client, files)
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E2042")
    assert client.get("/api/logistics-audit/analyses").json() == {"analyses": []}


def test_r108_a_file_that_is_not_loaded_is_refused(client: TestClient) -> None:
    response = check(client, [999])
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E2044")


def test_r108_a_check_without_its_list_of_files_is_a_validation_error(client: TestClient) -> None:
    response = client.post("/api/logistics-audit/analyses")
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E1003")


def test_a_check_while_another_runs_is_refused(client: TestClient, tmp_path: Path) -> None:
    chosen = send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice())).json()
    held = locks.attempt(create_session_factory(create_db_engine(None)), locks.ANALYSIS)
    with held as taken:
        assert taken
        response = check(client, [chosen["id"]])
    assert (response.status_code, response.json()["error"]["code"]) == (409, "E2050")


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/folders"),
        ("GET", "/api/invoices"),
        ("GET", "/api/logistics-audit/imports/pending"),
        # The order days moved to the check screen (R019, owner 29.09.2026).
        ("GET", "/api/order-files"),
    ],
)
def test_s03_routes_of_the_old_screen_are_gone(client: TestClient, method: str, path: str) -> None:
    """Folders are not taken any more (S03); the check replaced the ticked invoices and the
    decisions on repeats (R108, R028 as changed 28.09)."""
    assert client.request(method, path, json={"decision": "reject"}).status_code == 404


def test_s03_the_decision_route_on_a_repeat_is_gone(client: TestClient, tmp_path: Path) -> None:
    """A new version waiting as before; the screen no longer asks for a decision on it."""
    send(client, write_workbook(tmp_path / "a.xlsx", standard_invoice()))
    second = send(client, write_workbook(tmp_path / "b.xlsx", other_bytes_same_invoice())).json()
    response = client.post(
        f"/api/logistics-audit/imports/{second['id']}/review", json={"decision": "reject"}
    )
    assert response.status_code == 404
