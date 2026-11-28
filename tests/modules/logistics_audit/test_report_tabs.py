"""The sheets "Technical limit" and "By product" of the Excel report (R089, R112, R113, R038).

The same data as the result's tabs. The analysis of ``tests.builders.limit_analysis``, worked out
by hand; international divisor 5000 (R058), a weight discrepancy needs more than 1 kg and more
than 10 % (R100), the technical limit is 31.50 kg (R061). Every shipment is sent on 20.08.2026 to
FR on invoice BC00000001. Fictional throughout (R104).

- T1: DPD 44.52 kg, charge 18.20. SKU-A, box 60 x 40 x 30 cm, 14 kg gross: 72 000 / 5000 =
  14.40 kg, ours 14.40 — a discrepancy; not over the limit by ours: doubtful.
- T2: DPD 48 kg, charge 20.00. SKU-B, box 80 x 60 x 50 cm, 28 kg: 240 000 / 5000 = 48.00 kg,
  ours 48.00 — in order; over the limit by ours too: founded.
- T3: DPD 40 kg, charge 19.00, no article: our weight unknown, no data; no product.
- T4: DPD 20 kg, no charge. SKU-A, ours 14.40: +5.60 kg, +38.9 % — a discrepancy.
- T5: DPD exactly 31.50 kg — not over the limit — yet charge 17.00: no basis. SKU-B, ours 48.00:
  -16.50 kg, 34.4 % — a discrepancy.

"Technical limit": charged 4 times, 18.20 + 20.00 + 19.00 + 17.00 = 74.20 PLN; no basis once,
17.00; doubtful once, 18.20; no data once. Rows as on the tab: no basis, doubtful, no data,
founded.

"By product", one row per shipment with its product's figures: SKU-A — T1 and T4, DPD 20.00 to
44.52, on average 64.52 / 2 = 32.26, spread 24.52; SKU-B — T2 and T5, DPD 31.50 to 48.00, on
average 79.50 / 2 = 39.75, spread 16.50. The widest spread first, DPD's heaviest first within a
product. T3 is linked to no product.
"""

import io
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from tests.modules.logistics_audit.builders import LIMIT_T1 as T1
from tests.modules.logistics_audit.builders import LIMIT_T2 as T2
from tests.modules.logistics_audit.builders import LIMIT_T3 as T3
from tests.modules.logistics_audit.builders import LIMIT_T4 as T4
from tests.modules.logistics_audit.builders import LIMIT_T5 as T5
from tests.modules.logistics_audit.builders import limit_analysis
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory

SENT = datetime(2026, 8, 20)
LIMIT_SHEET, PRODUCTS_SHEET = 3, 4


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


