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

openpyxl loads the shared strings and the stylesheet whole, also in read-only mode, so its load
runs step by step (``_load_book``) and the memory-building steps are preceded by limits: the
shared strings in bytes and entries, every other part parsed whole in bytes, the number of
sheets before the stylesheet and the sheets are read.

Exports: every text cell that a spreadsheet would read as a formula is written as text.
"""

import io
import zipfile
from collections.abc import Iterable, Sequence
from typing import Any, Final
from xml.etree.ElementTree import Element, ParseError
from xml.sax import SAXException
from xml.sax.handler import ContentHandler

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeElementTree
from defusedxml import sax as SafeSax
from openpyxl import Workbook
from openpyxl.packaging import relationship as openpyxl_relationship
from openpyxl.reader import excel as openpyxl_excel
from openpyxl.styles.stylesheet import apply_stylesheet
from openpyxl.worksheet._read_only import ReadOnlyWorksheet
from openpyxl.xml.constants import (
    ARC_APP,
    ARC_CONTENT_TYPES,
    ARC_CORE,
    ARC_CUSTOM,
    ARC_ROOT_RELS,
    ARC_STYLE,
    ARC_THEME,
)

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
# Parts openpyxl builds whole in memory, also in read-only mode (SECURITY_BASELINE §8). The web
# container has 512 MB: the shared strings are bounded in bytes and in entries, every other part
# parsed whole (stylesheet, workbook, relationships, properties) in bytes.
MAX_SHARED_STRINGS_BYTES: Final = 40 * 1024 * 1024
MAX_SHARED_STRINGS: Final = 1_000_000
MAX_PART_BYTES: Final = 5 * 1024 * 1024
# Element budgets (SECURITY_BASELINE §8): what openpyxl's iterparse holds at one time. Excel
# writes at most 16 384 columns, a few elements per cell; a shared string has a few runs.
MAX_ELEMENTS_PER_ROW: Final = 100_000
MAX_ELEMENTS_OUTSIDE_ROWS: Final = 100_000  # sheet settings, merged cells, links, ...
MAX_ELEMENTS_PER_STRING: Final = 10_000
MAX_ELEMENTS_OUTSIDE_STRINGS: Final = 10_000
# Parts openpyxl reads whole by a fixed name, whatever other role a member also has.
READ_WHOLE_BY_NAME: Final = frozenset(
    {ARC_CONTENT_TYPES, ARC_ROOT_RELS, ARC_CORE, ARC_APP, ARC_CUSTOM, ARC_STYLE, ARC_THEME}
)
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


def _is_macro_type(value: str) -> bool:
    lowered = value.lower()
    return "macroenabled" in lowered or "vbaproject" in lowered


def _check_content_types(archive: zipfile.ZipFile) -> None:
    """Macros are refused wherever the manifest names them: in any attribute and in any element
    text (openpyxl also takes a content type from a child element of ``Override``). The types as
    openpyxl parsed them are checked again in ``_load_book``."""
    root = _parse(archive, "[Content_Types].xml", MAX_MANIFEST_BYTES)
    for element in root.iter():
        if any(_is_macro_type(v) for v in [*element.attrib.values(), element.text or ""]):
            raise AppError(ErrorCode.MACROS_NOT_ALLOWED)


def _check_part_size(archive: zipfile.ZipFile, part: str, limit: int) -> None:
    if part in archive.namelist() and archive.getinfo(part).file_size > limit:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)


def _load_book(data: bytes, archive: zipfile.ZipFile) -> Any:
    """openpyxl's own load (``ExcelReader.read`` of the pinned 3.1.5), step by step, with the
    limits checked before each step that builds objects in memory. Every decision (which
    manifest entry, which workbook, which sheets, which parts) is openpyxl's; only the checks
    are added. What openpyxl 3.1.5 holds in memory, and the check before it:
    - ``read_strings``: every element outside ``si`` and the whole of each ``si`` until it ends
      (its ``iterparse`` clears only ``si``): bytes, entries and an element budget per ``si``
      and outside them;
    - stylesheet, properties, theme, chartsheets, drawings, images: read whole: bytes, for
      every member that may be read whole in any role, whatever its name;
    - a worksheet: on opening, the elements before ``sheetData`` (``parse_dimensions``); when
      read, each row until it ends: physical rows, an element budget per row and outside rows,
      checked before the sheets are opened.
    """
    # openpyxl's reader internals are untyped in its stubs: used through Any, pinned by version.
    excel: Any = openpyxl_excel
    rels_path_of: Any = openpyxl_relationship.get_rels_path
    reader: Any = excel.ExcelReader(
        io.BytesIO(data), read_only=True, keep_vba=False, data_only=True, keep_links=False
    )
    reader.read_manifest()
    for entry in [*reader.package.Default, *reader.package.Override]:
        if _is_macro_type(entry.ContentType or ""):
            raise AppError(ErrorCode.MACROS_NOT_ALLOWED)
    members = set(archive.namelist())
    strings = reader.package.find(excel.SHARED_STRINGS)
    strings_path = strings.PartName[1:] if strings is not None else None
    if strings_path is not None and strings_path in members:
        _check_part_size(archive, strings_path, MAX_SHARED_STRINGS_BYTES)
        _check_xml_budget(
            archive,
            strings_path,
            "si",
            MAX_SHARED_STRINGS,
            MAX_ELEMENTS_PER_STRING,
            MAX_ELEMENTS_OUTSIDE_STRINGS,
        )
    book_part = excel._find_workbook_part(reader.package).PartName[1:]
    book_rels = rels_path_of(book_part)
    _check_part_size(archive, book_part, MAX_PART_BYTES)
    _check_part_size(archive, book_rels, MAX_PART_BYTES)
    reader.read_strings()
    reader.read_workbook()
    declared = list(reader.parser.find_sheets())
    if len(declared) > MAX_SHEETS:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
    worksheets = [rel.target for _sheet, rel in declared if "chartsheet" not in rel.Type]
    # A member gets the strictest limit of all its roles. Only a member that is nothing but a
    # worksheet is streamed; only the shared strings (and nothing else) may reach their own
    # limit; anything read whole in any role (the parts openpyxl reads by fixed name, the
    # workbook, every relationship file, every other member) is bounded at MAX_PART_BYTES.
    read_whole = {*READ_WHOLE_BY_NAME, book_part, book_rels}
    for name in members:
        if name in read_whole or name.endswith(".rels"):
            limit = MAX_PART_BYTES
        elif name == strings_path:
            limit = MAX_SHARED_STRINGS_BYTES
        elif name in worksheets:
            continue
        else:
            limit = MAX_PART_BYTES
        _check_part_size(archive, name, limit)
    physical = 0
    for target in worksheets:  # once per declaration: openpyxl reads it once per sheet
        if target not in members:
            continue
        physical += _check_xml_budget(
            archive,
            target,
            "row",
            MAX_ROWS - physical,
            MAX_ELEMENTS_PER_ROW,
            MAX_ELEMENTS_OUTSIDE_ROWS,
        )
    reader.read_properties()
    reader.read_custom()
    reader.read_theme()
    apply_stylesheet(reader.archive, reader.wb)
    reader.read_worksheets()
    reader.parser.assign_names()
    return reader.wb


def _check_sheets_and_rows(data: bytes, archive: zipfile.ZipFile) -> None:
    """Sheets and rows as the importers' reader sees them (see the module docstring)."""
    book: Any = None
    try:
        book = _load_book(data, archive)
        sheets = [s for s in book.worksheets if isinstance(s, ReadOnlyWorksheet)]
        if not sheets:
            raise AppError(ErrorCode.NOT_A_WORKBOOK)
        read = 0
        for sheet in sheets:
            read += _rows_read(sheet, MAX_ROWS - read)
    except AppError:
        raise
    except DefusedXmlException as exc:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS) from exc
    except Exception as exc:  # any reader failure: not a workbook that can be read
        raise AppError(ErrorCode.NOT_A_WORKBOOK) from exc
    finally:
        if book is not None:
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


