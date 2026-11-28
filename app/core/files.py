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
sheets before the stylesheet and the sheets are read. A member in several roles gets the
strictest limit of them all, known and checked before the shared strings are read.

Exports: every text cell that a spreadsheet would read as a formula is written as text.
"""

import io
import warnings
import zipfile
from collections.abc import Iterable, Sequence
from typing import Any, Final
from xml.etree.ElementTree import Element, ParseError
from xml.sax import SAXException
from xml.sax.handler import ContentHandler, feature_namespaces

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
    SHEET_MAIN_NS,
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
# openpyxl's get_dependents builds a full path for every relationship of a .rels file, joined to
# the folder of its source part: the cost is relationships x name length, so both are bounded
# (Excel keeps a whole path within 218 characters).
MAX_NAME_CHARS: Final = 255
MAX_ELEMENTS_PER_RELS: Final = 10_000
# Parts openpyxl reads whole by a fixed name, whatever other role a member also has.
READ_WHOLE_BY_NAME: Final = frozenset(
    {ARC_CONTENT_TYPES, ARC_ROOT_RELS, ARC_CORE, ARC_APP, ARC_CUSTOM, ARC_STYLE, ARC_THEME}
)
FORMULA_PREFIXES: Final = ("=", "+", "-", "@", "\t", "\r")
DATA_VALIDATION_WARNING: Final = "Data Validation extension is not supported"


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
                if len(entry.filename) > MAX_NAME_CHARS:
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

    One order differs from ``ExcelReader.read``: the workbook is read before the shared strings.
    The two steps are independent (the strings are only handed to the sheets later), and this
    way every role of every member is known before anything but the manifest, the relationship
    files and the workbook part is read; those three are bounded first.
    """
    # openpyxl's reader internals are untyped in its stubs: used through Any, pinned by version.
    excel: Any = openpyxl_excel
    reader: Any = excel.ExcelReader(
        io.BytesIO(data), read_only=True, keep_vba=False, data_only=True, keep_links=False
    )
    reader.read_manifest()
    for entry in [*reader.package.Default, *reader.package.Override]:
        if _is_macro_type(entry.ContentType or ""):
            raise AppError(ErrorCode.MACROS_NOT_ALLOWED)
    members = set(archive.namelist())
    # Every relationship file is read whole wherever openpyxl uses it, and resolved into one full
    # path per relationship (``get_dependents``): bytes and relationships, before any is read.
    for name in members:
        if name.endswith(".rels"):
            _check_part_size(archive, name, MAX_PART_BYTES)
            _check_xml_budget(archive, name, None, 0, 0, MAX_ELEMENTS_PER_RELS)
    book_part = excel._find_workbook_part(reader.package).PartName[1:]
    _check_part_size(archive, book_part, MAX_PART_BYTES)
    reader.read_workbook()
    declared = list(reader.parser.find_sheets())
    if len(declared) > MAX_SHEETS:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
    worksheets = [rel.target for _sheet, rel in declared if "chartsheet" not in rel.Type]
    chartsheets = [
        rel.target for _sheet, rel in declared if "chartsheet" in rel.Type and rel.target in members
    ]
    strings = reader.package.find(excel.SHARED_STRINGS)
    strings_path = strings.PartName[1:] if strings is not None else None
    # A member gets the strictest limit of all its roles. Only a member that is nothing but a
    # worksheet is streamed; only the shared strings (and nothing else) may reach their own
    # limit; anything read whole in any role (the parts openpyxl reads by fixed name, the
    # workbook, every relationship file, every chartsheet and part it reaches, every other
    # member) is bounded at MAX_PART_BYTES. All before the shared strings are read.
    read_whole = {
        *READ_WHOLE_BY_NAME,
        book_part,
        *_chartsheet_parts(reader.archive, members, chartsheets),
    }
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
    if strings_path is not None and strings_path in members:
        _check_xml_budget(
            archive,
            strings_path,
            "si",
            MAX_SHARED_STRINGS,
            MAX_ELEMENTS_PER_STRING,
            MAX_ELEMENTS_OUTSIDE_STRINGS,
        )
    reader.read_strings()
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


