"""Price-list CSV exchange format, versions 1 and 2 (docs/TARIFF_FORMAT.md; R067, R070, R077).

One row is one priced line: a weight band or a fixed fee of one invoice charge type. The version
columns repeat on every row, so the file stays a single plain table that Excel opens and saves;
they must agree across rows. Numbers are written with a dot and never carry more decimals than
their column holds: a value that would need rounding is refused, not rounded.

Version 2 adds the destination ``country`` of a weight band, as the international discount card
prices each country separately. The card prints no base price, so in version 2 the base may be
left empty; the arithmetic is then not checkable and the printed price after discount is what
the invoice is compared with. The last band of a country may have no upper bound: the real
invoice bills parcels above the card's last band at it, plus the technical-limit charge (D33).

Nothing here decides a price for an invoice line. The parser only proves that the file is
complete and that the price list's own arithmetic holds where it can be checked.
"""

import csv
import hashlib
import io
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from pathlib import Path

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.dpd_invoice import CARRIER, KNOWN_CHARGE_TYPES
from app.modules.logistics_audit.importers.workbook import check_columns
from app.modules.logistics_audit.models import ChargeScope, ServiceKind, TariffBasis, TariffRounding

SUPPORTED_FORMATS = (1, 2)

VERSION_COLUMNS = (
    "format_version",
    "carrier",
    "service_kind",
    "label",
    "valid_from",
    "rounding",
    "source_name",
    "source_sha256",
    "prepared_by",
    "prepared_on",
)
RULE_COLUMNS = (
    "charge_type",
    "basis",
    "scope",
    "weight_from_kg",
    "weight_to_kg",
    "base_price",
    "discount_percent",
    "list_price",
    "currency",
)
COLUMNS = VERSION_COLUMNS + RULE_COLUMNS
COLUMNS_V2 = (*COLUMNS, "country")

# The header is row 1 and the first price row is row 2, as a spreadsheet numbers them.
FIRST_ROW = 2

SERVICE_KINDS = frozenset({ServiceKind.DOMESTIC.value, ServiceKind.INTERNATIONAL.value})
CURRENCIES = frozenset({"PLN", "EUR"})

# Plain digits and a dot only: no sign, exponent, thousands separator or decimal comma.
AMOUNT = re.compile(r"\d{1,9}(\.\d{1,2})?")
WEIGHT = re.compile(r"\d{1,5}(\.\d{1,6})?")
PERCENT = re.compile(r"\d{1,3}(\.\d{1,4})?")
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
SHA256 = re.compile(r"[0-9a-f]{64}")
COUNTRY = re.compile(r"[A-Z]{2}")
POSITIVE_INTEGER = re.compile(r"[1-9]\d{0,3}")

GROSZ = Decimal("0.01")
HUNDRED = Decimal(100)
ZERO = Decimal(0)


@dataclass(frozen=True)
class ParsedRule:
    charge_type: str
    basis: TariffBasis
    scope: ChargeScope
    weight_from: Decimal | None
    # None: the last band of a country, open upwards (format 2 only).
    weight_to: Decimal | None
    # None: the source prints no base price (format 2 only); the arithmetic is not checkable.
    base_price: Decimal | None
    discount_percent: Decimal
    list_price: Decimal
    currency: str
    # Destination country of a weight band (format 2); None for a price valid everywhere.
    country: str | None
    source_row: int


@dataclass(frozen=True)
class ParsedHeader:
    """The version columns, the same on every row."""

    format_version: int
    carrier: str
    service_kind: str
    label: str
    valid_from: date
    rounding: TariffRounding
    source_name: str
    source_sha256: str
    prepared_by: str
    prepared_on: date


@dataclass(frozen=True)
class ParsedTariff:
    header: ParsedHeader
    csv_sha256: str
    rules: tuple[ParsedRule, ...]


def parse_tariff(path: Path, settings: Settings) -> ParsedTariff:
    """Read and check a price-list file, or raise AppError naming the first problem found."""
    size = path.stat().st_size
    if size > settings.max_upload_bytes:
        raise AppError(
            ErrorCode.FILE_TOO_LARGE,
            size_mb=_megabytes(size),
            limit_mb=_megabytes(settings.max_upload_bytes),
        )
    data = path.read_bytes()
    rows = _rows(data)
    names = tuple(rows[0]) if rows else ()
    body = [
        (number, row)
        for number, row in enumerate(rows[1:], start=FIRST_ROW)
        if any(cell.strip() for cell in row)
    ]
    # The format of the first row decides which columns the header must have.
    fmt = _format(names, body)
    index = check_columns(names, COLUMNS_V2 if fmt == 2 else COLUMNS)
    if len(body) > settings.max_rows:
        raise AppError(ErrorCode.TOO_MANY_ROWS, limit=settings.max_rows)
    if not body:
        raise AppError(ErrorCode.TARIFF_EMPTY)

    records = [(number, _cells(row, index, number)) for number, row in body]
    first_number, first = records[0]
    header = _header(first, first_number, fmt)
    rules = []
    for number, cells in records:
        for column in VERSION_COLUMNS:
            if cells[column] != first[column]:
                raise AppError(ErrorCode.TARIFF_VERSION_MIXED, column=column, row=number)
        rules.append(_rule(cells, number, fmt))
    _check_charges(rules)
    return ParsedTariff(
        header=header, csv_sha256=hashlib.sha256(data).hexdigest(), rules=tuple(rules)
    )


