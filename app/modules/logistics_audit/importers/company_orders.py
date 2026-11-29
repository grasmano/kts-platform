"""Daily order workbook parser: the product master and the orders (R016-R024i; D03, D06, D07).

A daily file has two sheets. ``Sheet1`` is the product master: dimensions and gross weight per
article. ``DPD import`` is the carrier upload template, one row per order, whose weight and size
columns are VLOOKUPs into the master by ``Ref. no. 2`` (the article, D07). Everything is parsed
in memory, so a fatal error never leaves a partial import behind.
"""

import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, Inexact, localcontext
from pathlib import Path
from typing import Any

from openpyxl.cell.cell import ERROR_CODES
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.workbook import (
    Row,
    check_columns,
    ensure_formulas_have_values,
    is_blank,
    open_workbook,
    sheet_rows,
    to_decimal,
    to_text,
)
from app.modules.logistics_audit.models import DaySource, ServiceKind

# The order sheet is the DPD upload template; its folder belongs to that carrier (R030).
CARRIER = "dpd"
ORDERS_SHEET = "DPD import"
PRODUCTS_SHEET = "Sheet1"

ORDER_COLUMNS: tuple[str, ...] = (
    "Recipient Name / Company",
    "Recipient Street",
    "Recipient Country",
    "Recipient City",
    "Recipient Postal code",
    "Recipient First and last name",
    "Recipient E-mail",
    "Recipient Phone number",
    "Sender Company",
    "Sender Street",
    "Sender City",
    "Sender Country",
    "INT/DOM",
    "DPD/GLS",
    "Sender Postal code",
    "Sender First and last name",
    "Sender E-mail",
    "Sender Phone number",
    "Content",
    "Ref. no. 1",
    "Ref. no. 2",
    "EAN",
    "Parcel weight",
    "Parcel size x",
    "Parcel size y",
    "Parcel size z",
    "VOLUMETRIC",
    "Cost centre",
    "Customs clearance",
    "Pallet",
    "Documents",
    "Declared value: Currency",
    "Declared value: Value",
    "DPD Guarantee",
    "Tyres",
    "Private address",
    "Cash on delivery: COD amount",
    "Cash on delivery: Currency",
    "Scope",
    "Department Number",
    "ROAD",
    "AIR",
)

# What a person types for an order. A template row prepared in advance has the sender block and
# formulas but none of these, so it is not an order (R024i). Recipient values are only tested
# for presence here; they are never kept.
ORDER_PRESENCE_COLUMNS: tuple[str, ...] = (
    "Recipient Name / Company",
    "Recipient Street",
    "Recipient Country",
    "Recipient City",
    "Recipient Postal code",
    "Recipient First and last name",
    "Recipient E-mail",
    "Recipient Phone number",
    "Ref. no. 1",
    "Ref. no. 2",
)

# Named columns of the master. Column B has no header; column K, when present, holds the book's
# volumetric weight and has no header either (D06).
PRODUCT_COLUMNS: tuple[str, ...] = (
    "T",
    "ARTICLE_NUMBER",
    "Length",
    "Width",
    "Height",
    "Gross_weight",
    "Content",
    "EAN",
)
# Column T holds a short side list (the DPD/GLS choices), not product data.
PRODUCT_DATA_COLUMNS = PRODUCT_COLUMNS[1:]
BOOK_VOLUMETRIC_POSITION = 10  # column K
# The book's own formula for column K (and for VOLUMETRIC in the order sheet) is
# L * W * H / 5000. It is a property of the customer's workbook, used only to check that the
# dimensions are read as the book reads them. The carrier's divisors are tariff-profile data
# (R058) and are not this value.
BOOK_VOLUMETRIC_DIVISOR = Decimal(5000)
CUBIC_CM_PER_CUBIC_DM = Decimal(1000)

