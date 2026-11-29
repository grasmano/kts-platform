"""Parity of the Logistics Audit port (WP3): one driver and one snapshot for both programs.

The same files go through kts-logistics-auditor (SQLite) and the platform module (PostgreSQL):
price lists and exchange rates are loaded, every workbook is imported with its kind detected, one
analysis runs and its report is exported. The snapshot is what that left behind, without row ids
and timestamps. The comparison prints counts, table and column names and cell coordinates only:
the files are real DPD invoices and company orders (owner, 29.11.2026, D-57), so no value of them
reaches the screen, the log or Git.

This file imports nothing from either program: each side passes its own functions in.
"""

import hashlib
import io
import json
import os
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

# Not compared: the old program's own login placeholder and journal; the platform keeps people
# and the journal in core (WP2), and the journal's wording is the platform's (D-56).
SKIPPED_TABLES = frozenset({"audit_log", "users", "roles", "user_roles"})
# The actor of an analysis is "local" in the old program and the person or worker here (D-56).
SKIPPED_COLUMNS = frozenset({"actor"})
# Columns that tell rows of one table apart; a difference is reported against them.
LOCATOR_COLUMNS = frozenset(
    {
        "sha256",
        "source_type",
        "source_row",
        "rule",
        "charge_type",
        "is_header",
        "label",
        "currency",
        "valid_from",
        "service_kind",
    }
)
WORKBOOK_SUFFIX = ".xlsx"
# Deeper than any chain of references among the module's tables (verdict -> line -> shipment ->
# file); a deeper one means a cycle.
MAX_DEPTH = 8
# Columns one program has and the other has not, accepted by name (D-56). None so far: any other
# difference of columns fails the parity, it is not compared away.
ACCEPTED_COLUMN_DIFFERENCES: frozenset[tuple[str, str]] = frozenset()
# Tables one program has and the other has not, accepted by name; an empty one is no exception
# (review WP3, cycle 2). None so far.
ACCEPTED_TABLE_DIFFERENCES: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Side:
    """What one program offers the driver: its services and its tables."""

    import_upload: Callable[..., Any]
    load_tariff: Callable[..., Any]
    activate_tariff: Callable[..., Any]
    load_rates: Callable[..., Any]
    run_analysis: Callable[..., int]
    build_report: Callable[..., bytes]
    app_error: type[Exception]
    metadata: Any
    connect: Callable[[], Any]  # a SQLAlchemy connection context
    session: Callable[[], Any]  # a SQLAlchemy session context


# --- the files --------------------------------------------------------------------------------


def collect(sources: Sequence[Path]) -> list[tuple[str, Path]]:
    """Every workbook under the folders, once per content: (sha256, path), in a fixed order.

    The first folder that holds a content names it: the old program kept its copies under their
    hash, the folders before it keep the names the files came with (an order file's date is in
    its name).
    """
    found: dict[str, Path] = {}
    for source in sources:
        for path in sorted(source.rglob(f"*{WORKBOOK_SUFFIX}")):
            if path.is_file():
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                found.setdefault(digest, path)
    return sorted(found.items())


def _code(error: Exception, app_error: type[Exception]) -> str:
    if isinstance(error, app_error):
        return str(error.code.value)  # type: ignore[attr-defined]
    return f"exception:{type(error).__name__}"


def drive(
    side: Side,
    factory: Any,
    settings: Any,
    workbooks: Iterable[tuple[str, Path]],
    tariffs: Iterable[Path],
    rates: Iterable[Path],
) -> dict[str, Any]:
    """Load, import, analyse and export; return the snapshot."""
    outcomes: dict[str, Any] = {}
    for path in sorted(tariffs):
        key = f"tariff:{path.name}"
        try:
            loaded = side.load_tariff(factory, settings, path)
            side.activate_tariff(factory, settings, loaded.version_id)
            outcomes[key] = "loaded"
        except Exception as exc:
            outcomes[key] = _code(exc, side.app_error)
    for path in sorted(rates):
        key = f"rates:{path.name}"
        try:
            side.load_rates(factory, settings, path)
            outcomes[key] = "loaded"
        except Exception as exc:
            outcomes[key] = _code(exc, side.app_error)
    for digest, path in workbooks:
        try:
            with path.open("rb") as stream:
                result = side.import_upload(factory, settings, None, stream, path.name)
            outcomes[digest] = {
                "status": str(result.status),
                "duplicate": result.duplicate,
                "shipments": result.shipments,
                "rows": result.rows,
                "unknown_charges": result.unknown_charges,
                "products": result.products,
                "skipped_rows": result.skipped_rows,
            }
        except Exception as exc:
            outcomes[digest] = {"refused": _code(exc, side.app_error)}
    report: list[Any] = []
    try:
        run_id = side.run_analysis(factory, settings)
        with side.session() as session:
            report = _sheets(side.build_report(session, run_id, "ru"))
            outcomes["inputs"] = _inputs(session, side.metadata, run_id)
        outcomes["analysis"] = "done"
    except Exception as exc:
        outcomes["analysis"] = _code(exc, side.app_error)
    with side.connect() as connection:
        tables = _tables(connection, side.metadata)
    return {"outcomes": outcomes, "tables": tables, "report": report}


