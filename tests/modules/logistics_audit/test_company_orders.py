"""Daily order file import (R016-R024i, R027, R037, R042; D03, D06, D07).

Expected values are written out by hand from the synthetic rows in tests/builders.py.
"""

import io
import json
import logging
import zipfile
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.core.logging import SafeFormatter
from app.modules.logistics_audit.audit import describe
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.company_orders import ORDER_COLUMNS
from app.modules.logistics_audit.models import ImportFile, OrderRow, Product
from app.modules.logistics_audit.services.imports import import_company_orders
from app.modules.logistics_audit.services.orders import LoadedDay, loaded_days, orders_for_audit
from tests.modules.logistics_audit.builders import (
    order,
    product,
    set_saved,
    standard_invoice,
    standard_orders,
    standard_products,
    write_order_book,
    write_workbook,
)
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    database_dump,
    upgrade_database,
)

DAY_NAME = "All orders 06.08.2026.xlsx"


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
def book(tmp_path: Path) -> Path:
    return write_order_book(tmp_path / "book.xlsx", standard_orders(), standard_products())


def run(
    factory: sessionmaker[Session], settings: Settings, path: Path, name: str = DAY_NAME
) -> int:
    return import_company_orders(factory, settings, path, name).import_file_id


def products(factory: sessionmaker[Session]) -> dict[str, Product]:
    with factory() as session:
        return {item.article_number: item for item in session.scalars(select(Product))}


def orders(factory: sessionmaker[Session]) -> list[OrderRow]:
    with factory() as session:
        return list(session.scalars(select(OrderRow).order_by(OrderRow.source_row)))


def journal(factory: sessionmaker[Session]) -> list[str]:
    with factory() as session:
        return [describe(entry, "ru") for entry in session.scalars(select(AuditLog))]


# --- product master --------------------------------------------------------------------------


def test_r016_products_keep_the_measures_exactly_as_the_book_states(
    factory: sessionmaker[Session], settings: Settings, book: Path
) -> None:
    run(factory, settings, book)
    items = products(factory)
    assert sorted(items) == ["TS-ALPHA50", "TS-BETA30", "TS-GAMMA10"]
    gamma = items["TS-GAMMA10"]
    assert (gamma.length_cm, gamma.width_cm, gamma.height_cm, gamma.gross_weight) == (
        Decimal("45.5"),
        Decimal("30"),
        Decimal("20.25"),
        Decimal("7.5"),
    )
    assert gamma.ean == "5900000000031"  # a numeric cell keeps its digits, no ".0"
    assert gamma.book_volumetric_weight == Decimal("5.52825")
    assert items["TS-BETA30"].width_cm == Decimal("8.5")  # flagged below, never corrected


