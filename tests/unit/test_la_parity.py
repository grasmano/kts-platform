"""The parity comparison (tools/la_parity, D-57) finds a difference and never shows a value."""

import os
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Column,
    Date,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
)
from sqlalchemy.orm import Session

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


# --- review WP3: what the comparison must not let through --------------------------------------


def _rates_snapshot(day_pointed: int) -> dict[str, Any]:
    """Two rates of one file on two days and a verdict pointing at one of them."""
    metadata = MetaData()
    rate = Table(
        "exchange_rate",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("currency", String),
        Column("effective_date", Date),
    )
    verdict = Table(
        "audit_result",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("exchange_rate_id", ForeignKey("exchange_rate.id")),
    )
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            rate.insert(),
            [
                {"id": 1, "currency": "EUR", "effective_date": date(2026, 8, 3)},
                {"id": 2, "currency": "EUR", "effective_date": date(2026, 8, 4)},
            ],
        )
        connection.execute(verdict.insert(), [{"id": 1, "exchange_rate_id": day_pointed}])
        tables = snapshot._tables(connection, metadata)
    engine.dispose()
    return {"outcomes": {}, "tables": tables, "report": []}


def test_a_reference_to_the_rate_of_another_day_is_a_difference() -> None:
    same, lines = snapshot.compare(_rates_snapshot(1), _rates_snapshot(2))
    assert not same
    assert "table exchange_rate: 2 rows, all the same" in lines
    assert any(line.startswith("table audit_result: old 1, new 1, same 0") for line in lines)
    assert snapshot.compare(_rates_snapshot(1), _rates_snapshot(1))[0]


def test_dates_in_report_cells_are_compared_and_only_a_time_of_day_is_left_out() -> None:
    assert snapshot._cell(datetime(2026, 1, 1)) == "2026-01-01"
    # By the calendar day: one day reads the same at any hour, two days never do (cycle 2).
    assert snapshot._cell(datetime(2026, 1, 1, 14, 30)) == snapshot._cell(datetime(2026, 1, 1))
    assert snapshot._cell(datetime(2026, 1, 1, 14, 30)) != snapshot._cell(
        datetime(2026, 1, 2, 14, 30)
    )
    old, new = snap("1"), snap("1")
    old["report"] = [["Sheet", [["day"], [snapshot._cell(datetime(2026, 1, 1))]]]]
    new["report"] = [["Sheet", [["day"], [snapshot._cell(datetime(2026, 1, 2))]]]]
    same, lines = snapshot.compare(old, new)
    assert not same
    assert "report sheet Sheet: 1 cells differ (A2)" in lines


def test_a_column_lost_in_the_port_fails_the_parity() -> None:
    old, new = snap("1"), snap("1")
    new["tables"]["shipment"]["columns"].remove("content")
    for row in new["tables"]["shipment"]["rows"]:
        del row["values"]["content"]
    same, lines = snapshot.compare(old, new)
    assert not same
    assert any("columns only old ['content']" in line and "not accepted" in line for line in lines)


def test_two_empty_or_failed_runs_are_equal_but_not_the_acceptance() -> None:
    empty = {"outcomes": {"analysis": "E2042"}, "tables": {}, "report": []}
    assert snapshot.compare(empty, empty)[0]
    problems = snapshot.acceptance_problems(empty, empty)
    assert "old: the analysis did not run (E2042)" in problems
    assert (
        "new: the analysis took 0 invoice files and 0 order files; L01 needs 8 and 22" in problems
    )
    assert "old: no verdicts" in problems and "new: the report has no rows" in problems


def test_l01_counts_the_files_the_analysis_took_not_every_file_loaded() -> None:
    """Two invoices waiting for a decision are loaded but not analysed (cycle 2)."""
    run = snap("1")
    run["tables"]["audit_result"] = {"columns": [], "rows": [{"locator": [], "values": {}}]}
    run["outcomes"]["inputs"] = {"dpd_invoice": 6, "company_orders": 22}
    problems = snapshot.acceptance_problems(run, run)
    assert "old: the analysis took 6 invoice files and 22 order files; L01 needs 8 and 22" in (
        problems
    )
    run["outcomes"]["inputs"] = {"dpd_invoice": 8, "company_orders": 22}
    assert snapshot.acceptance_problems(run, run) == []