def _megabytes(size: int) -> str:
    return f"{size / (1024 * 1024):.1f}"


def _rows(data: bytes) -> list[list[str]]:
    try:
        # Excel's "CSV UTF-8" starts with a byte-order mark; utf-8-sig drops it.
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise AppError(ErrorCode.TARIFF_UNREADABLE) from exc
    if "\x00" in text:
        raise AppError(ErrorCode.TARIFF_UNREADABLE)
    try:
        return list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as exc:
        raise AppError(ErrorCode.TARIFF_UNREADABLE) from exc


def _cells(row: list[str], index: dict[str, int], number: int) -> dict[str, str]:
    width = max(index.values()) + 1
    for position in range(width, len(row)):
        if row[position].strip():
            # A value right of the last column has no name; its position is what a person
            # can find in the file.
            raise AppError(ErrorCode.VALUE_INVALID, column=f"#{position + 1}", row=number)
    return {
        name: row[position].strip() if position < len(row) else ""
        for name, position in index.items()
    }


def _format(names: tuple[str, ...], body: list[tuple[int, list[str]]]) -> int:
    """The format version of the first row; a file without rows is judged by its header."""
    stripped = [name.strip() for name in names]
    if not body or "format_version" not in stripped:
        return 2 if "country" in stripped else 1
    number, row = body[0]
    position = stripped.index("format_version")
    found = row[position].strip() if position < len(row) else ""
    if not POSITIVE_INTEGER.fullmatch(found):
        raise AppError(ErrorCode.VALUE_INVALID, column="format_version", row=number)
    if int(found) not in SUPPORTED_FORMATS:
        raise AppError(
            ErrorCode.TARIFF_FORMAT_UNSUPPORTED,
            found=found,
            supported=", ".join(str(item) for item in SUPPORTED_FORMATS),
        )
    return int(found)


def _header(cells: dict[str, str], row: int, fmt: int) -> ParsedHeader:
    def text(column: str, limit: int) -> str:
        value = cells[column]
        if not value or len(value) > limit:
            raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
        return value

    def one_of(column: str, allowed: frozenset[str]) -> str:
        if cells[column] not in allowed:
            raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
        return cells[column]

    if cells["carrier"] != CARRIER:
        raise AppError(ErrorCode.VALUE_INVALID, column="carrier", row=row)
    digest = cells["source_sha256"].lower()
    if not SHA256.fullmatch(digest):
        raise AppError(ErrorCode.VALUE_INVALID, column="source_sha256", row=row)
    return ParsedHeader(
        format_version=fmt,
        carrier=CARRIER,
        service_kind=one_of("service_kind", SERVICE_KINDS),
        label=text("label", 64),
        valid_from=_day(cells, "valid_from", row),
        rounding=_choice(cells, "rounding", row, TariffRounding),
        source_name=text("source_name", 255),
        source_sha256=digest,
        prepared_by=text("prepared_by", 128),
        prepared_on=_day(cells, "prepared_on", row),
    )


def _rule(cells: dict[str, str], row: int, fmt: int) -> ParsedRule:
    charge = cells["charge_type"]
    if not charge:
        raise AppError(ErrorCode.VALUE_INVALID, column="charge_type", row=row)
    if charge not in KNOWN_CHARGE_TYPES:
        # A rule that no invoice line can ever match would silently check nothing (R013).
        raise AppError(ErrorCode.TARIFF_CHARGE_UNKNOWN, charge=charge, row=row)
    basis = _choice(cells, "basis", row, TariffBasis)
    scope = _choice(cells, "scope", row, ChargeScope)
    if cells["currency"] not in CURRENCIES:
        raise AppError(ErrorCode.VALUE_INVALID, column="currency", row=row)
    weight_from, weight_to = _weights(cells, row, basis, fmt)
    country = _country(cells, row, basis, fmt)
    base = (
        None if fmt == 2 and not cells["base_price"] else _number(cells, "base_price", row, AMOUNT)
    )
    discount = _number(cells, "discount_percent", row, PERCENT)
    if discount >= HUNDRED:
        raise AppError(ErrorCode.VALUE_INVALID, column="discount_percent", row=row)
    listed = _number(cells, "list_price", row, AMOUNT)
    if base is not None:
        _check_arithmetic(cells, row, base, discount, listed)
    return ParsedRule(
        charge_type=charge,
        basis=basis,
        scope=scope,
        weight_from=weight_from,
        weight_to=weight_to,
        base_price=base,
        discount_percent=discount,
        list_price=listed,
        currency=cells["currency"],
        country=country,
        source_row=row,
    )