def test_r016_book_volumetric_figure_is_reconciled_with_the_dimensions(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    master = [
        *standard_products(),
        # 60 * 40 * 30 / 5000 = 14.4, but the book says 15: typed over the formula.
        product("TS-DELTA", 60, 40, 30, 14, book_volumetric=15),
    ]
    run(factory, settings, write_order_book(tmp_path / "b.xlsx", standard_orders(), master))
    items = products(factory)
    assert {name: item.volumetric_matches_book for name, item in items.items()} == {
        "TS-ALPHA50": True,
        "TS-BETA30": True,
        "TS-GAMMA10": True,
        "TS-DELTA": False,
    }


def test_r016_daily_files_without_the_book_figure_leave_reconciliation_open(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    # The daily files have no column K at all; only one sample file does (D22).
    master = [product("TS-ALPHA50", 60, 40, 30, 14), product("TS-BETA30", 56, 8.5, 20, 20.6)]
    run(factory, settings, write_order_book(tmp_path / "b.xlsx", standard_orders(), master))
    items = products(factory)
    assert [item.book_volumetric_weight for item in items.values()] == [None, None]
    assert [item.volumetric_matches_book for item in items.values()] == [None, None]


def test_r016_implausible_dimensions_are_flagged_not_corrected(
    factory: sessionmaker[Session], settings: Settings, book: Path
) -> None:
    # TS-BETA30: 20.6 kg in 56 * 8.5 * 20 cm = 9.52 dm3, about 2.16 kg/dm3; the others are
    # 14 / 72 = 0.19 and 7.5 / 27.64125 = 0.27.
    run(factory, settings, book)
    flagged = {name for name, item in products(factory).items() if item.implausible_dimensions}
    assert flagged == {"TS-BETA30"}


@pytest.mark.parametrize(
    ("gross", "flagged"),
    [(1, False), (Decimal("1.001"), True)],
)
def test_r016_density_threshold_is_exclusive(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    gross: Decimal | int,
    flagged: bool,
) -> None:
    # 10 * 10 * 10 cm is one cubic decimetre; the default threshold is 1 kg/dm3.
    master = [product("TS-CUBE", 10, 10, 10, str(gross))]
    run(factory, settings, write_order_book(tmp_path / "b.xlsx", [], master))
    assert products(factory)["TS-CUBE"].implausible_dimensions is flagged


def test_r016_density_threshold_comes_from_settings(tmp_path: Path) -> None:
    strict = Settings(data_dir=tmp_path / "strict", implausible_density_kg_per_dm3=Decimal("0.5"))
    strict.ensure_directories()
    upgrade_database(strict)
    engine = create_db_engine(strict)
    try:
        strict_factory = create_session_factory(engine)
        master = [product("TS-CUBE", 10, 10, 10, Decimal("0.6"))]
        run(strict_factory, strict, write_order_book(tmp_path / "b.xlsx", [], master))
        assert products(strict_factory)["TS-CUBE"].implausible_dimensions is True
    finally:
        engine.dispose()


def test_r016_zero_dimension_is_implausible_and_missing_one_is_not_judged(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    master = [product("TS-FLAT", 60, 0, 30, 14), product("TS-NOHEIGHT", 60, 40, None, 14)]
    run(factory, settings, write_order_book(tmp_path / "b.xlsx", [], master))
    items = products(factory)
    assert items["TS-FLAT"].implausible_dimensions is True
    assert items["TS-NOHEIGHT"].height_cm is None
    assert items["TS-NOHEIGHT"].implausible_dimensions is False


def test_d03_six_decimal_measures_survive_the_round_trip(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    master = [product("TS-FINE", 60, 40, 30, 15.359575)]
    run(factory, settings, write_order_book(tmp_path / "b.xlsx", [], master))
    assert products(factory)["TS-FINE"].gross_weight == Decimal("15.359575")


def test_text_numbers_in_the_master_are_read_as_numbers(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    # Some Length cells in the real master are text ("56").
    master = [product("TS-TEXT", "56", 40, 30, 14)]
    run(factory, settings, write_order_book(tmp_path / "b.xlsx", [], master))
    assert products(factory)["TS-TEXT"].length_cm == Decimal("56")


# --- orders ----------------------------------------------------------------------------------


def test_r021i_d07_orders_keep_only_the_whitelisted_fields(
    factory: sessionmaker[Session], settings: Settings, book: Path
) -> None:
    run(factory, settings, book)
    stored = [
        (
            item.customer_ref,
            item.sku,
            item.carrier,
            item.destination_country,
            item.postal_code,
            item.service_kind,
            item.parcel_weight,
            (item.length_cm, item.width_cm, item.height_cm),
            item.ean,
            item.source_row,
        )
        for item in orders(factory)
    ]
    assert stored == [
        (
            "REF-100",
            "TS-ALPHA50",
            "dpd",
            "FR",
            "75001",
            "international",
            Decimal("14"),
            (Decimal("60"), Decimal("40"), Decimal("30")),
            "5900000000017",
            2,
        ),
        (
            "REF-101",
            "TS-BETA30",
            "dpd",
            "PL",
            "00-950",
            "domestic",
            Decimal("20.6"),
            (Decimal("56"), Decimal("8.5"), Decimal("20")),
            "5900000000017",
            3,
        ),
        (
            "1804500001",
            "TS-GAMMA10",
            "gls",
            "DE",
            "10115",
            "international",
            Decimal("7.5"),
            (Decimal("60"), Decimal("40"), Decimal("30")),
            "5900000000017",
            5,
        ),
    ]


def test_r021i_recipient_data_is_not_stored_anywhere(
    factory: sessionmaker[Session], settings: Settings, engine: Engine, book: Path
) -> None:
    run(factory, settings, book)
    with engine.connect() as connection:
        dump = database_dump(connection)
    for fragment in (
        "Fikcyjna",
        "Zmyslona",
        "Wymyslowo",
        "anna@example",
        "000 000 001",
        "Nadawcz",
        "Fictional Sender",
        "sender@example",
    ):
        assert fragment not in dump


def test_r022_postal_code_is_stored_as_text(
    factory: sessionmaker[Session], settings: Settings, book: Path
) -> None:
    run(factory, settings, book)
    # A numeric cell gives its digits; a PL code keeps its dash. Nothing is padded or reformatted.
    assert [item.postal_code for item in orders(factory)] == ["75001", "00-950", "10115"]


def test_r024i_blank_and_template_rows_are_skipped_and_counted(
    factory: sessionmaker[Session], settings: Settings, book: Path
) -> None:
    result = import_company_orders(factory, settings, book, DAY_NAME)
    assert (result.rows, result.skipped_rows, result.products) == (3, 2, 3)
    with factory() as session:
        stored = session.get(ImportFile, result.import_file_id)
        assert stored is not None
        assert (stored.row_count, stored.skipped_row_count, stored.product_count) == (3, 2, 3)


def test_order_whose_article_is_missing_from_the_master_keeps_empty_measures(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    # VLOOKUP found nothing: the cells hold #N/A. The order stays; its measures are unknown.
    lost = order("REF-200", "TS-UNKNOWN", weight="#N/A", size=("#N/A", "#N/A", "#N/A"), ean="#N/A")
    run(factory, settings, write_order_book(tmp_path / "b.xlsx", [lost], standard_products()))
    [item] = orders(factory)
    assert (item.customer_ref, item.sku) == ("REF-200", "TS-UNKNOWN")
    assert (item.parcel_weight, item.length_cm, item.width_cm, item.height_cm, item.ean) == (
        None,
        None,
        None,
        None,
        None,
    )


# --- days, repeats, carriers -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("All orders 06.08.2026.xlsx", date(2026, 8, 6)),
        ("All orders 06.08.2026 +.xlsx", date(2026, 8, 6)),
        ("All orders 31.07.2026 (1).xlsx", date(2026, 7, 31)),
    ],
)
def test_r017_day_comes_from_the_file_name(
    factory: sessionmaker[Session], settings: Settings, book: Path, name: str, expected: date
) -> None:
    file_id = run(factory, settings, book, name)
    with factory() as session:
        stored = session.get(ImportFile, file_id)
        assert stored is not None
        assert (stored.file_date, stored.file_date_source, stored.source_type, stored.carrier) == (
            expected,
            "name",
            "company_orders",
            "dpd",
        )


def test_r017_two_files_for_one_day_are_both_imported(
    factory: sessionmaker[Session], settings: Settings, book: Path, tmp_path: Path
) -> None:
    second = write_order_book(tmp_path / "plus.xlsx", [order("REF-300", "TS-ALPHA50")], [])
    first_id = run(factory, settings, book, "All orders 06.08.2026.xlsx")
    second_id = run(factory, settings, second, "All orders 06.08.2026 +.xlsx")
    with factory() as session:
        days = loaded_days(session, date(2026, 8, 6), date(2026, 8, 6))
    assert days == [LoadedDay(date(2026, 8, 6), (first_id, second_id))]


def test_r018_order_repeated_in_another_file_is_imported_again(
    factory: sessionmaker[Session], settings: Settings, book: Path, tmp_path: Path
) -> None:
    later = write_order_book(tmp_path / "later.xlsx", [order("REF-100", "TS-ALPHA50")], [])
    run(factory, settings, book, "All orders 06.08.2026.xlsx")
    run(factory, settings, later, "All orders 07.08.2026.xlsx")
    assert [item.customer_ref for item in orders(factory)].count("REF-100") == 2


def test_r019_loaded_days_show_the_gaps(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    def day_file(name: str, ref: str) -> int:
        path = write_order_book(tmp_path / f"{ref}.xlsx", [order(ref, "TS-ALPHA50")], [])
        return run(factory, settings, path, name)

    fifth = day_file("All orders 05.08.2026.xlsx", "REF-5")
    seventh = day_file("All orders 07.08.2026.xlsx", "REF-7")
    seventh_plus = day_file("All orders 07.08.2026 +.xlsx", "REF-7B")
    with factory() as session:
        days = loaded_days(session, date(2026, 8, 5), date(2026, 8, 8))
    assert days == [
        LoadedDay(date(2026, 8, 5), (fifth,)),
        LoadedDay(date(2026, 8, 6), ()),
        LoadedDay(date(2026, 8, 7), (seventh, seventh_plus)),
        LoadedDay(date(2026, 8, 8), ()),
    ]


def test_r020_orders_of_another_carrier_stay_out_of_a_dpd_audit(
    factory: sessionmaker[Session], settings: Settings, book: Path
) -> None:
    run(factory, settings, book)
    with factory() as session:
        refs = sorted(item.customer_ref or "" for item in orders_for_audit(session, "dpd"))
    assert refs == ["REF-100", "REF-101"]


# --- rejections ------------------------------------------------------------------------------


def assert_rejected(
    factory: sessionmaker[Session],
    settings: Settings,
    path: Path,
    code: ErrorCode,
    name: str = DAY_NAME,
) -> AppError:
    with pytest.raises(AppError) as caught:
        run(factory, settings, path, name)
    assert caught.value.code is code
    with factory() as session:
        assert session.scalars(select(ImportFile)).all() == []
        assert session.scalars(select(OrderRow)).all() == []
        assert session.scalars(select(Product)).all() == []
        entries = session.scalars(select(AuditLog)).all()
    assert [(entry.action, entry.details) for entry in entries] == [
        ("import.rejected", {"error_code": code.value})
    ]
    assert list(settings.files_dir.iterdir()) == []
    return caught.value


@pytest.mark.parametrize(
    "name",
    [
        "orders.xlsx",  # any name will do (owner, 28.09.2026)
        "All orders 06.08.2026 - 07.08.2026.xlsx",  # two days: which one?
        "All orders 31.02.2026.xlsx",  # no such day
    ],
)
def test_r017_without_one_day_in_the_name_the_day_the_book_was_saved_is_taken(
    factory: sessionmaker[Session], settings: Settings, book: Path, name: str
) -> None:
    """The name is the surest source, then the date the book itself records as last saved."""
    set_saved(book, "2026-08-09T15:30:00Z")
    file_id = run(factory, settings, book, name)
    with factory() as session:
        stored = session.get(ImportFile, file_id)
        assert stored is not None
        assert (stored.file_date, stored.file_date_source) == (date(2026, 8, 9), "workbook")
        assert len(session.scalars(select(OrderRow)).all()) == 3


def test_r017_without_any_date_the_day_of_loading_is_taken(
    factory: sessionmaker[Session], settings: Settings, book: Path
) -> None:
    set_saved(book, None)
    before = date.today()
    file_id = run(factory, settings, book, "orders.xlsx")
    with factory() as session:
        stored = session.get(ImportFile, file_id)
        assert stored is not None
        assert stored.file_date_source == "imported"
        assert stored.file_date in (before, date.today())


def test_r012i_missing_order_column_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    columns = [column for column in ORDER_COLUMNS if column != "DPD/GLS"]
    path = write_order_book(
        tmp_path / "b.xlsx", standard_orders(), standard_products(), order_columns=columns
    )
    error = assert_rejected(factory, settings, path, ErrorCode.SCHEMA_MISMATCH)
    assert error.params == {"missing": "DPD/GLS", "unexpected": "-"}


def test_r012i_new_named_master_column_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    header = ("T", None, "ARTICLE_NUMBER", "Length", "Width", "Height", "Gross_weight",
              "Content", "EAN", "Net_weight")  # fmt: skip
    path = write_order_book(
        tmp_path / "b.xlsx", standard_orders(), standard_products(), product_header=header
    )
    error = assert_rejected(factory, settings, path, ErrorCode.SCHEMA_MISMATCH)
    assert error.params == {"missing": "-", "unexpected": "J"}  # the 10th heading


def test_invoice_uploaded_as_orders_is_refused_by_its_sheets(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_workbook(tmp_path / "invoice.xlsx", standard_invoice())
    error = assert_rejected(factory, settings, path, ErrorCode.SHEETS_MISMATCH)
    assert error.params == {"missing": "DPD import, Sheet1", "unexpected": "1"}


def test_extra_sheet_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_order_book(
        tmp_path / "b.xlsx", standard_orders(), standard_products(), extra_sheet="Notes"
    )
    error = assert_rejected(factory, settings, path, ErrorCode.SHEETS_MISMATCH)
    assert error.params == {"missing": "-", "unexpected": "3"}  # the third sheet


def test_repeated_article_in_the_master_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    master = [*standard_products(), product("TS-BETA30", 56, 56, 20, 20.6)]
    path = write_order_book(tmp_path / "b.xlsx", standard_orders(), master)
    error = assert_rejected(factory, settings, path, ErrorCode.DUPLICATE_ARTICLE)
    # The fourth article of the master, under its heading: row 5.
    assert error.params == {"row": 5}


def test_negative_weight_is_refused(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [order("REF-100", "TS-ALPHA50", weight=-14)]
    path = write_order_book(tmp_path / "b.xlsx", rows, standard_products())
    error = assert_rejected(factory, settings, path, ErrorCode.VALUE_INVALID)
    assert error.params == {"column": "Parcel weight", "row": 2}


def test_country_that_is_not_a_code_is_refused(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [order("REF-100", "TS-ALPHA50", country="France")]
    path = write_order_book(tmp_path / "b.xlsx", rows, standard_products())
    error = assert_rejected(factory, settings, path, ErrorCode.VALUE_INVALID)
    assert error.params == {"column": "Recipient Country", "row": 2}


def test_r023i_order_formula_without_a_saved_value_rejects_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [order("REF-100", "TS-ALPHA50", weight="=VLOOKUP(U2,Sheet1!C:G,5,FALSE)")]
    path = write_order_book(tmp_path / "b.xlsx", rows, standard_products())
    error = assert_rejected(factory, settings, path, ErrorCode.FORMULA_WITHOUT_VALUE)
    assert error.params == {"sheet": 1, "row": 2}  # "DPD import", the first sheet


# --- duplicates and journal ------------------------------------------------------------------


def test_r027_same_order_file_twice_changes_nothing(
    factory: sessionmaker[Session], settings: Settings, book: Path
) -> None:
    first = import_company_orders(factory, settings, book, DAY_NAME)
    again = import_company_orders(factory, settings, book, "All orders 07.08.2026.xlsx")
    assert (again.duplicate, again.import_file_id) == (True, first.import_file_id)
    assert (again.rows, again.products, again.skipped_rows) == (3, 3, 2)
    assert len(orders(factory)) == 3


def test_r042_accepted_order_file_is_journaled_for_people(
    factory: sessionmaker[Session], settings: Settings, book: Path
) -> None:
    run(factory, settings, book)
    assert journal(factory) == [
        "Импортирован файл заказов за 2026-08-06: заказов 3, товаров в справочнике 3, "
        "из них с подозрительными габаритами 1; пропущено строк без заказа 2"
    ]


def test_r037_failed_order_import_leaves_no_recipient_data_in_the_log(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [order("REF-100", "TS-ALPHA50", weight="Anna Fikcyjna")]
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(SafeFormatter())
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        with pytest.raises(AppError):
            run(factory, settings, write_order_book(tmp_path / "b.xlsx", rows, standard_products()))
    finally:
        root.removeHandler(handler)
    output = stream.getvalue()
    assert "import.rejected" in output
    assert "Fikcyjna" not in output
    assert json.loads(output.strip().splitlines()[-1])["error_code"] == "E2011"


# --- real-file shapes ------------------------------------------------------------------------

# The real order sheets carry an Excel 2010 data-validation list (the DPD/GLS choice). openpyxl
# warns that it drops it; the warning says nothing about the values read.
DATA_VALIDATION_EXTENSION = (
    '<extLst><ext uri="{CCE6A557-97BC-4b89-ADB6-D9C93CAAB3DF}" '
    'xmlns:x14="http://schemas.microsoft.com/office/spreadsheetml/2009/9/main">'
    '<x14:dataValidations count="1" '
    'xmlns:xm="http://schemas.microsoft.com/office/excel/2006/main">'
    '<x14:dataValidation type="list" allowBlank="1"><x14:formula1><xm:f>Sheet1!$A$2:$A$4</xm:f>'
    "</x14:formula1><xm:sqref>N2:N100</xm:sqref></x14:dataValidation></x14:dataValidations>"
    "</ext></extLst>"
)


def test_sheet_with_a_data_validation_extension_is_read(
    factory: sessionmaker[Session], settings: Settings, book: Path, tmp_path: Path
) -> None:
    target = tmp_path / "validated.xlsx"
    with zipfile.ZipFile(book) as source, zipfile.ZipFile(target, "w") as patched:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                text = data.decode("utf-8")
                assert "</worksheet>" in text
                patched_text = text.replace(
                    "</worksheet>", DATA_VALIDATION_EXTENSION + "</worksheet>"
                )
                data = patched_text.encode("utf-8")
            patched.writestr(item, data)
    result = import_company_orders(factory, settings, target, DAY_NAME)
    assert (result.rows, result.products) == (3, 3)


# --- DPD Guarantee (R099) --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "stored"),
    [
        ("T", True),
        (" t ", True),
        ("N", False),  # the file's own drop-down offers T and N: Tak / Nie
        ("n", False),
        (None, False),
        ("   ", False),  # blank or spaces only count as empty (owner, 24.09.2026)
        ("	", False),
    ],
)
def test_r099_dpd_guarantee_mark_is_read(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    value: object,
    stored: bool,
) -> None:
    rows = [order("REF-100", "TS-ALPHA50", guarantee=value)]
    run(factory, settings, write_order_book(tmp_path / "b.xlsx", rows, standard_products()))
    assert [item.dpd_guarantee for item in orders(factory)] == [stored]


# Anything outside the drop-down would have to be guessed, so it is refused.
@pytest.mark.parametrize("value", ["X", "yes", 1, True, False])
def test_r099_unknown_dpd_guarantee_mark_is_refused(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, value: object
) -> None:
    rows = [order("REF-100", "TS-ALPHA50", guarantee=value)]
    path = write_order_book(tmp_path / "b.xlsx", rows, standard_products())
    error = assert_rejected(factory, settings, path, ErrorCode.VALUE_INVALID)
    assert error.params == {"column": "DPD Guarantee", "row": 2}