class _XmlBudget(ContentHandler):
    """SAX events only, no tree: counts the ``unit`` elements (rows, shared strings), the
    elements inside one unit (held together until the unit ends) and the elements outside any
    unit (never released by openpyxl's ``iterparse``). Any count past its budget refuses."""

    def __init__(self, unit: str, units: int, inside: int, outside: int) -> None:
        super().__init__()
        self.unit = unit
        self.max_units = units
        self.max_inside = inside
        self.max_outside = outside
        self.units = 0
        self.depth = 0  # > 0 while inside a unit
        self.inside = 0
        self.outside = 0

    def startElement(self, name: str, attrs: Any) -> None:  # the SAX API
        if self.depth:
            self.depth += 1
            self.inside += 1
            if self.inside > self.max_inside:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
        elif name.rsplit(":", 1)[-1] == self.unit:
            self.units += 1
            if self.units > self.max_units:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
            self.depth = 1
            self.inside = 0
        else:
            self.outside += 1
            if self.outside > self.max_outside:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)

    def endElement(self, name: str) -> None:  # the SAX API
        if self.depth:
            self.depth -= 1


def _check_xml_budget(
    archive: zipfile.ZipFile, part: str, unit: str, units: int, inside: int, outside: int
) -> int:
    """Check one part against its element budget (see ``_XmlBudget``); the number of units."""
    budget = _XmlBudget(unit, units, inside, outside)
    with archive.open(part) as handle:
        try:
            SafeSax.parse(handle, budget)
        except DefusedXmlException as exc:
            raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS) from exc
        except (SAXException, LookupError, ValueError) as exc:
            raise AppError(ErrorCode.NOT_A_WORKBOOK) from exc
    return budget.units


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
