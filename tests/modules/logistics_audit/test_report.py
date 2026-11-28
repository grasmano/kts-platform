"""The Excel report of a saved analysis (R089, R038, R090, R015).

Five sheets, the same as the result's tabs: every shipment, the anomalies (one row per problem
verdict), what could not be checked (one row per such verdict), the technical limit and the
products (``test_report_tabs``). The priced analysis of
``tests.builders.priced_analysis``, figures worked out by hand in ``test_api_shipments``:

- S1: weight 12 kg against an expected 4 (+8, a discrepancy); at 4 kg the base price is 12.00
  against the 17.76 invoiced, so 5.76 PLN is disputed;
  its road fee has no rate. Total 25.17.
- S2: 9.00 where 10.00 was due, undercharged by 1.00; no article in the master for the weight.
- S3: 20.00 where 17.76 was due, overcharged by 2.24; no article at all.
- a pickup request, outside the audit and outside the report (R015).

Text from customer files could be read by Excel as a formula; every text cell is stored as text
(R038). Fictional throughout (R104).
"""

import io
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.models import Shipment
from tests.modules.logistics_audit.builders import PRICED_S1 as S1
from tests.modules.logistics_audit.builders import PRICED_S2 as S2
from tests.modules.logistics_audit.builders import PRICED_S3 as S3
from tests.modules.logistics_audit.builders import priced_analysis
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


@pytest.fixture
def run_id(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> int:
    return priced_analysis(factory, settings, tmp_path)


def export(client: TestClient, run_id: int, language: str = "en") -> bytes:
    response = client.get(
        f"/api/logistics-audit/analyses/{run_id}/export", headers={"Accept-Language": language}
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == XLSX
    return response.content


def sheet_rows(content: bytes, index: int) -> list[dict[str, Any]]:
    """The rows of one sheet as dictionaries keyed by the header."""
    workbook = openpyxl.load_workbook(io.BytesIO(content))
    rows = list(workbook.worksheets[index].iter_rows(values_only=True))
    header = [str(title) for title in rows[0]]
    return [dict(zip(header, row, strict=True)) for row in rows[1:]]


def test_r089_the_three_agreed_sheets_then_the_limit_and_the_products(
    client: TestClient, run_id: int
) -> None:
    workbook = openpyxl.load_workbook(io.BytesIO(export(client, run_id)))
    assert workbook.sheetnames == [
        "All Shipments", "Anomalies", "Unverifiable", "Overweight", "By product",
    ]  # fmt: skip
    ru = openpyxl.load_workbook(io.BytesIO(export(client, run_id, "ru")))
    assert ru.sheetnames == [
        "Все отправления", "Аномалии", "Непроверяемые", "Перевес", "По товарам",
    ]  # fmt: skip


def test_r112_without_a_limit_charge_the_sheet_says_so(client: TestClient, run_id: int) -> None:
    """No shipment of the priced analysis is charged for the technical limit: one line, an
    empty row, the header and no row."""
    workbook = openpyxl.load_workbook(io.BytesIO(export(client, run_id)))
    rows = list(workbook.worksheets[3].iter_rows(values_only=True))
    assert rows[0][0] == "No overweight charge in this check."
    assert all(cell is None for cell in rows[1])
    assert rows[2][:2] == ("Invoice", "Consignment")
    assert len(rows) == 3


def test_r089_every_audited_shipment_without_the_pickup_request(
    client: TestClient, run_id: int
) -> None:
    rows = sheet_rows(export(client, run_id), 0)
    assert [
        (row["Consignment"], row["Reference"], row["Total, PLN"], row["Possibly overpaid, PLN"])
        for row in rows
    ] == [(S1, "REF-7", 25.17, 5.76), (S2, None, 9.0, None), (S3, None, 20.0, 2.24)]
    assert rows[0]["DPD weight, kg"] == 12
    assert rows[0]["Invoice"] == "BC00000001"


def test_r089_anomalies_are_the_problems_with_their_figures_and_reason(
    client: TestClient, run_id: int
) -> None:
    rows = sheet_rows(export(client, run_id), 1)
    assert [
        (row["Consignment"], row["Status"], row["Expected"], row["Invoiced"], row["Difference"],
         row["Unit"], row["Possibly overpaid, PLN"])
        for row in rows
    ] == [
        (S1, "Weight discrepancy", 4, 12, 8, "kg", None),
        (S1, "Weight discrepancy", 12.0, 17.76, 5.76, "PLN", 5.76),
        (S2, "Undercharge", 10.0, 9.0, -1.0, "PLN", None),
        (S3, "Overcharge", 17.76, 20.0, 2.24, "PLN", 2.24),
    ]  # fmt: skip
    assert all(row["Reason"] for row in rows)


def test_r089_unverifiable_rows_say_what_is_missing(client: TestClient, run_id: int) -> None:
    rows = sheet_rows(export(client, run_id), 2)
    assert [(row["Consignment"], row["Invoice line"]) for row in rows] == [
        (S1, "Road fee"),
        (S2, None),
        (S3, None),
    ]
    assert {row["Status"] for row in rows} == {"Missing tariff", "Missing data"}
    assert all(row["Reason"] for row in rows)


@pytest.mark.parametrize("value", ["=1+2", "+1", "-2", "@SUM(A1)", "\t=1", "=HYPERLINK(1)"])
def test_r038_text_that_looks_like_a_formula_stays_text(
    client: TestClient, factory: sessionmaker[Session], run_id: int, value: str
) -> None:
    with factory() as session:
        shipment = session.query(Shipment).filter_by(consignment_no=S2).one()
        shipment.customer_ref = value
        session.commit()
    content = export(client, run_id)
    workbook = openpyxl.load_workbook(io.BytesIO(content))
    [cell] = [
        row[2]
        for row in workbook.worksheets[0].iter_rows(min_row=2)
        if row[1].value == S2
    ]  # fmt: skip
    assert (cell.value, cell.data_type, cell.quotePrefix) == (value, "s", True)
    # No sheet of the file holds a single formula.
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        sheets = [name for name in archive.namelist() if name.startswith("xl/worksheets/")]
        assert sheets
        assert not any(b"<f>" in archive.read(name) or b"<f " in archive.read(name)
                       for name in sheets)  # fmt: skip


def test_r089_the_file_is_offered_as_a_download(client: TestClient, run_id: int) -> None:
    response = client.get(f"/api/logistics-audit/analyses/{run_id}/export")
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert f"analysis-{run_id}" in disposition and disposition.endswith('.xlsx"')


def test_r045_the_report_of_an_unknown_analysis_is_not_found(client: TestClient) -> None:
    response = client.get("/api/logistics-audit/analyses/999/export")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "E1002")
