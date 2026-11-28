"""Safe uploads and exports (SECURITY_BASELINE §8, S08, S09).

Uploads: an .xlsx is a ZIP archive, so the container is checked before any parser touches it
(ported from the intake of kts-logistics-auditor): size, ZIP signature, entry count, declared
unpacked size and compression ratio (zip bomb), workbook part present, no macros (the whole
content-type manifest is parsed), at most 20 sheets and 200 000 rows (SECURITY_BASELINE §8).
XML is parsed with defusedxml (no entity expansion, no external entities); parts are size-bounded.

Exports: every text cell that a spreadsheet would read as a formula is written as text.
"""

import io
import posixpath
import re
import zipfile
from collections.abc import Iterable, Sequence
from typing import Any, Final
from xml.etree.ElementTree import Element, ParseError

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as SafeElementTree
from openpyxl import Workbook
from openpyxl.xml.constants import XLSM, XLSX, XLTM, XLTX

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
RELATIONSHIPS_NS: Final = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WORKBOOK_RELS: Final = "xl/_rels/workbook.xml.rels"
# Workbook content types, the ones openpyxl looks for (openpyxl.xml.constants XLSX ... XLTM).
WORKBOOK_TYPES: Final = frozenset({XLSX, XLTX, XLSM, XLTM})
DIMENSION_LAST_ROW: Final = re.compile(r"[A-Za-z]*\$?(\d+)$")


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
            sheets = _sheet_parts(archive)
            if len(sheets) > MAX_SHEETS:
                raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
            rows = 0
            for part in sheets:
                rows += _count_rows(archive, part, MAX_ROWS - rows)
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
    """Every declared content type is read from the parsed manifest (any encoding).

    openpyxl finds the workbook by content type in this manifest (an ``Override`` of a workbook
    type, else ``/xl/workbook.xml``), the checks below find it through ``_rels/.rels``: both must
    name ``xl/workbook.xml``, so the checked workbook is the one the importer opens.
    """
    root = _parse(archive, "[Content_Types].xml", MAX_MANIFEST_BYTES)
    for element in root.iter():
        content_type = element.attrib.get("ContentType", "")
        if "macroenabled" in content_type.lower() or "vbaproject" in content_type.lower():
            raise AppError(ErrorCode.MACROS_NOT_ALLOWED)
        if (
            _local(element.tag) == "Override"
            and content_type in WORKBOOK_TYPES
            and element.attrib.get("PartName") != "/xl/workbook.xml"
        ):
            raise AppError(ErrorCode.NOT_A_WORKBOOK)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _relationships(
    archive: zipfile.ZipFile, rels_part: str, base: str
) -> list[tuple[str, str, str]]:
    """(id, type, part) of each relationship, the part resolved the way a reader resolves it
    (OPC): relative to ``base``, or from the package root for a target starting with ``/``.
    An external target resolves to "" (never a part of this workbook); a target outside the
    package is refused."""
    if rels_part not in archive.namelist():
        raise AppError(ErrorCode.NOT_A_WORKBOOK)
    found: list[tuple[str, str, str]] = []
    for element in _parse(archive, rels_part, MAX_MANIFEST_BYTES).iter():
        if _local(element.tag) != "Relationship":
            continue
        rel_id = element.attrib.get("Id", "")
        rel_type = element.attrib.get("Type", "")
        target = element.attrib.get("Target", "")
        if element.attrib.get("TargetMode", "Internal") != "Internal":
            found.append((rel_id, rel_type, ""))
            continue
        path = target.lstrip("/") if target.startswith("/") else posixpath.join(base, target)
        part = posixpath.normpath(path)
        if part.startswith("../") or part in {"..", "."}:
            raise AppError(ErrorCode.NOT_A_WORKBOOK)
        found.append((rel_id, rel_type, part))
    return found


def _sheet_parts(archive: zipfile.ZipFile) -> list[str]:
    """The parts the importer reads: the workbook named by the package relationships, then each
    declared sheet through the workbook's relationships (not by file name). Any other part under
    ``xl/worksheets/`` is counted as well, so nothing that could be read escapes the limit."""
    package = _relationships(archive, "_rels/.rels", "")
    main = [part for _id, kind, part in package if kind.endswith("/officeDocument")]
    if main != ["xl/workbook.xml"]:
        raise AppError(ErrorCode.NOT_A_WORKBOOK)
    root = _parse(archive, "xl/workbook.xml", MAX_MANIFEST_BYTES)
    declared = [el for el in root.iter() if _local(el.tag) == "sheet"]
    if len(declared) > MAX_SHEETS:
        raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
    links = {rel_id: part for rel_id, _kind, part in _relationships(archive, WORKBOOK_RELS, "xl")}
    names = set(archive.namelist())
    parts: list[str] = []
    for sheet in declared:
        rel_id = sheet.attrib.get(f"{{{RELATIONSHIPS_NS}}}id")
        part = links.get(rel_id or "")
        if not part or part not in names:
            raise AppError(ErrorCode.NOT_A_WORKBOOK)
        if part in parts:
            # openpyxl makes a sheet of every declaration: one part behind two sheets would be
            # read twice but counted once.
            raise AppError(ErrorCode.ARCHIVE_SUSPICIOUS)
        parts.append(part)
    orphans = {n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml")}
    return parts + sorted(orphans - set(parts))


def _count_rows(archive: zipfile.ZipFile, part: str, remaining: int) -> int:
    """Rows the importer gets from one sheet, streamed; stops as soon as the workbook would
    exceed the limit.

    openpyxl in read-only mode fills gaps: it yields every row up to the highest row number
    (``r``) and up to the bottom of the declared ``dimension``. So the count is the larger of
    the highest row number (``r``, or the next number when absent, as openpyxl numbers them) and
    the dimension's last row, not the number of ``row`` elements.
    """
    rows = 0
    last = 0
    with archive.open(part) as handle:
        try:
            for _event, element in SafeElementTree.iterparse(handle, events=("end",)):
                tag = _local(element.tag)
                if tag == "row":
                    number = element.attrib.get("r", "")
                    last = int(number) if number.isdigit() else last + 1
                    rows = max(rows, last)
                elif tag == "dimension":
                    found = DIMENSION_LAST_ROW.search(element.attrib.get("ref", ""))
                    if found:
                        rows = max(rows, int(found.group(1)))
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
