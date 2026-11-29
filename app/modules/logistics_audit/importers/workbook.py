"""Reading workbooks within the limits of docs/SECURITY.md, and exact value conversion."""

import warnings
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from itertools import zip_longest
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import ParseError

import openpyxl
from openpyxl.utils import get_column_letter
from openpyxl.workbook.workbook import Workbook
from openpyxl.worksheet._read_only import ReadOnlyWorksheet
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode

Row = tuple[Any, ...]

# Real order sheets carry an Excel 2010 data-validation list, which openpyxl reports it drops.
# Validation rules restrict typing in Excel; they do not change a stored value.
DATA_VALIDATION_WARNING = "Data Validation extension is not supported"


@contextmanager
def open_workbook(path: Path, settings: Settings, *, formulas: bool = False) -> Iterator[Workbook]:
    """Open with cached values only: formulas are never evaluated (R035).

    ``formulas=True`` exposes formula text instead of values. It exists only for
    ``ensure_formulas_have_values``; data is never read that way.

    The file handle is ours, not openpyxl's, and is closed on every exit. When openpyxl fails
    half-way through opening, its archive stays referenced by the exception, and on Windows the
    stored copy of a rejected upload could then not be deleted.
    """
    with path.open("rb") as handle:
        try:
            workbook = openpyxl.load_workbook(
                handle, read_only=True, data_only=not formulas, keep_links=False
            )
        except (zipfile.BadZipFile, KeyError, ValueError, OSError, ParseError) as exc:
            raise AppError(ErrorCode.WORKBOOK_UNREADABLE) from exc
        try:
            if len(workbook.sheetnames) > settings.max_sheets:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
            yield workbook
        finally:
            workbook.close()


@contextmanager
def sheet_rows(sheet: ReadOnlyWorksheet, settings: Settings) -> Iterator[Iterator[tuple[int, Row]]]:
    """Rows as ``(excel_row_number, values)``, refusing sheets beyond the row limit (R033).

    The reader is closed explicitly on every exit. An abandoned openpyxl row generator keeps the
    sheet's archive member open, and on Windows an open file cannot be deleted, so a rejected
    upload could not be removed from storage.
    """
    # The stubs declare iter_rows on Worksheet only; the read-only sheet provides it at runtime.
    source = sheet.iter_rows(values_only=True)  # type: ignore[misc]

    def rows() -> Iterator[tuple[int, Row]]:
        number = 0
        while True:
            # The sheet XML is parsed lazily, row by row, so the filter is scoped to each step
            # and never leaks to the caller between rows.
            with warnings.catch_warnings():
                warnings.filterwarnings(
                    "ignore", message=DATA_VALIDATION_WARNING, category=UserWarning
                )
                values = next(source, None)
            if values is None:
                return
            number += 1
            if number > settings.max_rows + 1:
                raise AppError(ErrorCode.TOO_MANY_ROWS, limit=settings.max_rows)
            yield number, values

    try:
        yield rows()
    finally:
        close = getattr(source, "close", None)
        if close is not None:
            close()


def _is_formula(cell: Any) -> bool:
    return (isinstance(cell, str) and cell.startswith("=")) or isinstance(
        cell, ArrayFormula | DataTableFormula
    )


def ensure_formulas_have_values(path: Path, settings: Settings) -> None:
    """Refuse a workbook in which a formula has no saved result (R023i).

    With cached values only, such a cell reads as empty: a weight entered as a formula and saved
    without recalculation would silently become "no weight". Reading the workbook a second time
    for formula text tells an empty cell from an unevaluated one.
    """
    with (
        open_workbook(path, settings) as values,
        open_workbook(path, settings, formulas=True) as formulas,
    ):
        for value_sheet, formula_sheet in zip(values.worksheets, formulas.worksheets, strict=True):
            with (
                sheet_rows(value_sheet, settings) as value_rows,
                sheet_rows(formula_sheet, settings) as formula_rows,
            ):
                for (number, value_row), (_, formula_row) in zip(
                    value_rows, formula_rows, strict=True
                ):
                    for value, formula in zip_longest(value_row, formula_row):
                        if value is None and _is_formula(formula):
                            raise AppError(
                                ErrorCode.FORMULA_WITHOUT_VALUE,
                                # Its number, not its name: the name comes from the file.
                                sheet=values.worksheets.index(value_sheet) + 1,
                                row=number,
                            )


def is_blank(values: Row) -> bool:
    return all(value is None or (isinstance(value, str) and not value.strip()) for value in values)


def to_decimal(value: Any, places: int, column: str, row: int, *, digits: int = 12) -> Decimal:
    """Convert a cell to Decimal without passing through binary arithmetic (R002).

    openpyxl returns numeric cells as float; ``repr`` gives the shortest string that round-trips,
    which is the number as typed. More fractional digits than ``places`` means the source holds a
    computed value that would need rounding, and rounding at import is refused. ``digits`` is the
    total precision the value is stored with; a larger value is refused here, as a catalogued
    error, rather than failing later in the database.
    """
    if isinstance(value, bool) or value is None:
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
    try:
        if isinstance(value, int):
            number = Decimal(value)
        elif isinstance(value, float):
            number = Decimal(repr(value))
        elif isinstance(value, str):
            number = Decimal(value.strip())
        else:
            raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
    except InvalidOperation as exc:
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row) from exc
    if not number.is_finite():
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
    exponent = number.normalize().as_tuple().exponent
    if isinstance(exponent, int) and exponent < -places:
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
    if abs(number) >= Decimal(10) ** (digits - places):
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
    return number


def to_int(value: Any, column: str, row: int) -> int:
    number = to_decimal(value, 0, column, row)
    return int(number)


def to_date(value: Any, column: str, row: int) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)


def to_text(value: Any) -> str | None:
    """Identifiers and codes as text; numeric cells keep their digits, never a trailing '.0'."""
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text or None


def check_columns(header: Row, expected: tuple[str, ...]) -> dict[str, int]:
    """Map column names to positions; any missing or unexpected column rejects the file."""
    names = [to_text(cell) for cell in header]
    present = [name for name in names if name]
    missing = [name for name in expected if name not in present]
    # An unexpected or repeated heading is named by its column letter, not by its text: the text
    # comes from the file and may be anything, an address among them (SECURITY_BASELINE §1.4).
    seen: set[str] = set()
    unexpected: list[str] = []
    for index, name in enumerate(names):
        if name and (name not in expected or name in seen):
            unexpected.append(get_column_letter(index + 1))
        if name:
            seen.add(name)
    if missing or unexpected:
        raise AppError(
            ErrorCode.SCHEMA_MISMATCH,
            missing=", ".join(missing) or "-",
            unexpected=", ".join(unexpected) or "-",
        )
    return {name: index for index, name in enumerate(names) if name}