def _inputs(session: Any, metadata: Any, run_id: int) -> dict[str, int]:
    """How many files of each kind the saved analysis took (L01 counts these, not every file
    loaded: one waiting for a decision is not analysed)."""
    from sqlalchemy import func, select

    tables = {t.name: t for t in metadata.sorted_tables}
    files, inputs = tables["import_file"], tables["analysis_input"]
    rows = session.execute(
        select(files.c.source_type, func.count())
        .join(inputs, inputs.c.import_file_id == files.c.id)
        .where(inputs.c.analysis_run_id == run_id)
        .group_by(files.c.source_type)
    )
    return {str(kind): int(count) for kind, count in rows}


# --- the snapshot -----------------------------------------------------------------------------


class _Skip:
    pass


SKIP = _Skip()


def canonical(value: Any) -> Any:
    """One spelling for a value whichever database returned it."""
    if isinstance(value, datetime):
        return SKIP
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    if isinstance(value, float):
        return format(Decimal(repr(value)).normalize(), "f")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): canonical(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [canonical(v) for v in value]
    return str(value)


def _tables(connection: Any, metadata: Any) -> dict[str, Any]:
    from sqlalchemy import select

    tables = {t.name: t for t in metadata.sorted_tables if t.name not in SKIPPED_TABLES}
    rows = {
        name: [dict(r._mapping) for r in connection.execute(select(table))]
        for name, table in tables.items()
    }
    references = {
        name: {fk.parent.name: fk.column.table.name for fk in table.foreign_keys}
        for name, table in tables.items()
    }
    by_id = {
        name: {row["id"]: row for row in table_rows if "id" in row}
        for name, table_rows in rows.items()
    }

    digests: dict[tuple[str, Any], str] = {}

    def values(name: str, row: dict[str, Any], depth: int = 0) -> dict[str, Any]:
        """The row without its id and timestamps. A reference is a digest of every value of the
        row it points at (recursively): two references agree only when they point at equal rows,
        not merely at rows that look alike (two rates of one file on different days)."""
        refs = references[name]
        found: dict[str, Any] = {}
        for column, value in row.items():
            if column in SKIPPED_COLUMNS or (column == "id" and column not in refs):
                continue
            if column in refs:
                found[column] = reference(refs[column], value, depth)
                continue
            item = canonical(value)
            if item is not SKIP:
                found[column] = item
        return found

    def reference(target: str, value: Any, depth: int) -> Any:
        if value is None:
            return None
        if depth > MAX_DEPTH:
            raise ValueError("references nest deeper than the module's tables do")
        if target not in by_id or value not in by_id[target]:
            return "<outside>"
        key = (target, value)
        if key not in digests:
            pointed = values(target, by_id[target][value], depth + 1)
            digests[key] = "ref:" + hashlib.sha256(_text([target, pointed]).encode()).hexdigest()
        return digests[key]

    return {
        name: {
            "columns": sorted(c.name for c in tables[name].columns),
            "rows": [
                {
                    "locator": _locate(name, row, by_id, references, 0),
                    "values": values(name, row),
                }
                for row in table_rows
            ],
        }
        for name, table_rows in rows.items()
    }


def _pointed(
    target: str,
    value: Any,
    by_id: dict[str, dict[Any, dict[str, Any]]],
    references: dict[str, dict[str, str]],
    depth: int,
) -> Any:
    """For pairing differing rows only: the locator of the row pointed at."""
    if value is None:
        return None
    if depth > MAX_DEPTH:
        return "<deep>"
    if target in by_id and value in by_id[target]:
        return _locate(target, by_id[target][value], by_id, references, depth + 1)
    return "<outside>"


def _locate(
    name: str,
    row: dict[str, Any],
    by_id: dict[str, dict[Any, dict[str, Any]]],
    references: dict[str, dict[str, str]],
    depth: int,
) -> Any:
    """The row's identity: its locator columns and the identity of every row it points at."""
    refs = references[name]
    found: dict[str, Any] = {}
    for column, value in row.items():
        if column in refs:
            found[column] = _pointed(refs[column], value, by_id, references, depth)
        elif column in LOCATOR_COLUMNS:
            found[column] = canonical(value)
    return [name, found]


def _sheets(content: bytes) -> list[Any]:
    """The report's sheets in their order: [title, rows] pairs (a JSON object would sort them)."""
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        return [
            [sheet.title, [[_cell(v) for v in row] for row in sheet.iter_rows(values_only=True)]]
            for sheet in book.worksheets
        ]
    finally:
        book.close()


def _cell(value: Any) -> Any:
    """A report cell. A date or a moment is compared by its calendar day: openpyxl reads a date
    cell as a datetime at midnight, and a time of day (when the analysis ran) is left out, so one
    day reads the same at any hour and two days never do (review WP3, cycle 2)."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    return canonical(value)


def dump(snapshot: dict[str, Any], path: Path) -> None:
    path.write_text(json.dumps(snapshot, ensure_ascii=False, sort_keys=True), encoding="utf-8")


# --- the comparison ---------------------------------------------------------------------------


def _text(item: Any) -> str:
    return json.dumps(item, ensure_ascii=False, sort_keys=True)


def compare(old: dict[str, Any], new: dict[str, Any]) -> tuple[bool, list[str]]:
    """Whether the snapshots agree, and a report of counts and names only."""
    lines: list[str] = []
    same = True

    old_outcomes, new_outcomes = old["outcomes"], new["outcomes"]
    workbooks = [k for k in old_outcomes if len(k) == 64]
    kinds = Counter(
        "refused " + str(v["refused"]) if "refused" in v else f"{v['status']}"
        for k, v in old_outcomes.items()
        if k in workbooks
    )
    lines.append(f"files: {len(workbooks)} workbooks; old program: {dict(sorted(kinds.items()))}")
    differing: Counter[str] = Counter()
    for key in sorted(set(old_outcomes) | set(new_outcomes)):
        a, b = old_outcomes.get(key), new_outcomes.get(key)
        if a != b:
            same = False
            label = "workbook" if len(key) == 64 else key.split(":")[0]
            fields = (
                sorted(f for f in set(a) | set(b) if a.get(f) != b.get(f))
                if isinstance(a, dict) and isinstance(b, dict)
                else ["outcome"]
            )
            differing[f"{label}: {', '.join(fields)}"] += 1
            if not isinstance(a, dict) or not isinstance(b, dict):
                lines.append(f"  outcome differs for {label}: old {_brief(a)}, new {_brief(b)}")
    for item, count in sorted(differing.items()):
        lines.append(f"  outcome differs ({count}x): {item}")

    old_tables, new_tables = old["tables"], new["tables"]
    for name in sorted(set(old_tables) - set(new_tables)):
        count = len(old_tables[name]["rows"])
        lines.append(f"table only in the old program: {name} ({count} rows)")
        same = same and name in ACCEPTED_TABLE_DIFFERENCES
    for name in sorted(set(new_tables) - set(old_tables)):
        lines.append(f"table only in the module: {name} ({len(new_tables[name]['rows'])} rows)")
        same = same and name in ACCEPTED_TABLE_DIFFERENCES
    for name in sorted(set(old_tables) & set(new_tables)):
        ok, table_lines = _compare_table(name, old_tables[name], new_tables[name])
        same = same and ok
        lines.extend(table_lines)

    ok, report_lines = _compare_report(old["report"], new["report"])
    same = same and ok
    lines.extend(report_lines)
    lines.append("PARITY: " + ("SAME" if same else "DIFFERENT"))
    return same, lines


# ACCEPTANCE_V1 L01: the parity is shown on at least 8 invoices and 22 order files of a6955ac.
ACCEPTANCE_REVISION = "a6955ac"
MIN_INVOICE_FILES = 8
MIN_ORDER_FILES = 22


def acceptance_problems(old: dict[str, Any], new: dict[str, Any]) -> list[str]:
    """What keeps a run from counting as the acceptance parity, apart from equality: two empty
    or two failed runs are equal too (review WP3). Counts only."""
    problems: list[str] = []
    for side, snap in (("old", old), ("new", new)):
        analysis = snap["outcomes"].get("analysis")
        if analysis != "done":
            problems.append(f"{side}: the analysis did not run ({_brief(analysis)})")
        inputs = snap["outcomes"].get("inputs", {})
        invoices, orders = inputs.get("dpd_invoice", 0), inputs.get("company_orders", 0)
        if invoices < MIN_INVOICE_FILES or orders < MIN_ORDER_FILES:
            problems.append(
                f"{side}: the analysis took {invoices} invoice files and {orders} order files; "
                f"L01 needs {MIN_INVOICE_FILES} and {MIN_ORDER_FILES}"
            )
        if not snap["tables"].get("audit_result", {}).get("rows"):
            problems.append(f"{side}: no verdicts")
        if not any(len(rows) > 1 for _, rows in snap["report"]):
            problems.append(f"{side}: the report has no rows")
    return problems


def loaded_counts(snap: dict[str, Any]) -> str:
    files = snap["tables"].get("import_file", {}).get("rows", [])
    kinds = Counter(row["values"].get("source_type") for row in files)
    inputs = snap["outcomes"].get("inputs", {})
    verdicts = len(snap["tables"].get("audit_result", {}).get("rows", []))
    return (
        f"loaded: {kinds.get('dpd_invoice', 0)} invoice files, "
        f"{kinds.get('company_orders', 0)} order files; analysed: "
        f"{inputs.get('dpd_invoice', 0)} and {inputs.get('company_orders', 0)}; "
        f"{verdicts} verdicts"
    )


def _brief(outcome: Any) -> str:
    """An outcome without its numbers: a status, an error code or a refusal."""
    if isinstance(outcome, dict):
        return str(outcome.get("refused") or outcome.get("status"))
    return str(outcome)


def _compare_table(name: str, old: dict[str, Any], new: dict[str, Any]) -> tuple[bool, list[str]]:
    lines: list[str] = []
    old_columns, new_columns = set(old["columns"]), set(new["columns"])
    # A column lost or added in the port fails the parity, unless accepted by name: comparing
    # only the shared columns would hide a field no longer kept (review WP3).
    unaccepted = {
        column
        for column in old_columns ^ new_columns
        if (name, column) not in ACCEPTED_COLUMN_DIFFERENCES and column not in SKIPPED_COLUMNS
    }
    if old_columns != new_columns:
        lines.append(
            f"table {name}: columns only old {sorted(old_columns - new_columns)}, "
            f"only new {sorted(new_columns - old_columns)}"
            + (" (not accepted)" if unaccepted else " (accepted)")
        )
    shared = (old_columns & new_columns) - SKIPPED_COLUMNS

    def kept(row: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in row["values"].items() if k in shared}

    a = Counter(_text(kept(row)) for row in old["rows"])
    b = Counter(_text(kept(row)) for row in new["rows"])
    matched = sum((a & b).values())
    only_old, only_new = a - b, b - a
    total_old, total_new = len(old["rows"]), len(new["rows"])
    if not only_old and not only_new:
        lines.append(f"table {name}: {total_old} rows, all the same")
        return not unaccepted, lines
    lines.append(
        f"table {name}: old {total_old}, new {total_new}, same {matched}, "
        f"only old {sum(only_old.values())}, only new {sum(only_new.values())}"
    )
    # Pair the differing rows by their identity and name the columns that differ.
    by_locator_old: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_locator_new: dict[str, list[dict[str, Any]]] = defaultdict(list)
    left, right = Counter(only_old), Counter(only_new)
    for row in old["rows"]:
        text = _text(kept(row))
        if left[text] > 0:
            left[text] -= 1
            by_locator_old[_text(row["locator"])].append(kept(row))
    for row in new["rows"]:
        text = _text(kept(row))
        if right[text] > 0:
            right[text] -= 1
            by_locator_new[_text(row["locator"])].append(kept(row))
    columns: Counter[str] = Counter()
    unpaired = 0
    for loc in set(by_locator_old) | set(by_locator_new):
        olds, news = by_locator_old.get(loc, []), by_locator_new.get(loc, [])
        for x, y in zip(olds, news, strict=False):
            for column in sorted(set(x) | set(y)):
                if x.get(column) != y.get(column):
                    columns[column] += 1
        unpaired += abs(len(olds) - len(news))
    for column, count in sorted(columns.items()):
        lines.append(f"  column {column} differs in {count} paired rows")
    if unpaired:
        lines.append(f"  {unpaired} rows without a partner of the same identity")
    return False, lines


def _compare_report(old_sheets: list[Any], new_sheets: list[Any]) -> tuple[bool, list[str]]:
    lines: list[str] = []
    same = True
    old, new = dict(map(tuple, old_sheets)), dict(map(tuple, new_sheets))
    if list(old) != list(new):
        same = False
        lines.append(f"report sheets: old {list(old)}, new {list(new)}")
    for title in [t for t in old if t in new]:
        a, b = old[title], new[title]
        cells: list[str] = []
        for r in range(max(len(a), len(b))):
            x = a[r] if r < len(a) else []
            y = b[r] if r < len(b) else []
            for c in range(max(len(x), len(y))):
                if (x[c] if c < len(x) else None) != (y[c] if c < len(y) else None):
                    cells.append(_coordinate(r, c))
        if cells:
            same = False
            shown = ", ".join(cells[:10]) + (" …" if len(cells) > 10 else "")
            lines.append(f"report sheet {title}: {len(cells)} cells differ ({shown})")
        else:
            lines.append(f"report sheet {title}: {len(a)} rows, all the same")
    return same, lines


def _coordinate(row: int, column: int) -> str:
    letters = ""
    number = column + 1
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return f"{letters}{row + 1}"


TRIAL_NOTE = "TRIAL RUN on other sources: not the acceptance parity (D-57)"


def choose_sources(
    defaults: Sequence[Path], chosen: str | None, say: Callable[[str], None]
) -> list[Path]:
    """The folders of the workbooks. Other folders than D-57's (``chosen``) make a trial run:
    that is said first, before anything can fail, so that no outcome of the run reads as the
    acceptance (review WP3, cycle 3). A folder that cannot be looked at stops the run, by a
    fixed text."""
    if chosen:
        say(TRIAL_NOTE)
    folders = [Path(item) for item in chosen.split(os.pathsep)] if chosen else list(defaults)
    try:
        return [folder for folder in folders if folder.is_dir()]
    except OSError:
        prefix = TRIAL_NOTE + "\n" if chosen else ""
        raise RuntimeError(prefix + "a source folder could not be looked at") from None


def old_revision(repo: Path) -> tuple[str, bool]:
    """The old repository's commit and whether its code (``app``) is as committed. Either is
    confirmed only by a git command that succeeded: a failed one gives no commit and no clean
    tree, never an empty answer read as "nothing changed" (review WP3). Status runs without
    optional locks: a plain one refreshes the old repository's index, which is only read."""
    import shutil
    import subprocess

    git = shutil.which("git")
    if git is None:
        return "", False
    head = subprocess.run(  # noqa: S603 - git on the old repository, read only
        [git, "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    status = subprocess.run(  # noqa: S603
        [git, "--no-optional-locks", "-C", str(repo), "status", "--porcelain", "--", "app"],
        capture_output=True,
        text=True,
        check=False,
    )
    commit = head.stdout.strip() if head.returncode == 0 else ""
    clean = status.returncode == 0 and not status.stdout.strip()
    return commit, clean


def run_quietly(command: list[str], cwd: Path, env: dict[str, str], timeout: float) -> str | None:
    """Run the old program's side; None when it succeeded, else a fixed text: the stage and the
    exit code. Nothing it printed is repeated, and neither is the command line: they can name
    the files, the folders or a cell of a real file (D-57, review WP3)."""
    import subprocess

    try:
        done = subprocess.run(  # noqa: S603 - this repository's script in the old Python
            command, cwd=cwd, env=env, capture_output=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired:
        return f"the old program's side did not finish in {timeout:g} s"
    except OSError:
        return "the old program's side did not start"
    if done.returncode != 0:
        return f"the old program's side failed with exit code {done.returncode}"
    return None


def load(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return result
