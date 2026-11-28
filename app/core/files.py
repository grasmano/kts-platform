"""Safe uploads and exports (SECURITY_BASELINE §8, S08, S09).

Uploads: an .xlsx is a ZIP archive, so the container is checked before any parser touches it
(ported from the intake of kts-logistics-auditor): size, ZIP signature, entry count, declared
unpacked size and compression ratio (zip bomb), workbook part present, no macros (the whole
content-type manifest is parsed). Our own XML parsing is defusedxml (no entity expansion, no
external entities), on size-bounded parts.

Then the sheet and row limits (at most 20 sheets, 200 000 rows) are counted on what the
importers will read, by the reader they use: openpyxl in read-only mode, which itself parses
through defusedxml. There is no second implementation of how openpyxl finds the workbook, its
sheets and their rows; any difference between the two would let a file pass the check and then
be read differently. Two counts must both stay within the limit:
- the rows openpyxl gives per sheet: the rows it yields (it fills gaps in the row numbers) or
  the size it reports (``max_row``, from the declared dimension), whichever is larger;
- the physical ``row`` elements of every part openpyxl opens as a sheet, counted without
  reading their numbers, so repeated or decreasing row numbers cannot hide parsing work.

Exports: every text cell that a spreadsheet would read as a formula is written as text.
"""

import io
import zipfile
from collections.abc import Iterable, Sequence
from typing import Any, Final
from xml.etree.ElementTree import Element, ParseError

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeElementTree
from openpyxl import Workbook, load_workbook
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from app.core.errors import AppError, ErrorCode

MAX_UPLOAD_BYTES: Final = 20 * 1024 * 1024
MAX_UNPACKED_BYTES: Final = 200 * 1024 * 1024
MAX_ENTRIES: Final = 1000
MAX_RATIO: Final = 100
ZIP_SIGNATURE: Final = b"PK\x03\x04"
MACRO_PARTS: Final = ("xl/vbaProject.bin",)
MAX_MANIFEST_BYTES: Final = 2 * 1024 * 1024
MAX_SHEETS: Final = 20
MAX_ROWS: Final = 200_000
FORMULA_PREFIXES: Final = ("=", "+", "-", "@", "\t", "\r")


def check_xlsx_upload(name: str, data: bytes, max_bytes: int = MAX_UPLOAD_BYTES) -> None:
    if len(data) > max_bytes:
        raise AppError(ErrorCode.FILE_TOO_LARGE)
    if not name.lower().endswith(".xlsx"):
        raise AppError(ErrorCode.NOT_A_WORKBOOK)
    if not data.startswith(ZIP_SIGNATURE):
        raise AppError(ErrorCode.NOT_A_WORKBOOK)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
            declared = sum(entry.file_size for entry in entries)
            if declared > MAX_UNPACKED_BYTES:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
            for entry in entries:
                if entry.compress_size and entry.file_size / entry.compress_size > MAX_RATIO:
                    raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
            names = {entry.filename for entry in entries}
            if "xl/workbook.xml" not in names or "[Content_Types].xml" not in names:
                raise AppError(ErrorCode.NOT_A_WORKBOOK)
            if any(part in names for part in MACRO_PARTS):
                raise AppError(ErrorCode.MACROS_NOT_ALLOWED)
            _check_content_types(archive)
            _check_sheets_and_rows(data, archive)
    except zipfile.BadZipFile as exc:
        raise AppError(ErrorCode.NOT_A_WORKBOOK) from exc


def _parse(archive: zipfile.ZipFile, part: str, budget: int) -> Element:
    """Parse a small XML part completely; a part over budget or unreadable is refused."""
    info = archive.getinfo(part)
    if info.file_size > budget:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
    with archive.open(part) as handle:
        content = handle.read(budget + 1)
    if len(content) > budget:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
    try:
        root: Element = SafeElementTree.fromstring(content)
    except DefusedXmlException as exc:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS) from exc
    except (ParseError, LookupError, ValueError) as exc:
        # LookupError, ValueError: an unknown or unsupported encoding in the XML declaration.
        raise AppError(ErrorCode.NOT_A_WORKBOOK) from exc
    return root