def _chartsheet_parts(
    archive: zipfile.ZipFile, members: set[str], chartsheets: Iterable[str]
) -> set[str]:
    """The members openpyxl may read whole for the chartsheets (``read_chartsheet``,
    ``find_images``, ``get_rel``): each chartsheet and every member its relationships reach,
    followed through the relationships of each part reached (drawings, their charts and images,
    the charts' own parts). Paths are resolved by openpyxl's ``get_dependents``, as openpyxl
    resolves them. Following every relationship, not only the types openpyxl reads, can only add
    members to the strict limit. The relationship files are bounded before this runs."""
    rels_path_of: Any = openpyxl_relationship.get_rels_path
    dependents_of: Any = openpyxl_relationship.get_dependents
    # A member is marked found when it is queued: the queue and the result hold each member at
    # most once, and only one resolved relationship file is in memory at a time.
    found = set(chartsheets)
    pending = list(found)
    while pending:
        rels = rels_path_of(pending.pop())
        if rels not in members:
            continue
        for rel in dependents_of(archive, rels):
            if rel.target in members and rel.target not in found:
                found.add(rel.target)
                pending.append(rel.target)
    return found


def _check_sheets_and_rows(data: bytes, archive: zipfile.ZipFile) -> None:
    """Sheets and rows as the importers' reader sees them (see the module docstring)."""
    try:
        with warnings.catch_warnings():
            # Real order sheets carry an Excel 2010 data-validation list, which openpyxl reports
            # it drops; it restricts typing in Excel and changes no stored value.
            warnings.filterwarnings("ignore", message=DATA_VALIDATION_WARNING, category=UserWarning)
            _read_book(data, archive)
    except AppError:
        raise
    except DefusedXmlException as exc:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS) from exc
    except Exception as exc:  # any reader failure: not a workbook that can be read
        raise AppError(ErrorCode.NOT_A_WORKBOOK) from exc


def _read_book(data: bytes, archive: zipfile.ZipFile) -> None:
    book: Any = None
    try:
        book = _load_book(data, archive)
        sheets = [s for s in book.worksheets if isinstance(s, ReadOnlyWorksheet)]
        if not sheets:
            raise AppError(ErrorCode.NOT_A_WORKBOOK)
        read = 0
        for sheet in sheets:
            read += _rows_read(sheet, MAX_ROWS - read)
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
    unit (never released by openpyxl's ``iterparse``). Any count past its budget refuses.

    A unit is matched as openpyxl matches it (``read_string_table``, ``WorkSheetParser.parse``):
    by its full name in the SpreadsheetML namespace, at any depth. An element of the same local
    name in another namespace is not released, so it counts as any other element; a unit inside
    a unit is taken by openpyxl as one more string or row, so it counts as one more unit, and
    its elements stay in the outer unit's budget until the outer unit ends. Without a unit
    (``None``), every element counts outside."""

    def __init__(self, unit: str | None, units: int, inside: int, outside: int) -> None:
        super().__init__()
        self.unit = (SHEET_MAIN_NS, unit) if unit is not None else None
        self.max_units = units
        self.max_inside = inside
        self.max_outside = outside
        self.units = 0
        self.depth = 0  # > 0 while inside a unit
        self.inside = 0
        self.outside = 0

    def startElementNS(self, name: tuple[str | None, str], qname: Any, attrs: Any) -> None:
        is_unit = name == self.unit
        if self.depth:
            self.depth += 1
            self.inside += 1
            if self.inside > self.max_inside:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
        elif is_unit:
            self.depth = 1
            self.inside = 0
        else:
            self.outside += 1
            if self.outside > self.max_outside:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
        if is_unit:
            self.units += 1
            if self.units > self.max_units:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)

    def endElementNS(self, name: tuple[str | None, str], qname: Any) -> None:
        if self.depth:
            self.depth -= 1


def _check_xml_budget(
    archive: zipfile.ZipFile, part: str, unit: str | None, units: int, inside: int, outside: int
) -> int:
    """Check one part against its element budget (see ``_XmlBudget``); the number of units."""
    budget = _XmlBudget(unit, units, inside, outside)
    parser = SafeSax.make_parser()  # entities and external references forbidden
    parser.setFeature(feature_namespaces, True)
    parser.setContentHandler(budget)
    with archive.open(part) as handle:
        try:
            parser.parse(handle)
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