ORDER_KINDS = {"DOM": ServiceKind.DOMESTIC, "INT": ServiceKind.INTERNATIONAL}
# The drop-down for service columns in the order sheet lists Sheet1!A1:A2: "T" and "N" (D24).
SERVICE_CHOICES = {"T": True, "N": False}
DAY_IN_NAME = re.compile(r"(?<!\d)(\d{2})\.(\d{2})\.(\d{4})(?!\d)")
CORE_PROPERTIES = "docProps/core.xml"
# The part holds a dozen short elements; anything longer is not read.
CORE_PROPERTIES_LIMIT = 64 * 1024
SAVED_AT = re.compile(r"<dcterms:modified\b[^>]*>\s*([^<\s]+)\s*</dcterms:modified>")
COUNTRY_CODE = re.compile(r"[A-Z]{2}")
MEASURE_PLACES = 6
# Lengths of the text columns that hold these values (app/models.py).
REFERENCE_LENGTH = 128
EAN_LENGTH = 32
POSTAL_CODE_LENGTH = 16
CODE_LENGTH = 32


@dataclass
class ParsedProduct:
    article_number: str
    ean: str | None
    length_cm: Decimal | None
    width_cm: Decimal | None
    height_cm: Decimal | None
    gross_weight: Decimal | None
    book_volumetric_weight: Decimal | None
    volumetric_matches_book: bool | None
    implausible_dimensions: bool
    source_row: int


@dataclass
class ParsedOrder:
    carrier: str | None
    customer_ref: str | None
    sku: str | None
    ean: str | None
    destination_country: str | None
    postal_code: str | None
    service_kind: ServiceKind
    parcel_weight: Decimal | None
    length_cm: Decimal | None
    width_cm: Decimal | None
    height_cm: Decimal | None
    dpd_guarantee: bool
    source_row: int


@dataclass
class ParsedOrderBook:
    day: date
    day_source: DaySource
    products: list[ParsedProduct]
    orders: list[ParsedOrder]
    skipped_rows: int

    @property
    def flagged_products(self) -> int:
        return sum(1 for item in self.products if item.implausible_dimensions)


def day_in_name(original_name: str) -> date | None:
    """Exactly one valid DD.MM.YYYY in the name, the surest source of the day; else None."""
    found = DAY_IN_NAME.findall(original_name)
    if len(found) != 1:
        return None
    day, month, year = (int(part) for part in found[0])
    try:
        return date(year, month, day)
    except ValueError:
        return None


