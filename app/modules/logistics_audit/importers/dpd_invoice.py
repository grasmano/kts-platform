"""DPD invoice workbook parser (R010-R015; D01, D02, D04, D05, D18, D20).

The export is not a flat list: a header row (``Total_Price`` filled) carries the shipment and its
base charge, detail rows carry further charges. Rows are grouped by ``Consignment_No`` only. The
parser holds everything in memory and only returns once the whole file has reconciled, so a
fatal error never leaves a partial import behind.
"""

import re
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.workbook import (
    Row,
    check_columns,
    ensure_formulas_have_values,
    is_blank,
    open_workbook,
    sheet_rows,
    to_date,
    to_decimal,
    to_int,
    to_text,
)
from app.modules.logistics_audit.models import ChargeScope, RowKind, ServiceKind

CARRIER = "dpd"

COLUMNS: tuple[str, ...] = (
    "id",
    "Invoice_No",
    "Client_ID_Name",
    "Payer_Name",
    "Sending_Name",
    "Sending_Street",
    "Sending_City",
    "Remarks",
    "Sending_Date",
    "Service_Date",
    "Consignment_No",
    "Primary_Consigment_No",
    "Remarks1",
    "Price",
    "Total_Price",
    "Sending_City/Country_ID",
    "Delivery_City/Country_ID",
    "Type_of_service",
    "Weight",
    "No_of_parcels",
    "Receiver_name",
    "Receiver_City",
    "Receiver_Street",
    "Flat_Number",
    "Payer_No",
    "Client_ID",
)

SERVICE_KINDS = {
    "Forwarding services": ServiceKind.INTERNATIONAL,
    "Domestic services": ServiceKind.DOMESTIC,
}

# Charge types seen across eight real invoices, 31.05-15.09.2026 (docs/DATA_FINDINGS.md). A type
# outside this list is imported with is_known=False, never dropped (R013). Names are matched
# literally: "31,5" keeps its comma.
KNOWN_CHARGE_TYPES = frozenset(
    {
        "Forwarding services",
        "Domestic services",
        "Exceeding the technical limitations",
        "Fuel fee 0-20 kg",
        "Fuel fee 20-31,5 kg",
        "Fuel fee over 31,5 kg",
        "Security charge",
        "Ineffective collection",
        "Zone fee",
        "Energy fee",
        "Road fee",
        "Additional protection",
        "Non-standard parcel",
        "Non-standard parcel 0-31,5 kg",
        "Non-standard parcel over 31,5 kg",
        "DPD guarantee",
        "Collection order",
        "Pickup order via Contact Center",
        "Weighing and weight verification fee",
        "Dodatkowa ochrona ubezpieczeniowa (5 000 zł - 20 000 zł)",
        "Proof of delivery",
        "2nd zone delivery",
        "3rd zone delivery",
        "Additional payment for Domestic services",
        "Wrong/no phone number to recipient",
        "Unsortable shipment fee",
    }
)

# The charge the technical-limit rule looks for (R061).
TECHNICAL_LIMIT_CHARGE = "Exceeding the technical limitations"
PARCEL_SEPARATOR = "||"
COUNTRY_CODE = re.compile(r"[A-Z]{2}")
MONEY_PLACES = 2
MEASURE_PLACES = 6


@dataclass
class ParsedLine:
    charge_type: str
    raw_description: str
    source_consignment_no: str | None
    scope: ChargeScope
    is_header: bool
    is_known: bool
    amount: Decimal
    source_row: int


@dataclass
class ParsedShipment:
    invoice_no: str
    consignment_no: str
    primary_consignment_no: str | None
    client_id: str | None
    payer_no: str | None
    service_date: date | None
    sending_date: date | None
    origin_country: str | None
    destination_country: str | None
    service_kind: ServiceKind
    row_kind: RowKind
    dpd_weight: Decimal | None
    parcel_count: int
    header_price: Decimal
    total_price: Decimal
    customer_ref: str | None
    sku_token: str | None
    content: str | None
    source_row: int
    lines: list[ParsedLine] = field(default_factory=list)


@dataclass
class ParsedInvoice:
    shipments: list[ParsedShipment]
    row_count: int
    unknown_charge_types: frozenset[str]

    @property
    def invoice_nos(self) -> frozenset[str]:
        return frozenset(shipment.invoice_no for shipment in self.shipments)


def split_service(raw: str) -> tuple[str, str | None]:
    """``"Road fee||13699619058345"`` -> ``("Road fee", "13699619058345")``.

    The suffix is a parcel number and is kept as found; it is not compared with Consignment_No,
    because on multi-parcel shipments it legitimately names another parcel (D02).
    """
    if PARCEL_SEPARATOR in raw:
        name, suffix = raw.split(PARCEL_SEPARATOR, 1)
        return name.strip(), suffix.strip() or None
    return raw.strip(), None


def split_remarks(raw: str | None) -> tuple[str | None, str | None, str | None]:
    """``"<reference>;<SKU>;<content>;;;;"`` -> the first three fields, empty ones as None."""
    if raw is None:
        return None, None, None
    parts = [part.strip() or None for part in raw.split(";")]
    parts += [None] * (3 - len(parts))
    return parts[0], parts[1], parts[2]


def country_code(value: object) -> str | None:
    """A two-letter code, or None. Cities and depot codes such as ``WA2`` are dropped (D20)."""
    text = to_text(value)
    return text if text and COUNTRY_CODE.fullmatch(text) else None


