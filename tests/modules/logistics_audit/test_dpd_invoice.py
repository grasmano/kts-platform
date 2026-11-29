"""DPD invoice import (R010-R015, R021i, R027, R028, R031-R035, R042).

Expected values are written out by hand from the synthetic rows in tests/builders.py.
"""

import dataclasses
import io
import json
import logging
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core import files as core_files
from app.core.audit.models import AuditLog
from app.core.logging import SafeFormatter
from app.modules.logistics_audit.audit import describe
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.dpd_invoice import COLUMNS as INVOICE_COLUMNS
from app.modules.logistics_audit.models import ChargeLine, ImportFile, Shipment
from app.modules.logistics_audit.services.imports import (
    ReviewDecision,
    import_dpd_invoice,
    resolve_review,
)
from tests.modules.logistics_audit.builders import detail, header, standard_invoice, write_workbook
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    database_dump,
    upgrade_database,
)


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    settings.ensure_directories()
    upgrade_database(settings)
    db = create_db_engine(settings)
    yield db
    db.dispose()


@pytest.fixture
def factory(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


@pytest.fixture
def invoice(tmp_path: Path) -> Path:
    return write_workbook(tmp_path / "invoice.xlsx", standard_invoice())


def run_import(factory: sessionmaker[Session], settings: Settings, path: Path) -> None:
    import_dpd_invoice(factory, settings, path, path.name)


def shipments(factory: sessionmaker[Session]) -> dict[str, Shipment]:
    with factory() as session:
        items = session.scalars(select(Shipment)).all()
        for item in items:
            _ = item.charge_lines
        return {item.consignment_no: item for item in items}


def journal(factory: sessionmaker[Session]) -> list[str]:
    with factory() as session:
        return [describe(entry, "ru") for entry in session.scalars(select(AuditLog))]


# --- structure -------------------------------------------------------------------------------


def test_r011_every_source_row_becomes_exactly_one_line(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    result = import_dpd_invoice(factory, settings, invoice, "invoice.xlsx")
    assert (result.shipments, result.rows, result.unknown_charges) == (3, 15, 0)
    with factory() as session:
        assert session.scalar(select(text("count(*)")).select_from(ChargeLine)) == 15


def test_r011_totals_are_stored_exactly(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    items = shipments(factory)
    assert items["1000000000001"].total_price == Decimal("71.14")
    assert items["1000000000001"].header_price == Decimal("45.10")
    assert items["2000000000001"].total_price == Decimal("36.52")
    assert items["1000000000001"].dpd_weight == Decimal("44.52")


def test_d02_both_type_of_service_forms_are_accepted(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    lines = {
        (line.charge_type, line.source_consignment_no, line.scope)
        for line in shipments(factory)["1000000000001"].charge_lines
    }
    assert ("Road fee", "1000000000001", "parcel") in lines
    assert ("Security charge", None, "shipment") in lines
    assert ("Forwarding services", None, "shipment") in lines


def test_d02_parcel_suffix_may_name_another_parcel(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    two_parcels = shipments(factory)["2000000000001"]
    suffixes = sorted(
        line.source_consignment_no or ""
        for line in two_parcels.charge_lines
        if line.charge_type == "Road fee"
    )
    assert suffixes == ["2000000000001", "2000000000002"]
    assert two_parcels.parcel_count == 2


def test_charge_names_with_a_decimal_comma_are_matched_literally(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    fuel = [
        line
        for line in shipments(factory)["2000000000001"].charge_lines
        if line.charge_type.startswith("Fuel fee")
    ]
    assert {line.charge_type for line in fuel} == {"Fuel fee 20-31,5 kg", "Fuel fee 0-20 kg"}
    assert all(line.is_known for line in fuel)


def test_r015_pickup_request_is_imported_and_marked(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    pickup = shipments(factory)["P7600000001"]
    assert pickup.row_kind == "collection_order"
    assert pickup.parcel_count == 0
    assert pickup.total_price == Decimal("12.00")
    assert shipments(factory)["1000000000001"].row_kind == "shipment"


def test_service_kind_comes_from_the_header_row(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    items = shipments(factory)
    assert items["1000000000001"].service_kind == "international"
    assert items["2000000000001"].service_kind == "domestic"


def test_d20_only_country_codes_are_kept_as_destination(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    items = shipments(factory)
    assert items["1000000000001"].destination_country == "FR"
    # Domestic rows carry a depot code such as WA2 or a city: neither is a country.
    assert items["2000000000001"].destination_country is None
    assert items["1000000000001"].origin_country is None


def test_remarks1_is_split_into_reference_sku_and_content(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    item = shipments(factory)["1000000000001"]
    assert (item.customer_ref, item.sku_token, item.content) == ("REF-1", "SKU-A", "Test product")
    pickup = shipments(factory)["P7600000001"]
    assert (pickup.customer_ref, pickup.sku_token, pickup.content) == ("ZLEC_00001", None, None)


def test_r021i_recipient_data_is_not_stored_anywhere(
    factory: sessionmaker[Session], settings: Settings, engine: Engine, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    with engine.connect() as connection:
        dump = database_dump(connection)
    for fragment in ("Testowy", "Przykladowa", "Testowo", "Fictional Client", "Nadawc"):
        assert fragment not in dump


# --- errors that keep the import ---------------------------------------------------------------


def test_r013_unknown_charge_type_is_flagged_not_dropped(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [
        header("3000000000001", "Forwarding services", 20.00, 25.00),
        detail("3000000000001", "Brand new surcharge||3000000000001", 5.00),
    ]
    result = import_dpd_invoice(
        factory, settings, write_workbook(tmp_path / "x.xlsx", rows), "x.xlsx"
    )
    assert result.unknown_charges == 1
    lines = shipments(factory)["3000000000001"].charge_lines
    unknown = [line for line in lines if not line.is_known]
    assert [(line.charge_type, line.amount) for line in unknown] == [
        ("Brand new surcharge", Decimal("5.00"))
    ]


# --- errors that reject the whole file ---------------------------------------------------------


def assert_rejected(
    factory: sessionmaker[Session], settings: Settings, path: Path, code: ErrorCode
) -> AppError:
    with pytest.raises(AppError) as caught:
        run_import(factory, settings, path)
    assert caught.value.code is code
    with factory() as session:
        assert session.scalars(select(ImportFile)).all() == []
        assert session.scalars(select(Shipment)).all() == []
        entries = session.scalars(select(AuditLog)).all()
    assert [(entry.action, entry.details) for entry in entries] == [
        ("import.rejected", {"error_code": code.value})
    ]
    # A rejected file is not kept in storage.
    assert list(settings.files_dir.iterdir()) == []
    return caught.value


def test_r011_totals_mismatch_rejects_the_whole_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = standard_invoice()
    rows[1]["Price"] = 0.32  # Road fee: 0.01 more than the stated total allows
    error = assert_rejected(
        factory, settings, write_workbook(tmp_path / "x.xlsx", rows), ErrorCode.TOTALS_MISMATCH
    )
    # Shipment 1000000000001: its total row is the first under the heading, row 2.
    assert error.params == {"row": 2}  # the row only: the amounts are cells of the file


def test_r012i_missing_column_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    columns = [column for column in INVOICE_COLUMNS if column != "Total_Price"]
    path = write_workbook(tmp_path / "x.xlsx", standard_invoice(), columns)
    error = assert_rejected(factory, settings, path, ErrorCode.SCHEMA_MISMATCH)
    assert error.params == {"missing": "Total_Price", "unexpected": "-"}


def test_r012i_unexpected_column_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    # A new column may change the meaning of the others (a currency column, say).
    path = write_workbook(tmp_path / "x.xlsx", standard_invoice(), [*INVOICE_COLUMNS, "Currency"])
    error = assert_rejected(factory, settings, path, ErrorCode.SCHEMA_MISMATCH)
    # Named by its column letter, never by the text of the file (SECURITY_BASELINE §1.4).
    assert error.params == {"missing": "-", "unexpected": "AA"}  # 26 columns, then this one


def test_r012i_repeated_column_is_named_by_its_letter(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_workbook(tmp_path / "x.xlsx", standard_invoice(), [*INVOICE_COLUMNS, "Weight"])
    error = assert_rejected(factory, settings, path, ErrorCode.SCHEMA_MISMATCH)
    assert error.params == {"missing": "-", "unexpected": "AA"}  # the second "Weight"


def test_r014i_detail_without_a_header_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [*standard_invoice(), detail("9999999999999", "Road fee||9999999999999", 0.31)]
    error = assert_rejected(
        factory, settings, write_workbook(tmp_path / "x.xlsx", rows), ErrorCode.GROUPING_BROKEN
    )
    # Named by its row, never by the cell: 15 rows of the invoice under the heading, then this.
    assert error.params == {"row": 17}


def test_r014i_repeated_header_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [*standard_invoice(), header("P7600000001", "Domestic services", 0, 0, parcels=0)]
    error = assert_rejected(
        factory, settings, write_workbook(tmp_path / "x.xlsx", rows), ErrorCode.GROUPING_BROKEN
    )
    # The repeated total row by its row: the heading, 15 rows of the invoice, then this one.
    assert error.params == {"row": 17}


def test_r002_amount_needing_rounding_is_refused(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = standard_invoice()
    rows[1]["Price"] = 0.255  # three decimals: rounding it would hide a discrepancy
    error = assert_rejected(
        factory, settings, write_workbook(tmp_path / "x.xlsx", rows), ErrorCode.VALUE_INVALID
    )
    assert error.params == {"column": "Price", "row": 3}


# --- duplicates --------------------------------------------------------------------------------


def test_r027_same_file_twice_changes_nothing(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    first = import_dpd_invoice(factory, settings, invoice, "a.xlsx")
    second = import_dpd_invoice(factory, settings, invoice, "b.xlsx")
    assert second.duplicate is True
    assert second.import_file_id == first.import_file_id
    with factory() as session:
        assert len(session.scalars(select(ImportFile)).all()) == 1
        assert len(session.scalars(select(Shipment)).all()) == 3
    assert journal(factory)[-1] == "Этот же файл уже был импортирован раньше, повторно не загружен"


def reexport(tmp_path: Path, name: str) -> Path:
    """The same invoice exported again: identical business content, different bytes."""
    rows = standard_invoice()
    rows[0]["id"] = 777
    return write_workbook(tmp_path / name, rows)


def test_r028_same_invoice_from_another_file_waits_for_a_decision(
    factory: sessionmaker[Session], settings: Settings, invoice: Path, tmp_path: Path
) -> None:
    first = import_dpd_invoice(factory, settings, invoice, "a.xlsx")
    second = import_dpd_invoice(factory, settings, reexport(tmp_path, "b.xlsx"), "b.xlsx")
    assert second.duplicate is False
    assert second.status == "pending_review"
    with factory() as session:
        pending = session.get(ImportFile, second.import_file_id)
        assert pending is not None
        assert pending.duplicate_of_id == first.import_file_id
    assert journal(factory)[-1] == (
        "Файл импортирован, но этот счёт уже загружался раньше. Отправлений 3. "
        "До решения оператора в анализе не участвует"
    )


@pytest.mark.parametrize(
    ("decision", "first_status", "second_status", "action"),
    [
        (ReviewDecision.REPLACE, "superseded", "imported", "import.review_replaced"),
        (ReviewDecision.KEEP_BOTH, "imported", "imported", "import.review_kept_both"),
        (ReviewDecision.REJECT, "imported", "rejected", "import.review_rejected"),
    ],
)
def test_r028_operator_decision_is_applied_and_journaled(
    factory: sessionmaker[Session],
    settings: Settings,
    invoice: Path,
    tmp_path: Path,
    decision: ReviewDecision,
    first_status: str,
    second_status: str,
    action: str,
) -> None:
    first = import_dpd_invoice(factory, settings, invoice, "a.xlsx")
    second = import_dpd_invoice(factory, settings, reexport(tmp_path, "b.xlsx"), "b.xlsx")
    resolve_review(factory, settings, second.import_file_id, decision)
    with factory() as session:
        statuses = {item.id: item.status for item in session.scalars(select(ImportFile))}
    assert statuses == {first.import_file_id: first_status, second.import_file_id: second_status}
    with factory() as session:
        last = session.scalars(select(AuditLog).order_by(AuditLog.id.desc())).first()
        assert last is not None
        assert last.action == action


def test_r028_decision_on_a_settled_import_is_refused(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    first = import_dpd_invoice(factory, settings, invoice, "a.xlsx")
    with pytest.raises(AppError) as caught:
        resolve_review(factory, settings, first.import_file_id, ReviewDecision.REPLACE)
    assert caught.value.code is ErrorCode.NOT_AWAITING_REVIEW


# --- intake security ---------------------------------------------------------------------------


def test_r031_oversized_file_is_refused(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    small = dataclasses.replace(settings, max_upload_bytes=1024)
    error = assert_rejected(factory, small, invoice, ErrorCode.FILE_TOO_LARGE)
    assert error.params["limit_mb"] == "0.0"


def test_r032_renamed_csv_is_not_a_workbook(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    fake = tmp_path / "invoice.xlsx"
    fake.write_text("Invoice_No;Price\nBC1;1.00\n", encoding="utf-8")
    assert_rejected(factory, settings, fake, ErrorCode.NOT_A_WORKBOOK)


def with_extra_entry(source: Path, target: Path, name: str, payload: bytes) -> Path:
    buffer = io.BytesIO(source.read_bytes())
    with zipfile.ZipFile(buffer, "a") as archive:
        archive.writestr(name, payload)
    target.write_bytes(buffer.getvalue())
    return target


def test_r032_workbook_with_macros_is_refused(
    factory: sessionmaker[Session], settings: Settings, invoice: Path, tmp_path: Path
) -> None:
    macro = with_extra_entry(invoice, tmp_path / "m.xlsx", "xl/vbaProject.bin", b"\x00" * 64)
    assert_rejected(factory, settings, macro, ErrorCode.MACROS_NOT_ALLOWED)


def test_r033_archive_inflating_beyond_the_limit_is_refused(
    factory: sessionmaker[Session],
    settings: Settings,
    invoice: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 5 MB of zeros compresses to a few kilobytes: the shape of a decompression bomb.
    bomb = with_extra_entry(invoice, tmp_path / "b.xlsx", "xl/media/pad.bin", b"\x00" * 5_000_000)
    # The container limits are the platform's check (app.core.files).
    monkeypatch.setattr(core_files, "MAX_UNPACKED_BYTES", 1_000_000)
    assert_rejected(factory, settings, bomb, ErrorCode.ARCHIVE_SUSPICIOUS)


def test_r033_too_many_rows_are_refused(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    limited = dataclasses.replace(settings, max_rows=5)
    assert_rejected(factory, limited, invoice, ErrorCode.TOO_MANY_ROWS)


def test_r034_user_file_name_never_becomes_a_path(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    import_dpd_invoice(factory, settings, invoice, "..\\..\\..\\Windows\\evil.xlsx")
    stored = list(settings.files_dir.iterdir())
    assert len(stored) == 1
    assert stored[0].parent == settings.files_dir
    assert len(stored[0].stem) == 64  # sha256 hex
    with factory() as session:
        item = session.scalars(select(ImportFile)).one()
        assert item.original_name == "evil.xlsx"


# --- journals ----------------------------------------------------------------------------------


def test_r042_accepted_import_is_journaled_for_people(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    run_import(factory, settings, invoice)
    assert journal(factory) == [
        "Импортирован файл: отправлений 3, строк 15, незнакомых типов начислений 0"
    ]


def test_r037_failed_import_leaves_no_recipient_data_in_the_log(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = standard_invoice()
    rows[0]["Price"] = "Jan Testowy"  # personal data where a number belongs
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SafeFormatter())
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        with pytest.raises(AppError):
            run_import(factory, settings, write_workbook(tmp_path / "x.xlsx", rows))
    finally:
        root.removeHandler(handler)
    output = stream.getvalue()
    assert "import.rejected" in output
    assert "Testowy" not in output
    assert json.loads(output.strip().splitlines()[-1])["error_code"] == "E2011"


# --- review findings, 23.09.2026 ---------------------------------------------------------------


def with_replaced_entry(source: Path, target: Path, name: str, payload: bytes) -> Path:
    with zipfile.ZipFile(source) as original, zipfile.ZipFile(target, "w") as damaged:
        for item in original.infolist():
            data = payload if item.filename == name else original.read(item.filename)
            damaged.writestr(item, data)
    return target


@pytest.mark.parametrize("part", ["xl/workbook.xml", "xl/worksheets/sheet1.xml"])
def test_r034_damaged_workbook_is_rejected_journaled_and_removed(
    factory: sessionmaker[Session], settings: Settings, invoice: Path, tmp_path: Path, part: str
) -> None:
    damaged = with_replaced_entry(invoice, tmp_path / "d.xlsx", part, b"<not-closed")
    assert_rejected(factory, settings, damaged, ErrorCode.WORKBOOK_UNREADABLE)


def two_invoice_file(tmp_path: Path) -> Path:
    rows = [
        *standard_invoice("BC00000001"),
        header("4000000000001", "Forwarding services", 20.00, 20.00, invoice="BC00000002"),
    ]
    return write_workbook(tmp_path / "two.xlsx", rows)


def test_r028_replace_that_would_drop_another_invoice_is_refused(
    factory: sessionmaker[Session], settings: Settings, invoice: Path, tmp_path: Path
) -> None:
    first = import_dpd_invoice(factory, settings, two_invoice_file(tmp_path), "two.xlsx")
    second = import_dpd_invoice(factory, settings, reexport(tmp_path, "b.xlsx"), "b.xlsx")
    assert second.status == "pending_review"
    with pytest.raises(AppError) as caught:
        resolve_review(factory, settings, second.import_file_id, ReviewDecision.REPLACE)
    assert caught.value.code is ErrorCode.REPLACE_WOULD_DROP
    assert caught.value.params == {"count": 1}  # BC00000002, counted, not named
    with factory() as session:
        statuses = {item.id: item.status for item in session.scalars(select(ImportFile))}
    assert statuses == {
        first.import_file_id: "imported",
        second.import_file_id: "pending_review",
    }


def test_r034_any_parser_failure_is_rejected_journaled_and_removed(
    factory: sessionmaker[Session],
    settings: Settings,
    invoice: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Whatever a library raises on a damaged file, the stored copy goes and the refusal is logged.
    def explode(path: Path, settings: Settings) -> None:
        raise RuntimeError("unexpected library failure")

    monkeypatch.setattr(
        "app.modules.logistics_audit.services.imports.dpd_invoice.parse_invoice", explode
    )
    assert_rejected(factory, settings, invoice, ErrorCode.WORKBOOK_UNREADABLE)


def test_damaged_workbook_xml_is_a_catalogued_error(
    settings: Settings, invoice: Path, tmp_path: Path
) -> None:
    from app.modules.logistics_audit.importers.workbook import open_workbook

    damaged = with_replaced_entry(invoice, tmp_path / "d.xlsx", "xl/workbook.xml", b"<not-closed")
    with pytest.raises(AppError) as caught, open_workbook(damaged, settings):
        pass
    assert caught.value.code is ErrorCode.WORKBOOK_UNREADABLE


@pytest.mark.parametrize("name", ["invoice.xlsm", "invoice.csv", "invoice", "invoice.xlsx.exe"])
def test_r032_file_name_must_say_xlsx(
    factory: sessionmaker[Session], settings: Settings, invoice: Path, name: str
) -> None:
    # The content is a valid workbook; only the name is wrong.
    with pytest.raises(AppError) as caught:
        import_dpd_invoice(factory, settings, invoice, name)
    assert caught.value.code is ErrorCode.NOT_A_WORKBOOK
    assert list(settings.files_dir.iterdir()) == []


def test_r032_extension_check_ignores_case(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    result = import_dpd_invoice(factory, settings, invoice, "INVOICE.XLSX")
    assert result.shipments == 3


WEIGHT_CELL = "S2"  # Weight is column 19 of the invoice; row 2 is the first header row


def test_r023i_formula_without_a_saved_value_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = standard_invoice()
    rows[0]["Weight"] = "=44.52+0"  # openpyxl saves formulas without a computed value
    path = write_workbook(tmp_path / "x.xlsx", rows)
    error = assert_rejected(factory, settings, path, ErrorCode.FORMULA_WITHOUT_VALUE)
    assert error.params == {"sheet": 1, "row": 2}


def test_r023i_formula_with_a_saved_value_is_read_as_that_value(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = standard_invoice()
    rows[0]["Weight"] = "=44.52+0"
    plain = write_workbook(tmp_path / "plain.xlsx", rows)
    with zipfile.ZipFile(plain) as source:
        sheet = source.read("xl/worksheets/sheet1.xml").decode("utf-8")
    cached = sheet.replace("<f>44.52+0</f><v />", "<f>44.52+0</f><v>44.52</v>")
    assert cached != sheet
    path = with_replaced_entry(
        plain, tmp_path / "cached.xlsx", "xl/worksheets/sheet1.xml", cached.encode("utf-8")
    )
    run_import(factory, settings, path)
    assert shipments(factory)["1000000000001"].dpd_weight == Decimal("44.52")


# --- one rule for stored files (review 3, 23.09.2026) ------------------------------------------
# A stored copy stays only while an import that is "imported" or "pending_review" refers to it.


def stored(settings: Settings) -> set[str]:
    return {path.stem for path in settings.files_dir.iterdir()}


def sha_of(factory: sessionmaker[Session], import_file_id: int) -> str:
    with factory() as session:
        item = session.get(ImportFile, import_file_id)
        assert item is not None
        return item.sha256


@pytest.mark.parametrize(
    ("decision", "keeps_first", "keeps_second"),
    [
        (ReviewDecision.REJECT, True, False),
        (ReviewDecision.REPLACE, False, True),
        (ReviewDecision.KEEP_BOTH, True, True),
    ],
)
def test_stored_files_follow_the_operator_decision(
    factory: sessionmaker[Session],
    settings: Settings,
    invoice: Path,
    tmp_path: Path,
    decision: ReviewDecision,
    keeps_first: bool,
    keeps_second: bool,
) -> None:
    first = import_dpd_invoice(factory, settings, invoice, "a.xlsx")
    second = import_dpd_invoice(factory, settings, reexport(tmp_path, "b.xlsx"), "b.xlsx")
    first_sha, second_sha = (
        sha_of(factory, first.import_file_id),
        sha_of(factory, second.import_file_id),
    )
    assert stored(settings) == {first_sha, second_sha}
    resolve_review(factory, settings, second.import_file_id, decision)
    expected = {sha for sha, kept in ((first_sha, keeps_first), (second_sha, keeps_second)) if kept}
    assert stored(settings) == expected


def test_rejected_file_uploaded_again_does_not_come_back(
    factory: sessionmaker[Session], settings: Settings, invoice: Path, tmp_path: Path
) -> None:
    import_dpd_invoice(factory, settings, invoice, "a.xlsx")
    repeat = reexport(tmp_path, "b.xlsx")
    second = import_dpd_invoice(factory, settings, repeat, "b.xlsx")
    resolve_review(factory, settings, second.import_file_id, ReviewDecision.REJECT)
    again = import_dpd_invoice(factory, settings, repeat, "b.xlsx")
    assert again.duplicate is True
    assert sha_of(factory, second.import_file_id) not in stored(settings)


def test_database_failure_is_rejected_journaled_and_removed(
    factory: sessionmaker[Session],
    settings: Settings,
    invoice: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(item: object) -> None:
        raise RuntimeError("database refused the row")

    monkeypatch.setattr("app.modules.logistics_audit.services.imports._shipment", explode)
    assert_rejected(factory, settings, invoice, ErrorCode.INTERNAL)


def test_value_beyond_storage_precision_is_a_catalogued_error(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = standard_invoice()
    rows[0]["Weight"] = 1_000_000  # the weight column holds 12 digits, 6 after the point
    error = assert_rejected(
        factory, settings, write_workbook(tmp_path / "x.xlsx", rows), ErrorCode.VALUE_INVALID
    )
    assert error.params == {"column": "Weight", "row": 2}


def test_d20_domestic_origin_is_never_stored_as_a_country(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = standard_invoice()
    rows[6]["Sending_City/Country_ID"] = "PL"  # the domestic header row
    run_import(factory, settings, write_workbook(tmp_path / "x.xlsx", rows))
    assert shipments(factory)["2000000000001"].origin_country is None


def test_accepted_file_uploaded_again_keeps_its_stored_copy(
    factory: sessionmaker[Session], settings: Settings, invoice: Path
) -> None:
    first = import_dpd_invoice(factory, settings, invoice, "a.xlsx")
    again = import_dpd_invoice(factory, settings, invoice, "a.xlsx")
    assert again.duplicate is True
    assert stored(settings) == {sha_of(factory, first.import_file_id)}


# --- intake works on its own copy (review 4, 23.09.2026) ---------------------------------------


def test_r034_partial_copy_is_removed_when_copying_fails(
    factory: sessionmaker[Session],
    settings: Settings,
    invoice: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_copy(source: Path, target: Path, settings: Settings) -> str:
        target.write_bytes(source.read_bytes()[:100])  # half-written copy
        raise OSError("disk full")

    monkeypatch.setattr("app.modules.logistics_audit.importers.intake.copy_limited", broken_copy)
    assert_rejected(factory, settings, invoice, ErrorCode.INTERNAL)


def test_r032_checks_run_on_the_stored_copy_not_on_the_source(
    factory: sessionmaker[Session],
    settings: Settings,
    invoice: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The source changes between the first look and the copy: a clean file becomes one with
    # macros. What gets stored is what must be checked.
    from app.modules.logistics_audit.importers import intake

    macro = with_extra_entry(invoice, tmp_path / "m.xlsx", "xl/vbaProject.bin", b"\x00" * 64)
    original_copy = intake.copy_limited

    def swapped_copy(source: Path, target: Path, settings: Settings) -> str:
        return original_copy(macro, target, settings)

    monkeypatch.setattr("app.modules.logistics_audit.importers.intake.copy_limited", swapped_copy)
    assert_rejected(factory, settings, invoice, ErrorCode.MACROS_NOT_ALLOWED)


def test_r029_two_invoices_live_side_by_side(
    factory: sessionmaker[Session], settings: Settings, invoice: Path, tmp_path: Path
) -> None:
    # Another period's invoice may even reuse consignment numbers; it is not a repeat.
    other = write_workbook(tmp_path / "other.xlsx", standard_invoice(invoice="BC00000002"))
    first = import_dpd_invoice(factory, settings, invoice, "a.xlsx")
    second = import_dpd_invoice(factory, settings, other, "b.xlsx")
    assert (first.status, second.status) == ("imported", "imported")
    with factory() as session:
        invoices = sorted(session.scalars(select(Shipment.invoice_no)).all())
    assert invoices == ["BC00000001"] * 3 + ["BC00000002"] * 3
