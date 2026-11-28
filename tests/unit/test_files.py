"""Upload checks and formula-safe exports (S08, S09; SECURITY_BASELINE §8)."""

import io
import time
import tracemalloc
import zipfile
from typing import Any

import openpyxl
import openpyxl.reader.excel
import pytest
from openpyxl import Workbook, load_workbook
from openpyxl.packaging import relationship as openpyxl_relationship
from openpyxl.reader.strings import read_string_table
from openpyxl.styles import Font
from openpyxl.worksheet._reader import WorkSheetParser

from app.core import files
from app.core.errors import AppError, ErrorCode
from app.core.files import check_xlsx_upload, safe_cell, xlsx_bytes


def workbook_bytes() -> bytes:
    buffer = io.BytesIO()
    Workbook().save(buffer)
    return buffer.getvalue()


def zip_with(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def code_of(name: str, data: bytes, **kwargs: int) -> ErrorCode:
    with pytest.raises(AppError) as caught:
        check_xlsx_upload(name, data, **kwargs)
    code = caught.value.code
    assert isinstance(code, ErrorCode)  # the platform's check raises platform codes
    return code


def test_a_real_workbook_passes() -> None:
    check_xlsx_upload("report.xlsx", workbook_bytes())


def test_too_large_file_is_refused() -> None:
    assert code_of("big.xlsx", workbook_bytes(), max_bytes=100) is ErrorCode.FILE_TOO_LARGE


def test_renamed_non_zip_is_refused() -> None:
    assert code_of("fake.xlsx", b"%PDF-1.7 not a workbook") is ErrorCode.NOT_A_WORKBOOK


def test_wrong_extension_is_refused() -> None:
    assert code_of("macro.xlsm", workbook_bytes()) is ErrorCode.NOT_A_WORKBOOK


def test_workbook_with_macros_is_refused() -> None:
    data = zip_with(
        {
            "xl/workbook.xml": b"<workbook/>",
            "xl/vbaProject.bin": b"\x00" * 10,
            "[Content_Types].xml": b"<Types/>",
        }
    )
    assert code_of("renamed.xlsx", data) is ErrorCode.MACROS_NOT_ALLOWED


MACRO_MANIFEST = (
    '<?xml version="1.0" encoding="{encoding}"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Override PartName="/xl/workbook.xml" '
    'ContentType="application/vnd.ms-excel.sheet.macroEnabled.main+xml"/></Types>'
)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_macro_content_type_is_refused_in_any_encoding(encoding: str) -> None:
    manifest = MACRO_MANIFEST.format(encoding=encoding).encode(encoding)
    data = zip_with({"xl/workbook.xml": b"<workbook/>", "[Content_Types].xml": manifest})
    assert code_of("renamed.xlsx", data) is ErrorCode.MACROS_NOT_ALLOWED


def test_macro_declared_after_the_first_megabyte_is_found() -> None:
    padding = "<!-- " + "x" * (1024 * 1024 + 10) + " -->"
    manifest = MACRO_MANIFEST.format(encoding="utf-8").replace("<Types ", padding + "<Types ")
    stored = io.BytesIO()
    with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("xl/workbook.xml", b"<workbook/>")
        archive.writestr("[Content_Types].xml", manifest.encode())
    assert code_of("renamed.xlsx", stored.getvalue()) is ErrorCode.MACROS_NOT_ALLOWED


def test_entity_expansion_in_a_manifest_is_refused() -> None:
    bomb = (
        b'<?xml version="1.0"?><!DOCTYPE t [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        b"<Types>&b;</Types>"
    )
    data = zip_with({"xl/workbook.xml": b"<workbook/>", "[Content_Types].xml": bomb})
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def workbook_with_sheets(count: int) -> bytes:
    book = Workbook()
    for index in range(1, count):
        book.create_sheet(f"S{index}")
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_twenty_sheets_pass_and_twenty_one_are_refused() -> None:
    check_xlsx_upload("ok.xlsx", workbook_with_sheets(20))
    assert code_of("many.xlsx", workbook_with_sheets(21)) is ErrorCode.ARCHIVE_SUSPICIOUS


REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE_RELS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    f'<Relationship Id="rId1" Type="{REL}/officeDocument" Target="xl/workbook.xml"/>'
    "</Relationships>"
)


def sheet_rows(count: int) -> bytes:
    rows = "".join(f'<row r="{n}"/>' for n in range(1, count + 1))
    return (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{rows}</sheetData></worksheet>"
    ).encode()


CT = "http://schemas.openxmlformats.org/package/2006/content-types"
SHEET_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
BOOK_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"
# A manifest openpyxl accepts: the workbook declared by content type, as Excel writes it.
MANIFEST = (
    f'<Types xmlns="{CT}">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    f'<Override PartName="/xl/workbook.xml" ContentType="{BOOK_TYPE}"/>'
    f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{SHEET_TYPE}"/>'
    "</Types>"
).encode()