def test_a_table_missing_on_one_side_fails_even_empty() -> None:
    old, new = snap("1"), snap("1")
    old["tables"]["exchange_rate"] = {"columns": ["id"], "rows": []}
    same, lines = snapshot.compare(old, new)
    assert not same
    assert "table only in the old program: exchange_rate (0 rows)" in lines


def test_a_failing_old_side_is_told_without_its_output_or_command(tmp_path: Path) -> None:
    """The stage and the exit code only: neither what the program printed nor the command line,
    which name files, folders or a cell of a real file (D-57, cycle 2)."""
    failing = [sys.executable, "-c", f"import sys; sys.stderr.write({SECRET!r}); sys.exit(2)"]
    told = snapshot.run_quietly(failing, tmp_path, dict(os.environ), 60)
    assert told == "the old program's side failed with exit code 2"
    # The secret is flushed: the timeout carries real output that must not be repeated.
    slow = [sys.executable, "-c", f"import time; print({SECRET!r}, flush=True); time.sleep(30)"]
    told = snapshot.run_quietly(slow, tmp_path, dict(os.environ), 0.5)
    assert told == "the old program's side did not finish in 0.5 s"
    missing = [str(tmp_path / "no-such-python.exe"), SECRET]
    assert snapshot.run_quietly(missing, tmp_path, dict(os.environ), 5) == (
        "the old program's side did not start"
    )
    fine = [sys.executable, "-c", "pass"]
    assert snapshot.run_quietly(fine, tmp_path, dict(os.environ), 60) is None


def test_l01_counts_the_inputs_of_the_saved_analysis() -> None:
    """On the snapshot itself: 8 invoice files loaded, 6 of them analysed, 2 waiting for a
    decision; 22 order files. L01 sees 6 and refuses (cycle 2)."""
    metadata = MetaData()
    files = Table(
        "import_file",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("source_type", String),
        Column("status", String),
    )
    inputs = Table(
        "analysis_input",
        metadata,
        Column("analysis_run_id", Integer, primary_key=True),
        Column("import_file_id", ForeignKey("import_file.id"), primary_key=True),
    )
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    invoices: list[dict[str, Any]] = [
        {"id": n, "source_type": "dpd_invoice", "status": "imported" if n <= 6 else "pending"}
        for n in range(1, 9)
    ]
    orders: list[dict[str, Any]] = [
        {"id": n, "source_type": "company_orders", "status": "imported"} for n in range(9, 31)
    ]
    with Session(engine) as session:
        session.execute(files.insert(), invoices + orders)
        analysed = [row["id"] for row in invoices + orders if row["status"] == "imported"]
        session.execute(
            inputs.insert(), [{"analysis_run_id": 1, "import_file_id": n} for n in analysed]
        )
        counted = snapshot._inputs(session, metadata, 1)
    engine.dispose()
    assert counted == {"dpd_invoice": 6, "company_orders": 22}
    run = snap("1")
    run["tables"]["audit_result"] = {"columns": [], "rows": [{"locator": [], "values": {}}]}
    run["outcomes"]["inputs"] = counted
    assert snapshot.acceptance_problems(run, run)[0].startswith("old: the analysis took 6 invoice")


def test_the_old_side_refuses_code_from_another_tree(tmp_path: Path) -> None:
    """The revision checked is the code that runs: an ``app`` found elsewhere (an installed copy)
    stops the old side with exit code 3 (cycle 2)."""
    checked = tmp_path / "checked"  # the repository passed: it has no app of its own
    checked.mkdir()
    elsewhere = tmp_path / "elsewhere" / "app"
    elsewhere.mkdir(parents=True)
    (elsewhere / "__init__.py").write_text("", encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(elsewhere.parent)}
    command = [
        sys.executable,
        str(TOOLS / "old_side.py"),
        "--repo",
        str(checked),
        "--work",
        str(tmp_path / "work"),
        "--out",
        str(tmp_path / "out.json"),
        "--source",
        str(tmp_path),
    ]
    told = snapshot.run_quietly(command, tmp_path, env, 60)
    assert told == "the old program's side failed with exit code 3"
    assert not (tmp_path / "out.json").exists()