def parse_invoice(path: Path, settings: Settings) -> ParsedInvoice:
    ensure_formulas_have_values(path, settings)
    with open_workbook(path, settings) as workbook:
        if len(workbook.worksheets) != 1:
            raise AppError(ErrorCode.SCHEMA_MISMATCH, missing="-", unexpected="-")
        with sheet_rows(workbook.worksheets[0], settings) as rows:
            _, header = next(rows, (0, ()))
            index = check_columns(header, COLUMNS)
            return _build(rows, index)


def _build(rows: Iterator[tuple[int, Row]], index: dict[str, int]) -> ParsedInvoice:
    def cell(values: Row, column: str) -> object:
        position = index[column]
        return values[position] if position < len(values) else None

    shipments: dict[str, ParsedShipment] = {}
    details: dict[str, list[ParsedLine]] = defaultdict(list)
    unknown: set[str] = set()
    row_count = 0

    for number, values in rows:
        if is_blank(values):
            continue
        row_count += 1
        consignment = to_text(cell(values, "Consignment_No"))
        raw_service = to_text(cell(values, "Type_of_service"))
        if consignment is None:
            raise AppError(ErrorCode.VALUE_INVALID, column="Consignment_No", row=number)
        if raw_service is None:
            raise AppError(ErrorCode.VALUE_INVALID, column="Type_of_service", row=number)
        amount = to_decimal(cell(values, "Price"), MONEY_PLACES, "Price", number)
        charge_type, parcel = split_service(raw_service)
        is_header = cell(values, "Total_Price") is not None
        line = ParsedLine(
            charge_type=charge_type,
            raw_description=raw_service,
            source_consignment_no=parcel,
            scope=ChargeScope.PARCEL if parcel else ChargeScope.SHIPMENT,
            is_header=is_header,
            is_known=charge_type in KNOWN_CHARGE_TYPES,
            amount=amount,
            source_row=number,
        )
        if not line.is_known:
            unknown.add(charge_type)

        if not is_header:
            details[consignment].append(line)
            continue
        # Errors name rows, never cell values: a cell may hold anything (SECURITY_BASELINE §1.4).
        if consignment in shipments:
            raise AppError(ErrorCode.GROUPING_BROKEN, row=number)
        shipments[consignment] = _header(values, cell, number, consignment, charge_type, line)

    for consignment, lines in details.items():
        if consignment not in shipments:
            raise AppError(ErrorCode.GROUPING_BROKEN, row=lines[0].source_row)
        shipments[consignment].lines.extend(lines)

    for shipment in shipments.values():
        actual = sum((line.amount for line in shipment.lines), Decimal(0))
        if actual != shipment.total_price:
            raise AppError(
                ErrorCode.TOTALS_MISMATCH,
                row=shipment.source_row,
                actual=f"{actual:.2f}",
                expected=f"{shipment.total_price:.2f}",
            )

    stored_lines = sum(len(shipment.lines) for shipment in shipments.values())
    if stored_lines != row_count:  # pragma: no cover - guards the grouping logic itself
        raise AppError(ErrorCode.GROUPING_BROKEN, row="-")

    return ParsedInvoice(
        shipments=list(shipments.values()),
        row_count=row_count,
        unknown_charge_types=frozenset(unknown),
    )


def _header(
    values: Row,
    cell: Callable[[Row, str], object],
    number: int,
    consignment: str,
    charge_type: str,
    line: ParsedLine,
) -> ParsedShipment:
    invoice_no = to_text(cell(values, "Invoice_No"))
    if invoice_no is None:
        raise AppError(ErrorCode.VALUE_INVALID, column="Invoice_No", row=number)
    weight = cell(values, "Weight")
    parcels = to_int(cell(values, "No_of_parcels"), "No_of_parcels", number)
    if parcels < 0:
        raise AppError(ErrorCode.VALUE_INVALID, column="No_of_parcels", row=number)
    service_kind = SERVICE_KINDS.get(charge_type, ServiceKind.UNKNOWN)
    customer_ref, sku, content = split_remarks(to_text(cell(values, "Remarks1")))
    return ParsedShipment(
        invoice_no=invoice_no,
        consignment_no=consignment,
        primary_consignment_no=to_text(cell(values, "Primary_Consigment_No")),
        client_id=to_text(cell(values, "Client_ID")),
        payer_no=to_text(cell(values, "Payer_No")),
        service_date=to_date(cell(values, "Service_Date"), "Service_Date", number),
        sending_date=to_date(cell(values, "Sending_Date"), "Sending_Date", number),
        origin_country=(
            country_code(cell(values, "Sending_City/Country_ID"))
            if service_kind is ServiceKind.INTERNATIONAL
            else None
        ),
        destination_country=(
            country_code(cell(values, "Delivery_City/Country_ID"))
            if service_kind is ServiceKind.INTERNATIONAL
            else None
        ),
        service_kind=service_kind,
        row_kind=RowKind.COLLECTION_ORDER if parcels == 0 else RowKind.SHIPMENT,
        dpd_weight=(
            None if weight is None else to_decimal(weight, MEASURE_PLACES, "Weight", number)
        ),
        parcel_count=parcels,
        header_price=line.amount,
        total_price=to_decimal(cell(values, "Total_Price"), MONEY_PLACES, "Total_Price", number),
        customer_ref=customer_ref,
        sku_token=sku,
        content=content,
        source_row=number,
        lines=[line],
    )