@pytest.fixture
def run_id(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> int:
    return limit_analysis(factory, settings, tmp_path)


def export(client: TestClient, run_id: int, language: str = "en") -> bytes:
    response = client.get(
        f"/api/logistics-audit/analyses/{run_id}/export", headers={"Accept-Language": language}
    )
    assert response.status_code == 200
    return response.content


def notes_and_rows(content: bytes, index: int) -> tuple[list[str], list[dict[str, Any]]]:
    """The lines above a sheet's table, and its rows keyed by the header. An empty row parts
    them."""
    workbook = openpyxl.load_workbook(io.BytesIO(content))
    rows = list(workbook.worksheets[index].iter_rows(values_only=True))
    blank = next(number for number, row in enumerate(rows) if all(cell is None for cell in row))
    notes = [str(row[0]) for row in rows[:blank]]
    header = [str(title) for title in rows[blank + 1]]
    return notes, [dict(zip(header, row, strict=True)) for row in rows[blank + 2 :]]


def test_r112_the_limit_sheet_opens_with_the_tabs_summary(client: TestClient, run_id: int) -> None:
    notes, _ = notes_and_rows(export(client, run_id), LIMIT_SHEET)
    assert notes == [
        "The overweight charge appears 4 times, 74.20 PLN in all.",
        "No basis, not even DPD's weight is over the limit: 1, 17.00 PLN.",
        "Doubtful by our weight: 1, 18.20 PLN.",
        "Our weight unknown: 1 — no article, or the article is not in the product master.",
        "A charge is doubtful when, by the box and gross weight of the product master, the parcel"
        " is not heavier than the 31.50 kg limit.",
    ]


def test_r112_the_limit_sheet_has_a_row_per_charge_in_the_tabs_order(
    client: TestClient, run_id: int
) -> None:
    _, rows = notes_and_rows(export(client, run_id), LIMIT_SHEET)
    columns = (
        "Invoice", "Consignment", "Reference", "Sending date", "Country", "Article", "Box, cm",
        "Gross, kg", "Volumetric, kg", "Divisor", "Our weight, kg", "DPD weight, kg",
        "Overweight limit, kg", "Charge, PLN", "Conclusion",
    )  # fmt: skip
    assert [tuple(row) for row in rows] == [columns] * 4
    no_basis, doubtful, unknown, founded = rows
    assert tuple(no_basis.values()) == (
        "BC00000001", T5, "REF-5", SENT, "FR", "SKU-B", "80 × 60 × 50",
        28, 48, 5000, 48, 31.5, 31.5, 17, "No basis",
    )  # fmt: skip
    assert tuple(doubtful.values()) == (
        "BC00000001", T1, "REF-1", SENT, "FR", "SKU-A", "60 × 40 × 30",
        14, 14.4, 5000, 14.4, 44.52, 31.5, 18.2, "Doubtful",
    )  # fmt: skip
    assert tuple(founded.values()) == (
        "BC00000001", T2, "REF-2", SENT, "FR", "SKU-B", "80 × 60 × 50",
        28, 48, 5000, 48, 48, 31.5, 20, "Founded",
    )  # fmt: skip
    # Without our weight the sheet says so rather than guessing one.
    assert {
        key: unknown[key]
        for key in ("Consignment", "Reference", "Article", "Box, cm", "Gross, kg",
                    "Volumetric, kg", "Our weight, kg", "DPD weight, kg", "Charge, PLN",
                    "Conclusion")
    } == {
        "Consignment": T3,
        "Reference": None,
        "Article": None,
        "Box, cm": None,
        "Gross, kg": None,
        "Volumetric, kg": None,
        "Our weight, kg": None,
        "DPD weight, kg": 40,
        "Charge, PLN": 19,
        "Conclusion": "No data",
    }  # fmt: skip


def test_r113_the_product_sheet_has_a_row_per_shipment_with_its_products_figures(
    client: TestClient, run_id: int
) -> None:
    notes, rows = notes_and_rows(export(client, run_id), PRODUCTS_SHEET)
    assert notes == [
        "Not linked to a product: 1 — no article, or the article is not in the product master."
    ]
    assert [tuple(row.values()) for row in rows] == [
        ("SKU-A", 20, 32.26, 44.52, T1, SENT, "international", "FR", 14.4, 44.52, "yes", 18.2,
         "Doubtful"),
        ("SKU-A", 20, 32.26, 44.52, T4, SENT, "international", "FR", 14.4, 20, "yes", None,
         None),
        ("SKU-B", 31.5, 39.75, 48, T2, SENT, "international", "FR", 48, 48, "no", 20,
         "Founded"),
        ("SKU-B", 31.5, 39.75, 48, T5, SENT, "international", "FR", 48, 31.5, "yes", 17,
         "No basis"),
    ]  # fmt: skip
    assert tuple(rows[0]) == (
        "Product", "DPD min, kg", "DPD average, kg", "DPD max, kg", "Consignment",
        "Sending date", "Kind of delivery", "Country", "Our weight, kg", "DPD weight, kg",
        "Weight discrepancy", "Charge, PLN", "Conclusion",
    )  # fmt: skip


def test_r089_the_two_sheets_speak_the_readers_language(client: TestClient, run_id: int) -> None:
    content = export(client, run_id, "ru")
    workbook = openpyxl.load_workbook(io.BytesIO(content))
    assert workbook.sheetnames[LIMIT_SHEET:] == ["Перевес", "По товарам"]
    _, limit = notes_and_rows(content, LIMIT_SHEET)
    assert [row["Вывод"] for row in limit] == [
        "Без основания", "Сомнительна", "Нет данных", "Обоснована",
    ]  # fmt: skip
    _, products = notes_and_rows(content, PRODUCTS_SHEET)
    assert [row["Расхождение веса"] for row in products] == ["да", "да", "нет", "да"]


def test_r089_the_table_is_filtered_and_frozen_below_the_lines_above_it(
    client: TestClient, run_id: int
) -> None:
    """Five lines of summary, an empty row, the header in row 7 and four charges in rows 8-11,
    fifteen columns A-O; one line, an empty row, the header in row 3 and four shipments in rows
    4-7, thirteen columns A-M."""
    workbook = openpyxl.load_workbook(io.BytesIO(export(client, run_id)))
    limit, products = workbook.worksheets[LIMIT_SHEET], workbook.worksheets[PRODUCTS_SHEET]
    assert (limit.auto_filter.ref, limit.freeze_panes) == ("A7:O11", "A8")
    assert (products.auto_filter.ref, products.freeze_panes) == ("A3:M7", "A4")


def test_r038_every_text_of_the_two_sheets_is_stored_as_text(
    client: TestClient, run_id: int
) -> None:
    workbook = openpyxl.load_workbook(io.BytesIO(export(client, run_id)))
    texts = [
        cell
        for sheet in workbook.worksheets[LIMIT_SHEET:]
        for row in sheet.iter_rows()
        for cell in row
        if isinstance(cell.value, str)
    ]
    assert len(texts) > 50
    assert all((cell.data_type, cell.quotePrefix) == ("s", True) for cell in texts)