def saved_day(path: Path) -> date | None:
    """The day the workbook records as last saved (docProps/core.xml), or None.

    Read from the file itself rather than through openpyxl, which puts the current time in place
    of a missing date. The value is taken by a pattern, not by an XML parser; the part is read
    only up to a small limit, after the intake has checked the archive (R033).
    """
    try:
        with zipfile.ZipFile(path) as archive, archive.open(CORE_PROPERTIES) as part:
            text = part.read(CORE_PROPERTIES_LIMIT).decode("utf-8", errors="replace")
    except (KeyError, OSError, zipfile.BadZipFile):
        return None
    found = SAVED_AT.search(text)
    if found is None:
        return None
    try:
        return datetime.fromisoformat(found.group(1).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def order_file_day(path: Path, original_name: str, today: date) -> tuple[date, DaySource]:
    """The day an order file covers (R017; owner, 28.09.2026).

    The files carry no date among their data. The name is the surest source; a file of any name
    is still accepted, dated by when the book was last saved, or else by the day of loading.
    The source is kept with the file, so the day journal can tell an approximate day (R019).
    Only a few days' error is possible, and linking tolerates it: an order and a shipment are
    matched within a window of days (R056).
    """
    named = day_in_name(original_name)
    if named is not None:
        return named, DaySource.NAME
    saved = saved_day(path)
    if saved is not None:
        return saved, DaySource.WORKBOOK
    return today, DaySource.IMPORTED


def parse_order_book(
    path: Path, settings: Settings, original_name: str, today: date
) -> ParsedOrderBook:
    # Sheets first: a file of the wrong kind gets the plainest explanation.
    with open_workbook(path, settings) as workbook:
        _check_sheets(workbook.sheetnames)
    ensure_formulas_have_values(path, settings)
    with open_workbook(path, settings) as workbook:
        products = _products(workbook[PRODUCTS_SHEET], settings)
        orders, skipped = _orders(workbook[ORDERS_SHEET], settings)
    day, source = order_file_day(path, original_name, today)
    return ParsedOrderBook(
        day=day, day_source=source, products=products, orders=orders, skipped_rows=skipped
    )


def _check_sheets(names: list[str]) -> None:
    expected = (ORDERS_SHEET, PRODUCTS_SHEET)
    missing = [name for name in expected if name not in names]
    # An unexpected sheet is named by its number, not by its name, which comes from the file.
    unexpected = [str(number) for number, name in enumerate(names, 1) if name not in expected]
    if missing or unexpected:
        raise AppError(
            ErrorCode.SHEETS_MISMATCH,
            missing=", ".join(missing) or "-",
            unexpected=", ".join(unexpected) or "-",
        )


Cell = Callable[[Row, str], Any]


def _cell_reader(index: dict[str, int]) -> Cell:
    def cell(values: Row, column: str) -> Any:
        position = index[column]
        return values[position] if position < len(values) else None

    return cell


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _is_error(value: Any) -> bool:
    return isinstance(value, str) and value.strip() in ERROR_CODES


def _text(value: Any, limit: int, column: str, row: int) -> str | None:
    """Text of a cell; an Excel error such as #N/A from a failed lookup counts as no value."""
    if _is_error(value):
        return None
    text = to_text(value)
    if text is not None and len(text) > limit:
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
    return text


def _measure(value: Any, column: str, row: int) -> Decimal | None:
    if value is None:
        return None
    number = to_decimal(value, MEASURE_PLACES, column, row)
    if number < 0:
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
    return number


def _looked_up_measure(value: Any, column: str, row: int) -> Decimal | None:
    """A measure filled by VLOOKUP: #N/A means the article is not in the master."""
    return None if _is_error(value) else _measure(value, column, row)


def _products(sheet: ReadOnlyWorksheet, settings: Settings) -> list[ParsedProduct]:
    products: list[ParsedProduct] = []
    seen: set[str] = set()
    with sheet_rows(sheet, settings) as rows:
        _, header = next(rows, (0, ()))
        index = check_columns(header, PRODUCT_COLUMNS)
        cell = _cell_reader(index)
        has_book_figure = (
            len(header) > BOOK_VOLUMETRIC_POSITION
            and to_text(header[BOOK_VOLUMETRIC_POSITION]) is None
        )
        for number, values in rows:
            book_value = (
                values[BOOK_VOLUMETRIC_POSITION]
                if has_book_figure and len(values) > BOOK_VOLUMETRIC_POSITION
                else None
            )
            if book_value is None and all(
                _is_empty(cell(values, column)) for column in PRODUCT_DATA_COLUMNS
            ):
                continue
            article = _text(
                cell(values, "ARTICLE_NUMBER"), REFERENCE_LENGTH, "ARTICLE_NUMBER", number
            )
            if article is None:
                raise AppError(ErrorCode.VALUE_INVALID, column="ARTICLE_NUMBER", row=number)
            if article in seen:
                # The row, not the article: a cell may hold anything (SECURITY_BASELINE §1.4).
                raise AppError(ErrorCode.DUPLICATE_ARTICLE, row=number)
            seen.add(article)
            products.append(_product(values, cell, number, article, book_value, settings))
    return products


def _product(
    values: Row, cell: Cell, number: int, article: str, book_value: Any, settings: Settings
) -> ParsedProduct:
    length = _measure(cell(values, "Length"), "Length", number)
    width = _measure(cell(values, "Width"), "Width", number)
    height = _measure(cell(values, "Height"), "Height", number)
    gross = _measure(cell(values, "Gross_weight"), "Gross_weight", number)
    book = _measure(book_value, "K", number)
    matches: bool | None = None
    implausible = False
    if length is not None and width is not None and height is not None:
        # Every value has at most six decimals and twelve digits, so the volume and its
        # division by 5000 are exact at this precision; Inexact makes that a checked fact.
        with localcontext() as context:
            context.prec = 60
            context.traps[Inexact] = True
            volume = length * width * height
            if book is not None:
                matches = volume / BOOK_VOLUMETRIC_DIVISOR == book
        implausible = implausible_measures(
            length, width, height, gross, settings.implausible_density_kg_per_dm3
        )
    return ParsedProduct(
        article_number=article,
        ean=_text(cell(values, "EAN"), EAN_LENGTH, "EAN", number),
        length_cm=length,
        width_cm=width,
        height_cm=height,
        gross_weight=gross,
        book_volumetric_weight=book,
        volumetric_matches_book=matches,
        implausible_dimensions=implausible,
        source_row=number,
    )


def implausible_measures(
    length: Decimal, width: Decimal, height: Decimal, gross: Decimal | None, threshold: Decimal
) -> bool:
    """A zero side, or a box denser than ``threshold`` kg/dm3 (R016).

    One rule for the product master at import and for whatever measures the weight audit uses.
    Density is compared as gross * 1000 > threshold * volume, free of division.
    """
    if min(length, width, height) <= 0:
        return True
    return gross is not None and gross * CUBIC_CM_PER_CUBIC_DM > threshold * (
        length * width * height
    )


def _orders(sheet: ReadOnlyWorksheet, settings: Settings) -> tuple[list[ParsedOrder], int]:
    orders: list[ParsedOrder] = []
    skipped = 0
    with sheet_rows(sheet, settings) as rows:
        _, header = next(rows, (0, ()))
        index = check_columns(header, ORDER_COLUMNS)
        cell = _cell_reader(index)
        for number, values in rows:
            if is_blank(values) or all(
                _is_empty(cell(values, column)) for column in ORDER_PRESENCE_COLUMNS
            ):
                skipped += 1
                continue
            orders.append(_order(values, cell, number))
    return orders, skipped


def _order(values: Row, cell: Cell, number: int) -> ParsedOrder:
    """Only whitelisted fields reach the result; recipient details never do (R021i)."""
    carrier = _text(cell(values, "DPD/GLS"), CODE_LENGTH, "DPD/GLS", number)
    kind = _text(cell(values, "INT/DOM"), CODE_LENGTH, "INT/DOM", number)
    return ParsedOrder(
        carrier=carrier.lower() if carrier else None,
        customer_ref=_text(cell(values, "Ref. no. 1"), REFERENCE_LENGTH, "Ref. no. 1", number),
        sku=_text(cell(values, "Ref. no. 2"), REFERENCE_LENGTH, "Ref. no. 2", number),
        ean=_text(cell(values, "EAN"), EAN_LENGTH, "EAN", number),
        destination_country=_country(cell(values, "Recipient Country"), number),
        postal_code=_text(
            cell(values, "Recipient Postal code"),
            POSTAL_CODE_LENGTH,
            "Recipient Postal code",
            number,
        ),
        service_kind=ORDER_KINDS.get((kind or "").upper(), ServiceKind.UNKNOWN),
        parcel_weight=_looked_up_measure(cell(values, "Parcel weight"), "Parcel weight", number),
        length_cm=_looked_up_measure(cell(values, "Parcel size x"), "Parcel size x", number),
        width_cm=_looked_up_measure(cell(values, "Parcel size y"), "Parcel size y", number),
        height_cm=_looked_up_measure(cell(values, "Parcel size z"), "Parcel size z", number),
        dpd_guarantee=_mark(cell(values, "DPD Guarantee"), "DPD Guarantee", number),
        source_row=number,
    )


def _mark(value: Any, column: str, row: int) -> bool:
    """A service choice from the file's own drop-down, T or N (Tak / Nie), or blank (R099).

    Blank and spaces only mean no, as the owner decided on 24.09.2026. Anything outside the
    drop-down, Excel booleans included, is refused: its meaning would have to be guessed.
    """
    if _is_empty(value):
        return False
    if isinstance(value, str):
        choice = value.strip().upper()
        if choice in SERVICE_CHOICES:
            return SERVICE_CHOICES[choice]
    raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)


def _country(value: Any, row: int) -> str | None:
    """A two-letter code; anything else is refused rather than kept as a guess."""
    text = to_text(value)
    if text is None:
        return None
    code = text.upper()
    if not COUNTRY_CODE.fullmatch(code):
        raise AppError(ErrorCode.VALUE_INVALID, column="Recipient Country", row=row)
    return code
