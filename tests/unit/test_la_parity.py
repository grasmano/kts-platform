"""The parity comparison (tools/la_parity, D-57) finds a difference and never shows a value."""

import io
import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook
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


def _report_bytes() -> bytes:
    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["heading"])
    sheet.append(["row"])
    content = io.BytesIO()
    book.save(content)
    return content.getvalue()


def test_drive_counts_the_analysis_inputs_into_the_snapshot() -> None:
    """Through ``drive`` itself: 8 invoice files loaded, 6 of them inputs of the saved analysis,
    2 waiting for a decision; 22 order files. The snapshot says 6 and 22, and L01 refuses
    (review WP3, cycle 3)."""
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
    verdicts = Table(
        "audit_result",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("import_file_id", ForeignKey("import_file.id")),
    )
    engine = create_engine("sqlite://")
    metadata.create_all(engine)
    loaded: list[dict[str, Any]] = [
        {"id": n, "source_type": "dpd_invoice", "status": "imported" if n <= 6 else "pending"}
        for n in range(1, 9)
    ] + [{"id": n, "source_type": "company_orders", "status": "imported"} for n in range(9, 31)]

    def run_analysis(*_: Any) -> int:
        with engine.begin() as connection:
            connection.execute(files.insert(), loaded)
            connection.execute(
                inputs.insert(),
                [
                    {"analysis_run_id": 1, "import_file_id": row["id"]}
                    for row in loaded
                    if row["status"] == "imported"
                ],
            )
            connection.execute(verdicts.insert(), [{"id": 1, "import_file_id": 1}])
        return 1

    @contextmanager
    def session() -> Iterator[Session]:
        with Session(engine) as opened:
            yield opened

    def unused(*_: Any) -> Any:
        raise AssertionError("not called without files, price lists and rates")

    side = snapshot.Side(
        import_upload=unused,
        load_tariff=unused,
        activate_tariff=unused,
        load_rates=unused,
        run_analysis=run_analysis,
        build_report=lambda *_: _report_bytes(),
        app_error=Exception,
        metadata=metadata,
        connect=engine.connect,
        session=session,
    )
    made = snapshot.drive(side, None, None, [], [], [])
    engine.dispose()
    assert made["outcomes"]["analysis"] == "done"
    assert made["outcomes"]["inputs"] == {"dpd_invoice": 6, "company_orders": 22}
    assert snapshot.loaded_counts(made).startswith("loaded: 8 invoice files, 22 order files")
    problems = snapshot.acceptance_problems(made, made)
    assert problems == [
        "old: the analysis took 6 invoice files and 22 order files; L01 needs 8 and 22",
        "new: the analysis took 6 invoice files and 22 order files; L01 needs 8 and 22",
    ]


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    git = shutil.which("git")
    assert git is not None
    # Unsigned and with a fictional author whatever the person's own git settings say.
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    return subprocess.run(  # noqa: S603 - git on a fictional repository of the test
        [git, *identity, "-c", "commit.gpgSign=false", "-C", str(repo), *args],
        check=check,
        capture_output=True,
        text=True,
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_the_revision_is_confirmed_only_by_git_commands_that_succeeded(tmp_path: Path) -> None:
    """L01: a clean tree and its commit; changed code is not clean; a status that fails (a broken
    index) is not read as "nothing changed", while rev-parse still answers (cycle 3)."""
    repo = tmp_path / "old"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "fictional")
    commit, clean = snapshot.old_revision(repo)
    assert len(commit) == 40 and clean
    (repo / "app" / "__init__.py").write_text("changed = True\n", encoding="utf-8")
    assert snapshot.old_revision(repo) == (commit, False)
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / ".git" / "index").write_bytes(b"not an index")
    assert snapshot.old_revision(repo) == (commit, False)
    assert snapshot.old_revision(tmp_path / "not-a-repository") == ("", False)
    # A rev-parse that fails yet prints: in a repository without a commit it answers "HEAD" on
    # its output and fails. That output is no commit (cycle 4).
    empty = tmp_path / "empty"
    (empty / "app").mkdir(parents=True)
    _git(empty, "init", "-q")
    failing = _git(empty, "rev-parse", "HEAD", check=False)
    assert failing.returncode != 0 and failing.stdout.strip()
    assert snapshot.old_revision(empty)[0] == ""


def test_a_trial_run_is_said_before_a_folder_can_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Other folders than D-57's: the trial is said first; a folder that cannot be looked at
    stops the run by a fixed text that says it too (cycle 3)."""
    said: list[str] = []
    said_before_the_folder: list[list[str]] = []

    def refusing(_: Path) -> bool:
        # What had been said when the folder was first looked at (cycle 4).
        said_before_the_folder.append(list(said))
        raise PermissionError(SECRET)

    monkeypatch.setattr(Path, "is_dir", refusing)
    with pytest.raises(RuntimeError) as caught:
        snapshot.choose_sources([], str(tmp_path / "other"), said.append)
    assert said_before_the_folder == [[snapshot.TRIAL_NOTE]]
    assert said == [snapshot.TRIAL_NOTE]
    assert str(caught.value) == snapshot.TRIAL_NOTE + "\na source folder could not be looked at"
    assert SECRET not in str(caught.value)
    monkeypatch.undo()
    said.clear()
    assert snapshot.choose_sources([tmp_path], None, said.append) == [tmp_path]
    assert said == []  # the acceptance folders: no trial