def _check_content_types(archive: zipfile.ZipFile) -> None:
    """Every declared content type is read from the parsed manifest (any encoding)."""
    root = _parse(archive, "[Content_Types].xml", MAX_MANIFEST_BYTES)
    for element in root.iter():
        content_type = element.attrib.get("ContentType", "")
        if "macroenabled" in content_type.lower() or "vbaproject" in content_type.lower():
            raise AppError(ErrorCode.MACROS_NOT_ALLOWED)


def _check_sheets_and_rows(data: bytes, archive: zipfile.ZipFile) -> None:
    """Sheets and rows as the importers' reader sees them (see the module docstring)."""
    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    except DefusedXmlException as exc:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS) from exc
    except Exception as exc:  # any reader failure: not a workbook that can be read
        raise AppError(ErrorCode.NOT_A_WORKBOOK) from exc
    try:
        if len(book.sheetnames) > MAX_SHEETS:
            raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
        # Read-only sheets; the openpyxl type stubs do not model them (``_worksheet_path``).
        sheets: list[Any] = [s for s in book.worksheets if isinstance(s, ReadOnlyWorksheet)]
        if not sheets:
            raise AppError(ErrorCode.NOT_A_WORKBOOK)
        physical = 0
        for sheet in sheets:
            # The exact archive member openpyxl opens for this sheet, once per sheet.
            physical += _count_row_elements(archive, sheet._worksheet_path, MAX_ROWS - physical)
        read = 0
        for sheet in sheets:
            read += _rows_read(sheet, MAX_ROWS - read)
    except AppError:
        raise
    except DefusedXmlException as exc:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS) from exc
    except Exception as exc:  # the reader failed on a sheet
        raise AppError(ErrorCode.NOT_A_WORKBOOK) from exc
    finally:
        book.close()


def _rows_read(sheet: Any, remaining: int) -> int:
    """Rows openpyxl gives for the sheet: the larger of the rows it yields (gaps filled) and the
    size it reports (``max_row``, from the declared dimension). Stops past the limit."""
    reported = sheet.max_row or 0
    if reported > remaining:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
    yielded = 0
    for _row in sheet.iter_rows(values_only=True):
        yielded += 1
        if yielded > remaining:
            raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
    return max(yielded, reported)


def _count_row_elements(archive: zipfile.ZipFile, part: str, remaining: int) -> int:
    """Physical ``row`` elements of one sheet part, streamed, without reading their numbers."""
    rows = 0
    with archive.open(part) as handle:
        try:
            for _event, element in SafeElementTree.iterparse(handle, events=("end",)):
                if element.tag.rsplit("}", 1)[-1] == "row":
                    rows += 1
                    if rows > remaining:
                        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
                element.clear()
        except DefusedXmlException as exc:
            raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS) from exc
        except (ParseError, LookupError, ValueError) as exc:
            raise AppError(ErrorCode.NOT_A_WORKBOOK) from exc
    return rows


def safe_cell(value: Any) -> Any:
    """Text that starts like a formula is prefixed with an apostrophe-safe marker."""
    if isinstance(value, str) and value.startswith(FORMULA_PREFIXES):
        return "'" + value
    return value


def xlsx_bytes(header: Sequence[str], rows: Iterable[Sequence[Any]], sheet: str) -> bytes:
    workbook = Workbook(write_only=True)
    worksheet = workbook.create_sheet(title=sheet[:31])
    worksheet.append([safe_cell(cell) for cell in header])
    for row in rows:
        cells = []
        for value in row:
            cleaned = safe_cell(value)
            cells.append(cleaned)
        worksheet.append(cells)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()