def _weights(
    cells: dict[str, str], row: int, basis: TariffBasis, fmt: int
) -> tuple[Decimal | None, Decimal | None]:
    if basis is TariffBasis.FLAT:
        for column in ("weight_from_kg", "weight_to_kg"):
            if cells[column]:
                raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
        return None, None
    lower = _number(cells, "weight_from_kg", row, WEIGHT)
    if fmt == 2 and not cells["weight_to_kg"]:
        # Open upwards; whether it is the last band is checked with the other bands.
        return lower, None
    upper = _number(cells, "weight_to_kg", row, WEIGHT)
    if upper <= lower:
        raise AppError(ErrorCode.VALUE_INVALID, column="weight_to_kg", row=row)
    return lower, upper


def _country(cells: dict[str, str], row: int, basis: TariffBasis, fmt: int) -> str | None:
    """A band of format 2 names its destination country; a fixed fee is the same everywhere."""
    if fmt == 1:
        return None
    value = cells["country"]
    if basis is TariffBasis.FLAT:
        if value:
            raise AppError(ErrorCode.VALUE_INVALID, column="country", row=row)
        return None
    if not COUNTRY.fullmatch(value):
        raise AppError(ErrorCode.VALUE_INVALID, column="country", row=row)
    return value


def _check_arithmetic(
    cells: dict[str, str], row: int, base: Decimal, discount: Decimal, listed: Decimal
) -> None:
    """The printed price must be base less discount, rounded to a grosz in either direction.

    Which direction the list itself rounds is not guessed: the real domestic offer prints the
    same discounted price rounded down in one table and up in another (D28). The version's own
    rounding policy decides what is expected of an invoice, not of the list.
    """
    exact = base * (HUNDRED - discount) / HUNDRED
    allowed = {exact.quantize(GROSZ, ROUND_FLOOR), exact.quantize(GROSZ, ROUND_CEILING)}
    if listed not in allowed:
        raise AppError(
            ErrorCode.TARIFF_PRICE_MISMATCH,
            row=row,
            base=cells["base_price"],
            discount=cells["discount_percent"],
            listed=cells["list_price"],
            exact=_shown(exact),
        )


def _check_charges(rules: list[ParsedRule]) -> None:
    """Each charge has one basis, scope and currency; the bands of each of its countries run
    from 0 without a gap, and only the last may stay open upwards."""
    by_charge: dict[str, list[ParsedRule]] = {}
    for rule in rules:
        by_charge.setdefault(rule.charge_type, []).append(rule)
    for charge, group in by_charge.items():
        first = group[0]
        for rule in group[1:]:
            same = (rule.basis, rule.scope, rule.currency, rule.country is None) == (
                first.basis,
                first.scope,
                first.currency,
                first.country is None,
            )
            if not same or rule.basis is TariffBasis.FLAT:
                raise AppError(
                    ErrorCode.TARIFF_CHARGE_INCONSISTENT, charge=charge, row=rule.source_row
                )
        if first.basis is not TariffBasis.WEIGHT_BAND:
            continue
        by_country: dict[str | None, list[ParsedRule]] = {}
        for rule in group:
            by_country.setdefault(rule.country, []).append(rule)
        for bands in by_country.values():
            _check_bands(charge, bands)


def _check_bands(charge: str, bands: list[ParsedRule]) -> None:
    expected: Decimal | None = ZERO
    ordered = sorted(bands, key=lambda item: (item.weight_from or ZERO, item.source_row))
    for position, rule in enumerate(ordered):
        assert rule.weight_from is not None
        if rule.weight_to is None and position < len(ordered) - 1:
            # An open band leaves nothing above it for the next one.
            raise AppError(ErrorCode.VALUE_INVALID, column="weight_to_kg", row=rule.source_row)
        if rule.weight_from != expected:
            raise AppError(
                ErrorCode.TARIFF_BANDS_BROKEN,
                charge=charge,
                row=rule.source_row,
                expected=str(expected),
                found=str(rule.weight_from),
            )
        expected = rule.weight_to


def _number(cells: dict[str, str], column: str, row: int, pattern: re.Pattern[str]) -> Decimal:
    value = cells[column]
    if not pattern.fullmatch(value):
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row)
    return Decimal(value)


def _day(cells: dict[str, str], column: str, row: int) -> date:
    value = cells[column]
    try:
        if not ISO_DAY.fullmatch(value):
            raise ValueError(value)
        return date.fromisoformat(value)
    except ValueError as exc:
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row) from exc


def _choice[T](cells: dict[str, str], column: str, row: int, kind: Callable[[str], T]) -> T:
    try:
        return kind(cells[column])
    except ValueError as exc:
        raise AppError(ErrorCode.VALUE_INVALID, column=column, row=row) from exc


def _shown(value: Decimal) -> str:
    """At least the two decimals of money, more only when the value has them."""
    normal = value.normalize()
    exponent = normal.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        return str(value.quantize(GROSZ))
    return str(normal)