def package(
    sheet_target: str,
    parts: dict[str, bytes],
    *,
    manifest: bytes = MANIFEST,
    package_rels: str = PACKAGE_RELS,
    sheets: int = 1,
) -> bytes:
    """A minimal workbook whose ``sheets`` sheets all reach ``sheet_target`` through their own
    relationships (one sheet: an ordinary workbook)."""
    declared = "".join(
        f'<sheet name="S{n}" sheetId="{n}" r:id="rId{n}"/>' for n in range(1, sheets + 1)
    )
    links = "".join(
        f'<Relationship Id="rId{n}" Type="{REL}/worksheet" Target="{sheet_target}"/>'
        for n in range(1, sheets + 1)
    )
    stored = io.BytesIO()
    with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as archive:  # no ratio check involved
        archive.writestr("[Content_Types].xml", manifest)
        archive.writestr("_rels/.rels", package_rels)
        archive.writestr(
            "xl/workbook.xml", f'<workbook xmlns:r="{REL}"><sheets>{declared}</sheets></workbook>'
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{links}</Relationships>",
        )
        for name, data in parts.items():
            archive.writestr(name, data)
    return stored.getvalue()


def test_more_than_200000_rows_are_refused() -> None:
    data = package("worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet_rows(200_001)})
    assert code_of("rows.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_200000_rows_pass() -> None:
    check_xlsx_upload(
        "rows.xlsx",
        package("worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet_rows(200_000)}),
    )


def sparse_sheet(rows: str, dimension: str | None = None) -> bytes:
    head = f'<dimension ref="{dimension}"/>' if dimension else ""
    return (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{head}<sheetData>{rows}</sheetData></worksheet>"
    ).encode()


def rows_read_by_openpyxl(data: bytes) -> int:
    """What an importer can get from openpyxl in read-only mode: the rows ``iter_rows`` yields,
    or ``max_row`` for a reader that walks the sheet by its reported size."""
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheet = book.worksheets[0]
        yielded = sum(1 for _ in sheet.iter_rows(values_only=True))
        return max(yielded, sheet.max_row or 0)
    finally:
        book.close()


@pytest.mark.parametrize(
    ("sheet", "read"),
    [
        # One row element numbered 10: openpyxl yields rows 1-9 as empty rows too.
        (sparse_sheet('<row r="10"><c r="A10"><v>1</v></c></row>'), 10),
        # A declared bottom below the last row: openpyxl reports it as the sheet's max_row.
        (sparse_sheet('<row r="1"><c r="A1"><v>1</v></c></row>', "A1:A12"), 12),
    ],
)
def test_the_importer_reads_gaps_and_the_declared_range(sheet: bytes, read: int) -> None:
    # The premise of the row limit, checked against openpyxl itself, not the validator.
    data = package("worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet})
    assert rows_read_by_openpyxl(data) == read


@pytest.mark.parametrize(
    "sheet",
    [
        sparse_sheet('<row r="200001"><c r="A200001"><v>1</v></c></row>'),
        sparse_sheet('<row r="1"><c r="A1"><v>1</v></c></row>', "A1:C200001"),
    ],
)
def test_rows_the_importer_would_fill_in_count_against_the_limit(sheet: bytes) -> None:
    data = package("worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet})
    assert code_of("sparse.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_a_sparse_sheet_ending_at_the_limit_passes() -> None:
    sheet = sparse_sheet('<row r="200000"><c r="A200000"><v>1</v></c></row>', "A1:A200000")
    check_xlsx_upload(
        "ok.xlsx", package("worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet})
    )


def test_two_sheets_on_one_part_are_refused() -> None:
    # openpyxl would read the part once per sheet: 2 x 100 001 rows > 200 000.
    data = package(
        "worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet_rows(100_001)}, sheets=2
    )
    assert code_of("twice.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def two_workbooks(manifest: bytes) -> bytes:
    """A benign xl/workbook.xml (one row) next to xl/other.xml, whose sheet has 200 001 rows.
    Which one openpyxl opens depends on the manifest."""
    sheet_link = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="{REL}/worksheet" Target="{{target}}"/></Relationships>'
    )
    book = (
        f'<workbook xmlns:r="{REL}"><sheets>'
        '<sheet name="A" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    stored = io.BytesIO()
    with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("[Content_Types].xml", manifest)
        archive.writestr("_rels/.rels", PACKAGE_RELS)
        archive.writestr("xl/workbook.xml", book)
        archive.writestr(
            "xl/_rels/workbook.xml.rels", sheet_link.format(target="worksheets/sheet1.xml")
        )
        archive.writestr("xl/worksheets/sheet1.xml", sheet_rows(1))
        archive.writestr("xl/other.xml", book)
        archive.writestr("xl/_rels/other.xml.rels", sheet_link.format(target="worksheets/big.xml"))
        archive.writestr("xl/worksheets/big.xml", sheet_rows(200_001))
    return stored.getvalue()


OTHER_BY_ATTRIBUTE = MANIFEST.replace(b'PartName="/xl/workbook.xml"', b'PartName="/xl/other.xml"')
# The same declaration spelled with child elements, which openpyxl's reader also accepts.
OTHER_BY_CHILD = MANIFEST.replace(
    f'<Override PartName="/xl/workbook.xml" ContentType="{BOOK_TYPE}"/>'.encode(),
    f'<Override PartName="/xl/workbook.xml" ContentType="{BOOK_TYPE}">'
    "<PartName>/xl/other.xml</PartName></Override>".encode(),
)


@pytest.mark.parametrize("manifest", [OTHER_BY_ATTRIBUTE, OTHER_BY_CHILD])
def test_the_limits_apply_to_the_workbook_the_reader_opens(manifest: bytes) -> None:
    # Whatever workbook openpyxl picks from the manifest, its sheets are the ones counted.
    check_xlsx_upload("ok.xlsx", two_workbooks(MANIFEST))  # the control opens the benign one
    assert code_of("x.xlsx", two_workbooks(manifest)) is ErrorCode.ARCHIVE_SUSPICIOUS


@pytest.mark.parametrize("target", ["data/hidden.xml", "/xl/data/hidden.xml"])
def test_rows_of_a_sheet_outside_the_worksheets_folder_are_counted(target: str) -> None:
    # The sheet is found through the workbook relationships, not by its file name.
    data = package(target, {"xl/data/hidden.xml": sheet_rows(200_001)})
    assert code_of("rows.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


@pytest.mark.parametrize("target", ["../../outside.xml", "worksheets/missing.xml"])
def test_a_sheet_link_outside_the_package_or_to_nothing_is_refused(target: str) -> None:
    data = package(target, {"xl/worksheets/sheet1.xml": sheet_rows(1)})
    with pytest.raises(AppError) as caught:
        check_xlsx_upload("x.xlsx", data)
    assert caught.value.code is ErrorCode.NOT_A_WORKBOOK
    assert not isinstance(caught.value.__cause__, zipfile.BadZipFile)


def test_a_workbook_without_a_readable_sheet_is_refused() -> None:
    data = package("worksheets/missing.xml", {"xl/worksheets/sheet1.xml": sheet_rows(1)})
    assert code_of("x.xlsx", data) is ErrorCode.NOT_A_WORKBOOK


@pytest.mark.parametrize("number", [" 200001", "+200001", "200001 "])
def test_a_row_number_in_a_form_the_reader_accepts_counts(number: str) -> None:
    sheet = sparse_sheet(f'<row r="{number}"><c><v>1</v></c></row>')
    data = package("worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet})
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_repeated_row_numbers_still_count_as_physical_rows() -> None:
    rows = '<row r="1"/>' * 200_001
    sheet = sparse_sheet(rows)
    data = package("worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet})
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_an_absolute_sheet_target_is_counted_on_the_member_the_reader_opens() -> None:
    # openpyxl only strips the leading "/", without normalising: the literal member is read.
    data = package(
        "/xl/x/../hidden.xml",
        {"xl/x/../hidden.xml": sheet_rows(200_001), "xl/hidden.xml": sheet_rows(1)},
    )
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_a_long_malformed_dimension_is_checked_quickly() -> None:
    sheet = sparse_sheet('<row r="1"><c r="A1"><v>1</v></c></row>', "A" * 200_000 + "!")
    data = package("worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet})
    started = time.monotonic()
    with pytest.raises(AppError):
        check_xlsx_upload("x.xlsx", data)
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("part", ["[Content_Types].xml", "xl/worksheets/sheet1.xml"])
def test_an_unknown_xml_encoding_is_a_file_error(part: str) -> None:
    odd = b'<?xml version="1.0" encoding="x-no-such-encoding"?><Types/>'
    parts = {"xl/worksheets/sheet1.xml": sheet_rows(1)}
    if part == "[Content_Types].xml":
        data = package("worksheets/sheet1.xml", parts, manifest=odd)
    else:
        data = package("worksheets/sheet1.xml", {part: odd})
    assert code_of("x.xlsx", data) is ErrorCode.NOT_A_WORKBOOK


def test_zip_bomb_is_refused() -> None:
    data = zip_with({"xl/workbook.xml": b"<workbook/>", "xl/bomb.xml": b"0" * (5 * 1024 * 1024)})
    assert code_of("bomb.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_workbook_without_content_types_is_refused() -> None:
    assert (
        code_of("x.xlsx", zip_with({"xl/workbook.xml": b"<workbook/>"})) is ErrorCode.NOT_A_WORKBOOK
    )


def test_zip_without_a_workbook_is_refused() -> None:
    assert code_of("other.xlsx", zip_with({"readme.txt": b"hello"})) is ErrorCode.NOT_A_WORKBOOK


@pytest.mark.parametrize("value", ['=HYPERLINK("http://evil")', "+1+1", "-2", "@SUM(A1)", "\tx"])
def test_formula_like_text_is_written_as_text(value: str) -> None:
    assert safe_cell(value) == "'" + value


def test_export_has_no_formulas() -> None:
    data = xlsx_bytes(["a"], [['=HYPERLINK("http://evil")'], [5]], "sheet")
    sheet = load_workbook(io.BytesIO(data)).active
    assert sheet is not None
    assert sheet["A2"].data_type == "s"
    assert sheet["A2"].value == '\'=HYPERLINK("http://evil")'
    assert sheet["A3"].value == 5


# --- verification cycle 4: what openpyxl loads whole is bounded before it is loaded


def styled_workbook(sheets: int = 1) -> bytes:
    """A real workbook with shared strings and a stylesheet, as Excel-like tools write it."""
    book = Workbook()
    first = book.active
    assert first is not None
    first["A1"] = "text"
    first["A1"].font = Font(bold=True)
    first["A2"] = 5
    for index in range(1, sheets):
        book.create_sheet(f"S{index}")["A1"] = f"sheet {index}"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_the_stepwise_load_reads_what_load_workbook_reads() -> None:
    data = styled_workbook(3)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        ours = files._load_book(data, archive)
    theirs = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
    try:
        assert ours.sheetnames == theirs.sheetnames
        for name in theirs.sheetnames:
            assert list(ours[name].values) == list(theirs[name].values)
    finally:
        ours.close()
        theirs.close()


def test_the_stepwise_load_follows_the_pinned_openpyxl() -> None:
    # _load_book repeats ExcelReader.read of this version; a new version must be re-checked.
    assert openpyxl.__version__ == "3.1.5"


def test_a_macro_type_given_as_a_child_element_is_refused() -> None:
    macro = "application/vnd.ms-excel.sheet.macroEnabled.main+xml"
    manifest = MANIFEST.replace(
        f'<Override PartName="/xl/workbook.xml" ContentType="{BOOK_TYPE}"/>'.encode(),
        f'<Override PartName="/xl/workbook.xml" ContentType="{BOOK_TYPE}">'
        f"<ContentType>{macro}</ContentType></Override>".encode(),
    )
    data = package(
        "worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet_rows(1)}, manifest=manifest
    )
    assert code_of("x.xlsx", data) is ErrorCode.MACROS_NOT_ALLOWED


def no_stylesheet(*_args: object) -> None:
    raise AssertionError("the stylesheet was loaded before the limits were checked")


STRINGS_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"
STYLES_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"


def with_strings_and_styles() -> bytes:
    """One sheet whose cell refers to a shared string, plus a stylesheet."""
    manifest = MANIFEST.replace(
        b"</Types>",
        f'<Override PartName="/xl/sharedStrings.xml" ContentType="{STRINGS_TYPE}"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{STYLES_TYPE}"/></Types>'.encode(),
    )
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    sheet = sparse_sheet('<row r="1"><c r="A1" t="s"><v>0</v></c></row>')
    strings = f'<sst xmlns="{main}" count="1" uniqueCount="1"><si><t>text</t></si></sst>'
    # A stylesheet as openpyxl writes it (fonts, fills, borders, the default style).
    with zipfile.ZipFile(io.BytesIO(styled_workbook())) as written:
        styles = written.read("xl/styles.xml").decode()
    parts = {
        "xl/worksheets/sheet1.xml": sheet,
        "xl/sharedStrings.xml": strings.encode(),
        "xl/styles.xml": styles.encode(),
    }
    return package("worksheets/sheet1.xml", parts, manifest=manifest)


def test_the_package_with_strings_and_styles_passes_and_reads_its_string() -> None:
    data = with_strings_and_styles()
    check_xlsx_upload("ok.xlsx", data)
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        assert next(book.worksheets[0].iter_rows(values_only=True)) == ("text",)
    finally:
        book.close()


def padded(data: bytes, member: str, size: int) -> bytes:
    """The package with ``member`` grown to more than ``size`` bytes (an XML comment at the end,
    or plain bytes for a non-XML member), everything else unchanged."""
    source = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as target:
        for name in source.namelist():
            content = source.read(name)
            if name == member:
                filler = b"x" * (size + 1)
                content += b"<!--" + filler + b"-->" if name.endswith((".xml", ".rels")) else filler
            target.writestr(name, content)
        if member not in source.namelist():
            target.writestr(member, b"x" * (size + 1))
    return out.getvalue()


# The order of _load_book: the workbook before the shared strings, so that every role is known.
STEPS = ("read_workbook", "read_strings", "read_properties", "read_worksheets")


def forbid_from(monkeypatch: pytest.MonkeyPatch, first: str) -> None:
    """Every load step from ``first`` on fails the test if it starts."""
    reader = openpyxl.reader.excel.ExcelReader
    for step in STEPS[STEPS.index(first) :]:

        def started(*_args: object, step: str = step) -> None:
            raise AssertionError(f"{step} started before the limit was checked")

        monkeypatch.setattr(reader, step, started)
    monkeypatch.setattr(files, "apply_stylesheet", no_stylesheet)


PART_LIMIT = 4000  # above every part of the test package, below a padded one


@pytest.mark.parametrize(
    ("setting", "member", "not_started"),
    [
        # The shared strings are bounded before openpyxl reads them.
        (("MAX_SHARED_STRINGS", 0), None, "read_strings"),
        (("MAX_SHARED_STRINGS_BYTES", 10), None, "read_strings"),
        # The workbook and the relationship files before the workbook is read.
        (("MAX_PART_BYTES", PART_LIMIT), "xl/workbook.xml", "read_workbook"),
        (("MAX_PART_BYTES", PART_LIMIT), "xl/_rels/workbook.xml.rels", "read_workbook"),
        # Every other member, XML or not, before properties, stylesheet and sheets are read.
        (("MAX_PART_BYTES", PART_LIMIT), "xl/styles.xml", "read_properties"),
        (("MAX_PART_BYTES", PART_LIMIT), "docProps/core.xml", "read_properties"),
        (("MAX_PART_BYTES", PART_LIMIT), "xl/media/image1.png", "read_properties"),
    ],
)
def test_each_limit_is_checked_before_its_load_step_starts(
    monkeypatch: pytest.MonkeyPatch,
    setting: tuple[str, int],
    member: str | None,
    not_started: str,
) -> None:
    name, value = setting
    data = with_strings_and_styles()
    check_xlsx_upload("ok.xlsx", data)  # the control passes
    monkeypatch.setattr(files, name, value)
    if member is not None:
        check_xlsx_upload("ok.xlsx", data)  # ...also under the lowered part limit
        data = padded(data, member, PART_LIMIT)
    forbid_from(monkeypatch, not_started)
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_too_many_sheets_are_refused_before_the_stylesheet_is_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    forbid_from(monkeypatch, "read_properties")
    assert code_of("x.xlsx", styled_workbook(21)) is ErrorCode.ARCHIVE_SUSPICIOUS


def rels_to(*links: tuple[str, str]) -> bytes:
    """A relationship file with one relationship per (type, target)."""
    body = "".join(
        f'<Relationship Id="rId{n}" Type="{REL}/{kind}" Target="{target}"/>'
        for n, (kind, target) in enumerate(links, 1)
    )
    return (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{body}</Relationships>"
    ).encode()


def with_chartsheet(
    chartsheet_size: int = 10,
    *,
    target: str = "chartsheets/sheet1.xml",
    parts: dict[str, bytes] | None = None,
) -> bytes:
    """A worksheet and a chartsheet declared at ``target`` (relative to xl/); openpyxl reads a
    chartsheet whole, also in read-only. ``parts`` adds or replaces members (its links)."""
    source = zipfile.ZipFile(io.BytesIO(with_strings_and_styles()))
    members = {name: source.read(name) for name in source.namelist()}
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    members["xl/workbook.xml"] = members["xl/workbook.xml"].replace(
        b"</sheets>", b'<sheet name="C" sheetId="2" r:id="rId9"/></sheets>'
    )
    members["xl/_rels/workbook.xml.rels"] = members["xl/_rels/workbook.xml.rels"].replace(
        b"</Relationships>",
        f'<Relationship Id="rId9" Type="{REL}/chartsheet" '
        f'Target="{target}"/></Relationships>'.encode(),
    )
    chart = f'<chartsheet xmlns="{main}"><!--{"x" * chartsheet_size}--></chartsheet>'
    members["xl/chartsheets/sheet1.xml"] = chart.encode()
    # openpyxl 3.1.5 fails on a chartsheet without relationships.
    members["xl/chartsheets/_rels/sheet1.xml.rels"] = rels_to()
    members.update(parts or {})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as written:
        for name, content in members.items():
            written.writestr(name, content)
    return out.getvalue()


def test_a_chartsheet_is_bounded_like_any_part_read_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "MAX_PART_BYTES", PART_LIMIT)
    check_xlsx_upload("ok.xlsx", with_chartsheet(10))  # the control passes
    forbid_from(monkeypatch, "read_properties")
    assert code_of("x.xlsx", with_chartsheet(PART_LIMIT)) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_counting_elements_keeps_memory_flat() -> None:
    # One shared string with half a million child elements: a tree would keep them all.
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    strings = f'<sst xmlns="{main}"><si>{"<r/>" * 500_000}</si></sst>'.encode()
    stored = io.BytesIO()
    with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("xl/sharedStrings.xml", strings)
    with zipfile.ZipFile(io.BytesIO(stored.getvalue())) as archive:
        tracemalloc.start()
        try:
            units = files._check_xml_budget(
                archive, "xl/sharedStrings.xml", "si", 10, 1_000_000, 10
            )
            assert units == 1
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert peak < 5 * 1024 * 1024


# --- verification cycle 6: roles and element budgets before openpyxl builds anything


def test_a_member_in_two_roles_gets_the_strictest_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    # The sheet's target is also the stylesheet, which openpyxl reads whole by its fixed name:
    # being a worksheet must not exempt it from the limit of parts read whole.
    def sheet_is_the_stylesheet(data: bytes) -> bytes:
        source = zipfile.ZipFile(io.BytesIO(data))
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as target:
            for name in source.namelist():
                content = source.read(name)
                if name == "xl/_rels/workbook.xml.rels":
                    content = content.replace(b"worksheets/sheet1.xml", b"styles.xml")
                target.writestr(name, content)
        return out.getvalue()

    monkeypatch.setattr(files, "MAX_PART_BYTES", PART_LIMIT)
    data = sheet_is_the_stylesheet(padded(with_strings_and_styles(), "xl/styles.xml", PART_LIMIT))
    forbid_from(monkeypatch, "read_properties")
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def with_strings(strings_xml: str) -> bytes:
    main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    data = with_strings_and_styles()
    source = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as target:
        for name in source.namelist():
            content = source.read(name)
            if name == "xl/sharedStrings.xml":
                content = f'<sst xmlns="{main}">{strings_xml}</sst>'.encode()
            target.writestr(name, content)
    return out.getvalue()


@pytest.mark.parametrize(
    ("budget", "strings_xml"),
    [
        # One shared string with many runs: openpyxl holds its whole subtree until it ends.
        ("MAX_ELEMENTS_PER_STRING", "<si>" + "<r><t>a</t></r>" * 10 + "</si>"),
        # Elements outside any shared string: openpyxl's iterparse never releases them.
        ("MAX_ELEMENTS_OUTSIDE_STRINGS", "<si><t>a</t></si>" + "<x/>" * 10),
    ],
)
def test_the_shared_strings_xml_is_bounded_before_they_are_read(
    monkeypatch: pytest.MonkeyPatch, budget: str, strings_xml: str
) -> None:
    check_xlsx_upload("ok.xlsx", with_strings(strings_xml))  # the control passes
    monkeypatch.setattr(files, budget, 5)
    forbid_from(monkeypatch, "read_strings")
    assert code_of("x.xlsx", with_strings(strings_xml)) is ErrorCode.ARCHIVE_SUSPICIOUS


@pytest.mark.parametrize(
    ("setting", "sheet"),
    [
        # Elements before sheetData: openpyxl keeps them while it looks for the dimension.
        (
            ("MAX_ELEMENTS_OUTSIDE_ROWS", 5),
            sparse_sheet('<row r="1"><c r="A1"><v>1</v></c></row>').replace(
                b"<sheetData>", b'<x:pad xmlns:x="urn:pad"/>' * 10 + b"<sheetData>"
            ),
        ),
        # One row with many cells: held together until the row ends.
        (
            ("MAX_ELEMENTS_PER_ROW", 5),
            sparse_sheet('<row r="1">' + "<c><v>1</v></c>" * 10 + "</row>"),
        ),
        # Physical rows past the limit.
        (("MAX_ROWS", 5), sheet_rows(10)),
    ],
)
def test_a_worksheet_is_bounded_before_openpyxl_opens_it(
    monkeypatch: pytest.MonkeyPatch, setting: tuple[str, int], sheet: bytes
) -> None:
    data = package("worksheets/sheet1.xml", {"xl/worksheets/sheet1.xml": sheet})
    check_xlsx_upload("ok.xlsx", data)  # the control passes
    monkeypatch.setattr(files, *setting)
    forbid_from(monkeypatch, "read_properties")  # also read_worksheets, which opens the sheets
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


# --- WP3, deferred from WP2 (D-55): every role bounded before any read; units by full name

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
WORKSHEET = "xl/worksheets/sheet1.xml"
STRINGS = "xl/sharedStrings.xml"
CHART_LINKS = "xl/chartsheets/_rels/sheet1.xml.rels"
DRAWING = (
    b'<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"/>'
)


@pytest.mark.parametrize(
    ("member", "target", "parts"),
    [
        # The worksheet is also declared as the chartsheet.
        (WORKSHEET, "worksheets/sheet1.xml", {}),
        # The worksheet, or the shared strings, is the chartsheet's drawing.
        (
            WORKSHEET,
            "chartsheets/sheet1.xml",
            {CHART_LINKS: rels_to(("drawing", "../worksheets/sheet1.xml"))},
        ),
        (
            STRINGS,
            "chartsheets/sheet1.xml",
            {CHART_LINKS: rels_to(("drawing", "../sharedStrings.xml"))},
        ),
        # The worksheet is a chart of the chartsheet's drawing: every part reached is followed.
        (
            WORKSHEET,
            "chartsheets/sheet1.xml",
            {
                CHART_LINKS: rels_to(("drawing", "../drawings/drawing1.xml")),
                "xl/drawings/drawing1.xml": DRAWING,
                "xl/drawings/_rels/drawing1.xml.rels": rels_to(
                    ("chart", "../worksheets/sheet1.xml")
                ),
            },
        ),
    ],
)
def test_a_part_a_chartsheet_reads_whole_is_bounded_in_its_other_roles(
    monkeypatch: pytest.MonkeyPatch, member: str, target: str, parts: dict[str, bytes]
) -> None:
    monkeypatch.setattr(files, "MAX_PART_BYTES", PART_LIMIT)
    # The control: in its streamed role alone (worksheet, shared strings) the grown part passes.
    check_xlsx_upload("ok.xlsx", padded(with_strings_and_styles(), member, PART_LIMIT))
    data = padded(with_chartsheet(target=target, parts=parts), member, PART_LIMIT)
    forbid_from(monkeypatch, "read_strings")
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def strings_at(member: str) -> bytes:
    """One sheet whose cell refers to a shared string; the manifest puts the table at ``member``."""
    manifest = MANIFEST.replace(
        b"</Types>",
        f'<Override PartName="/{member}" ContentType="{STRINGS_TYPE}"/></Types>'.encode(),
    )
    sheet = sparse_sheet('<row r="1"><c r="A1" t="s"><v>0</v></c></row>')
    table = f'<sst xmlns="{MAIN}"><si><t>text</t></si></sst>'.encode()
    return package("worksheets/sheet1.xml", {WORKSHEET: sheet, member: table}, manifest=manifest)


@pytest.mark.parametrize(
    "member", ["xl/styles.xml", "xl/theme/theme1.xml", "docProps/core.xml", "docProps/app.xml"]
)
def test_shared_strings_at_a_part_read_whole_by_name_are_bounded_before_they_are_read(
    monkeypatch: pytest.MonkeyPatch, member: str
) -> None:
    monkeypatch.setattr(files, "MAX_PART_BYTES", PART_LIMIT)
    # The control: at their usual place, grown shared strings stay within their own limit.
    check_xlsx_upload("ok.xlsx", padded(strings_at(STRINGS), STRINGS, PART_LIMIT))
    forbid_from(monkeypatch, "read_strings")
    data = padded(strings_at(member), member, PART_LIMIT)
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_openpyxl_takes_strings_and_rows_by_full_name_at_any_depth() -> None:
    # The premise of the unit matching, checked against openpyxl itself: a "si" or "row" in
    # another namespace is skipped (never released), one inside another is one more unit.
    strings = (
        f'<sst xmlns="{MAIN}"><x:si xmlns:x="urn:other"><t>a</t></x:si>'
        "<si><si><t>b</t></si></si></sst>"
    )
    assert read_string_table(io.BytesIO(strings.encode())) == ["b", ""]
    sheet = sparse_sheet('<x:row xmlns:x="urn:other"/><row r="1"><row r="2"/></row>')
    parser: Any = WorkSheetParser(io.BytesIO(sheet), [])
    assert [number for number, _cells in parser.parse()] == [2, 1]


@pytest.mark.parametrize(
    ("setting", "strings_xml"),
    [
        # Elements of a "si" in another namespace count outside the shared strings.
        (
            ("MAX_ELEMENTS_OUTSIDE_STRINGS", 5),
            '<x:si xmlns:x="urn:other">' + "<x:r/>" * 10 + "</x:si><si><t>a</t></si>",
        ),
        # A shared string inside a shared string counts as one more.
        (("MAX_SHARED_STRINGS", 1), "<si><si><t>a</t></si></si>"),
    ],
)
def test_shared_strings_are_counted_by_their_full_name(
    monkeypatch: pytest.MonkeyPatch, setting: tuple[str, int], strings_xml: str
) -> None:
    check_xlsx_upload("ok.xlsx", with_strings(strings_xml))  # the control passes
    monkeypatch.setattr(files, *setting)
    forbid_from(monkeypatch, "read_strings")
    assert code_of("x.xlsx", with_strings(strings_xml)) is ErrorCode.ARCHIVE_SUSPICIOUS


@pytest.mark.parametrize(
    ("setting", "rows"),
    [
        # Elements of a "row" in another namespace count outside the rows.
        (
            ("MAX_ELEMENTS_OUTSIDE_ROWS", 5),
            '<x:row xmlns:x="urn:other">'
            + "<x:c/>" * 10
            + '</x:row><row r="1"><c r="A1"><v>1</v></c></row>',
        ),
        # A row inside a row counts as one more physical row.
        (("MAX_ROWS", 1), '<row r="1"><row r="2"><c r="A2"><v>1</v></c></row></row>'),
    ],
)
def test_rows_are_counted_by_their_full_name(
    monkeypatch: pytest.MonkeyPatch, setting: tuple[str, int], rows: str
) -> None:
    data = package("worksheets/sheet1.xml", {WORKSHEET: sparse_sheet(rows)})
    check_xlsx_upload("ok.xlsx", data)  # the control passes
    monkeypatch.setattr(files, *setting)
    forbid_from(monkeypatch, "read_properties")  # also read_worksheets, which opens the sheets
    assert code_of("x.xlsx", data) is ErrorCode.ARCHIVE_SUSPICIOUS


# --- WP3 D-55 verification: resolving relationships is bounded before any is resolved


def test_a_member_name_over_the_limit_is_refused_before_anything_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def named(length: int) -> bytes:
        name = "xl/" + "d" * (length - len("xl//x.xml")) + "/x.xml"
        assert len(name) == length
        return package("worksheets/sheet1.xml", {WORKSHEET: sheet_rows(1), name: b"<x/>"})

    check_xlsx_upload("ok.xlsx", named(files.MAX_NAME_CHARS))  # the control passes
    forbid_from(monkeypatch, "read_workbook")
    assert code_of("x.xlsx", named(files.MAX_NAME_CHARS + 1)) is ErrorCode.ARCHIVE_SUSPICIOUS


def grown_rels(data: bytes, member: str, count: int) -> bytes:
    """The package with ``count`` more relationships in ``member``."""
    source = zipfile.ZipFile(io.BytesIO(data))
    extra = "".join(
        f'<Relationship Id="rX{n}" Type="{REL}/image" Target="../media/i{n}.png"/>'
        for n in range(count)
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as target:
        for name in source.namelist():
            content = source.read(name)
            if name == member:
                content = content.replace(b"</Relationships>", f"{extra}</Relationships>".encode())
            target.writestr(name, content)
    return out.getvalue()


CHAIN = {
    CHART_LINKS: rels_to(("drawing", "../drawings/drawing1.xml")),
    "xl/drawings/drawing1.xml": DRAWING,
    "xl/drawings/_rels/drawing1.xml.rels": rels_to(("chart", "../charts/chart1.xml")),
}


@pytest.mark.parametrize(
    "member",
    [
        "_rels/.rels",
        "xl/_rels/workbook.xml.rels",
        CHART_LINKS,
        "xl/drawings/_rels/drawing1.xml.rels",
    ],
)
def test_relationships_are_bounded_before_any_is_resolved(
    monkeypatch: pytest.MonkeyPatch, member: str
) -> None:
    monkeypatch.setattr(files, "MAX_ELEMENTS_PER_RELS", 10)
    data = with_chartsheet(parts=CHAIN)
    check_xlsx_upload("ok.xlsx", data)  # the control passes under the lowered budget
    forbid_from(monkeypatch, "read_workbook")
    assert code_of("x.xlsx", grown_rels(data, member, 10)) is ErrorCode.ARCHIVE_SUSPICIOUS


def test_resolving_relationships_at_the_limits_stays_small() -> None:
    # The premise of the two limits, measured on openpyxl's own get_dependents: the longest
    # name and the most relationships allowed, every target joined to the folder.
    name = "d" * (files.MAX_NAME_CHARS - len("/_rels/p.rels")) + "/_rels/p.rels"
    links = '<Relationship Id="a" Type="b" Target="c"/>' * (files.MAX_ELEMENTS_PER_RELS - 1)
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{links}</Relationships>"
    )
    stored = io.BytesIO()
    with zipfile.ZipFile(stored, "w") as archive:
        archive.writestr(name, rels)
    resolve: Any = openpyxl_relationship.get_dependents
    with zipfile.ZipFile(io.BytesIO(stored.getvalue())) as archive:
        tracemalloc.start()
        try:
            resolved = resolve(archive, name)
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    assert len(list(resolved)) == files.MAX_ELEMENTS_PER_RELS - 1
    assert peak < 16 * 1024 * 1024


def test_the_chartsheet_walk_holds_each_member_once() -> None:
    # A chain of drawings, each relationship file full of repeated links to one part through a
    # long folder and ending with the link to the next drawing: a walk that queued every link
    # would keep the repeats of every file at once; this one keeps each member once.
    folder = "xl/" + "d" * 200
    drawings = 20
    root = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    repeated = '<Relationship Id="a" Type="b" Target="c.xml"/>' * (files.MAX_ELEMENTS_PER_RELS - 2)
    members = {
        "xl/chartsheets/sheet1.xml": b"<chartsheet/>",
        CHART_LINKS: rels_to(("drawing", f"../{folder[3:]}/d0.xml")),
        f"{folder}/c.xml": b"<c/>",
    }
    for n in range(drawings):
        following = f'<Relationship Id="n" Type="b" Target="d{n + 1}.xml"/>'
        members[f"{folder}/d{n}.xml"] = DRAWING
        members[f"{folder}/_rels/d{n}.xml.rels"] = (
            f"{root}{repeated}{following}</Relationships>".encode()
        )
    stored = io.BytesIO()
    with zipfile.ZipFile(stored, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    with zipfile.ZipFile(io.BytesIO(stored.getvalue())) as archive:
        tracemalloc.start()
        try:
            found = files._chartsheet_parts(
                archive, set(archive.namelist()), ["xl/chartsheets/sheet1.xml"]
            )
            _current, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    expected = {"xl/chartsheets/sheet1.xml", f"{folder}/c.xml"}
    expected |= {f"{folder}/d{n}.xml" for n in range(drawings)}
    assert found == expected
    assert peak < 16 * 1024 * 1024
