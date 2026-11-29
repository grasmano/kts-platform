"""The parity comparison (tools/la_parity, D-57) finds a difference and never shows a value."""

import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

TOOLS = Path(__file__).resolve().parents[2] / "tools" / "la_parity"
sys.path.insert(0, str(TOOLS))
import snapshot  # noqa: E402 - tools/la_parity

SECRET = "Fictional Person, 1 Example Street"
SHA = "a" * 64


def snap(price: str, name: str = SECRET, sheet_cell: str = SECRET) -> dict[str, Any]:
    file = {"locator": ["import_file", {"sha256": SHA}], "values": {"sha256": SHA}}
    shipment = {
        "locator": ["shipment", {"source_row": 2, "import_file_id": file["locator"]}],
        "values": {"source_row": 2, "content": name, "total_price": price},
    }
    return {
        "outcomes": {SHA: {"status": "imported", "shipments": 1}, "analysis": "done"},
        "tables": {
            "import_file": {"columns": ["id", "sha256"], "rows": [file]},
            "shipment": {
                "columns": ["content", "id", "source_row", "total_price"],
                "rows": [shipment],
            },
        },
        "report": [["Sheet", [["header"], [sheet_cell, price]]]],
    }


def test_the_same_snapshots_are_the_same() -> None:
    same, lines = snapshot.compare(snap("10.50"), snap("10.50"))
    assert same
    assert lines[-1] == "PARITY: SAME"


def test_a_difference_is_named_by_column_and_cell_without_the_values() -> None:
    same, lines = snapshot.compare(snap("10.50", name=SECRET), snap("10.51", name="Other Name"))
    text = "\n".join(lines)
    assert not same
    assert "column total_price differs in 1 paired rows" in text
    assert "column content differs in 1 paired rows" in text
    assert "report sheet Sheet: 1 cells differ (B2)" in text
    for value in (SECRET, "Other Name", "10.50", "10.51"):
        assert value not in text


def test_an_outcome_difference_shows_the_status_not_the_numbers() -> None:
    old, new = snap("1"), snap("1")
    new["outcomes"][SHA] = {"refused": "E2010"}
    same, lines = snapshot.compare(old, new)
    assert not same
    assert "  outcome differs (1x): workbook: refused, shipments, status" in lines


def test_one_spelling_whichever_database_returned_the_value() -> None:
    assert snapshot.canonical(Decimal("10.500")) == snapshot.canonical(Decimal("10.5")) == "10.5"
    assert snapshot.canonical(Decimal("1E+2")) == "100"
    assert snapshot.canonical(date(2026, 8, 19)) == "2026-08-19"
    assert snapshot.canonical(datetime(2026, 8, 19, tzinfo=UTC)) is snapshot.SKIP
    assert snapshot.canonical({"b": Decimal("1.0"), "a": [Decimal("2.50")]}) == {
        "a": ["2.5"],
        "b": "1",
    }


def test_the_report_keeps_its_sheet_order_through_json(tmp_path: Path) -> None:
    data = snap("1")
    data["report"] = [["B", []], ["A", []]]
    snapshot.dump(data, tmp_path / "s.json")
    assert [title for title, _ in snapshot.load(tmp_path / "s.json")["report"]] == ["B", "A"]
