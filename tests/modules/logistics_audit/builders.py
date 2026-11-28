"""Synthetic workbooks shaped like the real exports. All names and addresses are fictional."""

import csv
import io
import json
import re
import zipfile
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import openpyxl
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.importers.dpd_invoice import COLUMNS as INVOICE_COLUMNS
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_company_orders, import_dpd_invoice
from app.modules.logistics_audit.services.tariffs import activate_tariff, load_tariff

RECEIVER = {
    "Receiver_name": "Jan Testowy",
    "Receiver_City": "Testowo",
    "Receiver_Street": "ul. Przykladowa 7",
    "Flat_Number": "12",
}


def header(
    consignment: str,
    service: str,
    price: float,
    total: float,
    *,
    weight: float | int | None = 12.5,
    parcels: int = 1,
    destination: str | None = "FR",
    remarks1: str | None = "REF-1;SKU-A;Test product;;;;",
    invoice: str = "BC00000001",
    day: int = 20,
) -> dict[str, Any]:
    return {
        "id": 1,
        "Invoice_No": invoice,
        "Client_ID_Name": "Fictional Client Sp. z o.o.",
        "Payer_Name": "Fictional Payer",
        "Sending_Name": "Fictional Sender",
        "Sending_Street": "ul. Nadawcza 1",
        "Sending_City": "Nadawcowo",
        "Remarks": None,
        "Sending_Date": datetime(2026, 8, day, 10, 0),
        "Service_Date": datetime(2026, 8, day, 0, 0),
        "Consignment_No": consignment,
        "Primary_Consigment_No": None,
        "Remarks1": remarks1,
        "Price": price,
        "Total_Price": total,
        "Sending_City/Country_ID": "Nadawcowo",
        "Delivery_City/Country_ID": destination,
        "Type_of_service": service,
        "Weight": weight,
        "No_of_parcels": parcels,
        **RECEIVER,
        "Payer_No": 400001,
        "Client_ID": "400002",
    }


def detail(
    consignment: str, service: str, price: float, *, invoice: str = "BC00000001"
) -> dict[str, Any]:
    return {
        "id": 2,
        "Invoice_No": invoice,
        "Sending_Date": datetime(2026, 8, 20, 10, 0),
        "Service_Date": datetime(2026, 8, 20, 0, 0),
        "Consignment_No": consignment,
        "Price": price,
        "Type_of_service": service,
        "Payer_No": 400001,
        "Client_ID": "400002",
    }


def write_workbook(
    path: Path, rows: Sequence[dict[str, Any]], columns: Sequence[str] = INVOICE_COLUMNS
) -> Path:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "_BC00000001"
    sheet.append(list(columns))
    for row in rows:
        sheet.append([row.get(column) for column in columns])
    workbook.save(path)
    return path


def standard_invoice(invoice: str = "BC00000001") -> list[dict[str, Any]]:
    """Three shipments covering the shapes found in the real invoice (D01, D02, D05, D17, D20).

    - international, one parcel, parcel-level and shipment-level charges;
    - domestic, two parcels: per-parcel charges twice, some carrying the second parcel's number;
    - a pickup request: zero parcels, one shipment-level charge.

    Amounts are fictional and only add up; real prices stay out of the repository (R104).
    """
    return [
        header("1000000000001", "Forwarding services", 45.10, 71.14, weight=44.52, invoice=invoice),
        detail("1000000000001", "Road fee||1000000000001", 0.31, invoice=invoice),
        detail("1000000000001", "Energy fee||1000000000001", 0.62, invoice=invoice),
        detail("1000000000001", "Fuel fee over 31,5 kg||1000000000001", 4.81, invoice=invoice),
        detail(
            "1000000000001",
            "Exceeding the technical limitations||1000000000001",
            18.20,
            invoice=invoice,
        ),
        detail("1000000000001", "Security charge", 2.10, invoice=invoice),
        header(
            "2000000000001",
            "Domestic services",
            31.40,
            36.52,
            weight=43.37,
            parcels=2,
            destination="WA2",
            remarks1="REF-2;SKU-B;Other product;;;;",
            invoice=invoice,
        ),
        detail("2000000000001", "Road fee||2000000000001", 0.31, invoice=invoice),
        detail("2000000000001", "Energy fee||2000000000001", 0.62, invoice=invoice),
        detail("2000000000001", "Fuel fee 20-31,5 kg||2000000000001", 1.63, invoice=invoice),
        detail("2000000000001", "Road fee||2000000000002", 0.31, invoice=invoice),
        detail("2000000000001", "Energy fee||2000000000002", 0.62, invoice=invoice),
        detail("2000000000001", "Fuel fee 0-20 kg||2000000000002", 1.63, invoice=invoice),
        header(
            "P7600000001",
            "Domestic services",
            0,
            12,
            weight=1,
            parcels=0,
            destination=None,
            remarks1="ZLEC_00001",
            invoice=invoice,
        ),
        detail("P7600000001", "Ineffective collection", 12.00, invoice=invoice),
    ]


# --- daily order files -------------------------------------------------------------------------

ORDER_RECIPIENT = {
    "Recipient Name / Company": "Anna Fikcyjna",
    "Recipient Street": "ul. Zmyslona 3",
    "Recipient City": "Wymyslowo",
    "Recipient First and last name": "Anna Fikcyjna",
    "Recipient E-mail": "anna@example.invalid",
    "Recipient Phone number": "+48 000 000 001",
}

# The template rows of the real files carry this block and nothing about a recipient.
ORDER_SENDER = {
    "Sender Company": "Fictional Sender",
    "Sender Street": "ul. Nadawcza 1",
    "Sender City": "Nadawcowo",
    "Sender Country": "PL",
    "Sender Postal code": "00-001",
    "Sender First and last name": "Piotr Nadawczy",
    "Sender E-mail": "sender@example.invalid",
    "Sender Phone number": "+48 000 000 002",
    "ROAD": "T",
}

LOOKUP_COLUMNS = (
    "Content",
    "EAN",
    "Parcel weight",
    "Parcel size x",
    "Parcel size y",
    "Parcel size z",
    "VOLUMETRIC",
)


def order(
    ref: str | int | None,
    sku: str | None,
    *,
    country: str = "FR",
    postal: str | int | None = "75001",
    carrier: str = "DPD",
    weight: float | int | str | None = 14,
    size: tuple[Any, Any, Any] = (60, 40, 30),
    ean: str | int | None = "5900000000017",
    guarantee: Any = None,
) -> dict[str, Any]:
    x, y, z = size
    return {
        **ORDER_RECIPIENT,
        **ORDER_SENDER,
        "Recipient Country": country,
        "Recipient Postal code": postal,
        "INT/DOM": "DOM" if country == "PL" else "INT",
        "DPD/GLS": carrier,
        "Content": "Fictional product",
        "Ref. no. 1": ref,
        "Ref. no. 2": sku,
        "EAN": ean,
        "Parcel weight": weight,
        "Parcel size x": x,
        "Parcel size y": y,
        "Parcel size z": z,
        "VOLUMETRIC": None,
        "DPD Guarantee": guarantee,
    }


def template_row() -> dict[str, Any]:
    """A row prepared in advance: sender block and formulas, no order. Lookups show #N/A."""
    return {
        **ORDER_SENDER,
        "INT/DOM": "INT",
        "DPD/GLS": "DPD",
        **{column: "#N/A" for column in LOOKUP_COLUMNS},
    }


def product(
    article: str,
    length: Any,
    width: Any,
    height: Any,
    gross: Any,
    *,
    ean: str | int | None = "5900000000017",
    book_volumetric: Any = None,
) -> dict[str, Any]:
    return {
        "ARTICLE_NUMBER": article,
        "Length": length,
        "Width": width,
        "Height": height,
        "Gross_weight": gross,
        "Content": "Fictional product",
        "EAN": ean,
        "K": book_volumetric,
    }


# The real master header: column B is unnamed; J and K are unnamed too when K is present.
PRODUCT_HEADER: tuple[str | None, ...] = (
    "T",
    None,
    "ARTICLE_NUMBER",
    "Length",
    "Width",
    "Height",
    "Gross_weight",
    "Content",
    "EAN",
)


def write_order_book(
    path: Path,
    orders: Sequence[dict[str, Any] | None],
    products: Sequence[dict[str, Any]],
    *,
    order_columns: Sequence[str] | None = None,
    product_header: Sequence[str | None] = PRODUCT_HEADER,
    sheet_names: tuple[str, str] = ("DPD import", "Sheet1"),
    extra_sheet: str | None = None,
) -> Path:
    """``None`` in ``orders`` writes a blank row."""
    from app.modules.logistics_audit.importers.company_orders import ORDER_COLUMNS

    columns = list(order_columns or ORDER_COLUMNS)
    workbook = openpyxl.Workbook()
    orders_sheet = workbook.active
    assert orders_sheet is not None
    orders_sheet.title = sheet_names[0]
    orders_sheet.append(columns)
    for index, row in enumerate(orders, start=2):
        if row is None:
            continue  # nothing written: the row stays blank between its neighbours
        for position, column in enumerate(columns, start=1):
            orders_sheet.cell(index, position, row.get(column))

    master = workbook.create_sheet(sheet_names[1])
    with_k = any(item.get("K") is not None for item in products)
    header_row = list(product_header) + ([None, None] if with_k else [])
    master.append(header_row)
    for item in products:
        values = [item.get(name) if name else None for name in product_header]
        if with_k:
            values += [None, item.get("K")]
        master.append(values)
    if extra_sheet:
        workbook.create_sheet(extra_sheet)
    workbook.save(path)
    return path


def set_saved(path: Path, when: str | None) -> Path:
    """Put ``when`` (ISO, UTC) as the book's own "last saved" date, or remove that date.

    openpyxl always writes the current time on save, so the date is set in the finished file.
    """
    core = "docProps/core.xml"
    with zipfile.ZipFile(path) as source:
        parts = {name: source.read(name) for name in source.namelist()}
    xml = parts[core].decode("utf-8")
    element = re.compile(r"<dcterms:modified\b[^>]*>[^<]*</dcterms:modified>")
    assert element.search(xml), "the book has no last-saved date to replace"
    replacement = (
        ""
        if when is None
        else f'<dcterms:modified xsi:type="dcterms:W3CDTF">{when}</dcterms:modified>'
    )
    parts[core] = element.sub(replacement, xml).encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in parts.items():
            target.writestr(name, data)
    return path


def standard_products() -> list[dict[str, Any]]:
    """Three articles; the second has the width typed as 8.5 instead of 56, as in the real master.

    Book figures are L * W * H / 5000, worked out by hand:
    60 * 40 * 30 = 72000 -> 14.4; 56 * 8.5 * 20 = 9520 -> 1.904;
    45.5 * 30 * 20.25 = 27641.25 -> 5.52825.
    """
    return [
        product("TS-ALPHA50", 60, 40, 30, 14, book_volumetric=14.4),
        product("TS-BETA30", 56, 8.5, 20, 20.6, book_volumetric=1.904),
        product("TS-GAMMA10", 45.5, 30, 20.25, 7.5, ean=5900000000031, book_volumetric=5.52825),
    ]


def standard_orders() -> list[dict[str, Any] | None]:
    """Two DPD orders, one GLS order, a blank row and a template row."""
    return [
        order("REF-100", "TS-ALPHA50"),
        order(
            "REF-101", "TS-BETA30", country="PL", postal="00-950", weight=20.6, size=(56, 8.5, 20)
        ),
        None,
        order(1804500001, "TS-GAMMA10", country="DE", postal=10115, carrier="GLS", weight=7.5),
        template_row(),
    ]


# --- price-list CSV (docs/TARIFF_FORMAT.md) -----------------------------------------------------

# The header is spelled out here rather than imported: the tests pin the exchange format (R070).
TARIFF_HEADER = [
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
    "charge_type",
    "basis",
    "scope",
    "weight_from_kg",
    "weight_to_kg",
    "base_price",
    "discount_percent",
    "list_price",
    "currency",
]

TARIFF_VERSION = {
    "format_version": "1",
    "carrier": "dpd",
    "service_kind": "domestic",
    "label": "TEST-DOMESTIC-A",
    "valid_from": "2026-03-11",
    "rounding": "half_up",
    "source_name": "fictional-offer.pdf",
    "source_sha256": "ab" * 32,
    "prepared_by": "Test Preparer",
    "prepared_on": "2026-09-24",
}


def band(
    weight_from: str,
    weight_to: str,
    base: str,
    discount: str,
    listed: str,
    *,
    charge: str = "Domestic services",
    scope: str = "parcel",
    currency: str = "PLN",
) -> dict[str, str]:
    return {
        "charge_type": charge,
        "basis": "weight_band",
        "scope": scope,
        "weight_from_kg": weight_from,
        "weight_to_kg": weight_to,
        "base_price": base,
        "discount_percent": discount,
        "list_price": listed,
        "currency": currency,
    }


def flat(
    charge: str,
    base: str,
    discount: str,
    listed: str,
    *,
    scope: str = "parcel",
    currency: str = "PLN",
) -> dict[str, str]:
    return {
        "charge_type": charge,
        "basis": "flat",
        "scope": scope,
        "weight_from_kg": "",
        "weight_to_kg": "",
        "base_price": base,
        "discount_percent": discount,
        "list_price": listed,
        "currency": currency,
    }


def standard_tariff_rules() -> list[dict[str, str]]:
    """Three bands and one fixed fee; list prices worked out by hand.

    20.00 * 50% = 10.00; 24.00 * 50% = 12.00; 26.50 * 67% = 17.755, printed rounded down to
    17.75 as the real domestic offer prints such prices; the fee has no discount. The values
    are fictional: real prices stay out of the repository (R104).
    """
    return [
        band("0", "2", "20.00", "50", "10.00"),
        band("2", "10", "24.00", "50", "12.00"),
        band("10", "31.5", "26.50", "33", "17.75"),
        flat("Weighing and weight verification fee", "7.00", "0", "7.00"),
    ]


TARIFF_HEADER_V2 = [*TARIFF_HEADER, "country"]

TARIFF_VERSION_V2 = TARIFF_VERSION | {
    "format_version": "2",
    "service_kind": "international",
    "label": "TEST-INT-A",
    "valid_from": "2026-03-01",
    "source_name": "fictional-discount-card.pdf",
}


def country_band(
    country: str,
    weight_from: str,
    weight_to: str,
    listed: str,
    *,
    discount: str = "40",
    base: str = "",
    charge: str = "Forwarding services",
    currency: str = "EUR",
) -> dict[str, str]:
    """A band of one destination country; a discount card prints no base price."""
    return band(
        weight_from, weight_to, base, discount, listed, charge=charge, currency=currency
    ) | {"country": country}


def international_tariff_rules() -> list[dict[str, str]]:
    """Two countries in the shape of the discount card: price after discount in EUR, no base.

    The last band has no upper bound: a parcel over it is billed at it plus the technical-limit
    charge. Values are fictional (R104).
    """
    return [
        country_band("FR", "0", "1", "5.00"),
        country_band("FR", "1", "10", "6.25"),
        country_band("FR", "10", "", "9.00"),
        country_band("ES", "0", "1", "5.50"),
        country_band("ES", "1", "", "7.00"),
        flat("Exceeding the technical limitations", "", "80", "3.00", currency="EUR")
        | {"country": ""},
    ]


def write_tariff_csv_v2(path: Path, rules: Sequence[dict[str, str]], **version: str) -> Path:
    """A format-2 price list: the international version fields and the ``country`` column."""
    return write_tariff_csv(path, rules, header=TARIFF_HEADER_V2, **(TARIFF_VERSION_V2 | version))


def nbp_rate(day: str, mid: str, no: str) -> dict[str, Any]:
    """One table-A row as the NBP API writes it; ``mid`` is written as a JSON number."""
    return {"no": no, "effectiveDate": day, "mid": mid}


def nbp_answer(rates: Sequence[dict[str, Any]], *, table: str = "A", code: str = "EUR") -> bytes:
    """An NBP API answer for one currency and a period, byte for byte in the API's shape.

    Rates are invented and far from any real one, so they cannot pass for a real rate.
    """
    rows = ",".join(
        f'{{"no":{json.dumps(rate["no"])},"effectiveDate":{json.dumps(rate["effectiveDate"])},'
        f'"mid":{rate["mid"]}}}'
        for rate in rates
    )
    return (
        f'{{"table":{json.dumps(table)},"currency":"euro","code":{json.dumps(code)},'
        f'"rates":[{rows}]}}'
    ).encode()


# Friday 4 and Monday 7 January 2030: Saturday and Sunday between them have no table.
FRIDAY_RATE = nbp_rate("2030-01-04", "9.0001", "003/A/NBP/2030")
MONDAY_RATE = nbp_rate("2030-01-07", "9.0002", "004/A/NBP/2030")


def write_tariff_csv(
    path: Path,
    rules: Sequence[dict[str, str]],
    *,
    header: Sequence[str] = TARIFF_HEADER,
    delimiter: str = ",",
    encoding: str = "utf-8",
    **version: str,
) -> Path:
    """A price-list CSV; ``version`` overrides fields of every row, a rule overrides its own.

    Values holding the delimiter are quoted, as Excel quotes them.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=delimiter, lineterminator="\r\n")
    writer.writerow(header)
    for rule in rules:
        values = TARIFF_VERSION | version | rule
        writer.writerow(values.get(name, "") for name in header)
    path.write_bytes(buffer.getvalue().encode(encoding))
    return path


# --- a priced analysis: three shipments and a pickup request ----------------------------------

PRICED_S1, PRICED_S2, PRICED_S3 = "3100000000001", "3100000000002", "3100000000003"
PRICED_PICKUP = "P7600000021"
WEIGHING = "Weighing and weight verification fee"


def domestic(consignment: str, weight: float, price: float, remarks1: str) -> dict[str, Any]:
    return header(
        consignment,
        "Domestic services",
        price,
        price,
        weight=weight,
        destination="WA2",
        remarks1=remarks1,
    )


def priced_invoice_rows() -> list[dict[str, Any]]:
    first = domestic(PRICED_S1, 12, 17.76, "REF-7;TS-SMALL;Fictional lamp;;;;")
    first["Total_Price"] = 25.17
    return [
        first,
        detail(PRICED_S1, f"Road fee||{PRICED_S1}", 0.41),
        detail(PRICED_S1, f"{WEIGHING}||{PRICED_S1}", 7.00),
        domestic(PRICED_S2, 1.5, 9.00, ";SKU-A;x;;;;"),
        domestic(PRICED_S3, 12.5, 20.00, ";;x;;;;"),
        header(
            PRICED_PICKUP,
            "Domestic services",
            0,
            12,
            weight=1,
            parcels=0,
            destination=None,
            remarks1="ZLEC_00021",
        ),
        detail(PRICED_PICKUP, "Ineffective collection", 12.00),
    ]


def priced_analysis(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> int:
    """The priced analysis of ``priced_invoice_rows``; figures worked out by hand in
    ``tests/unit/test_api_shipments.py``."""
    tariff = write_tariff_csv(tmp_path / "domestic.csv", standard_tariff_rules())
    activate_tariff(factory, settings, load_tariff(factory, settings, tariff).version_id)
    book = write_order_book(
        tmp_path / "orders.xlsx",
        [order("REF-7", "TS-SMALL", country="PL", postal="00-950", weight=4, size=(20, 25, 50))],
        [product("TS-SMALL", 20, 25, 50, 4)],
    )
    import_company_orders(factory, settings, book, "All orders 19.08.2026.xlsx")
    path = write_workbook(tmp_path / "invoice.xlsx", priced_invoice_rows())
    import_dpd_invoice(factory, settings, path, path.name)
    return run_analysis(factory, settings)


# --- technical-limit charges: every conclusion of the "Technical limit" tab --------------------

LIMIT_T1, LIMIT_T2, LIMIT_T3, LIMIT_T4, LIMIT_T5 = (f"400000000000{n}" for n in range(1, 6))
TECHNICAL_LIMIT = "Exceeding the technical limitations"


def limit_invoice_rows() -> list[dict[str, Any]]:
    def charged(
        consignment: str, weight: float, limit: float, remarks1: str
    ) -> list[dict[str, Any]]:
        return [
            header(
                consignment,
                "Forwarding services",
                45.10,
                45.10 + limit,
                weight=weight,
                remarks1=remarks1,
            ),
            detail(consignment, f"{TECHNICAL_LIMIT}||{consignment}", limit),
        ]

    return [
        *charged(LIMIT_T1, 44.52, 18.20, "REF-1;SKU-A;Fictional boiler;;;;"),
        *charged(LIMIT_T2, 48, 20.00, "REF-2;SKU-B;Fictional boiler XL;;;;"),
        *charged(LIMIT_T3, 40, 19.00, ";;x;;;;"),
        header(
            LIMIT_T4, "Forwarding services", 30.00, 30.00, weight=20, remarks1="REF-4;SKU-A;x;;;;"
        ),
        *charged(LIMIT_T5, 31.5, 17.00, "REF-5;SKU-B;Fictional boiler XL;;;;"),
    ]


def limit_analysis(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> int:
    """The analysis of ``limit_invoice_rows``; figures worked out by hand in
    ``tests/unit/test_api_limit.py``."""
    book = write_order_book(
        tmp_path / "orders.xlsx",
        [
            order("REF-1", "SKU-A", weight=14, size=(60, 40, 30)),
            order("REF-2", "SKU-B", weight=28, size=(80, 60, 50)),
            order("REF-4", "SKU-A", weight=14, size=(60, 40, 30)),
            order("REF-5", "SKU-B", weight=28, size=(80, 60, 50)),
        ],
        [product("SKU-A", 60, 40, 30, 14), product("SKU-B", 80, 60, 50, 28)],
    )
    import_company_orders(factory, settings, book, "All orders 19.08.2026.xlsx")
    path = write_workbook(tmp_path / "invoice.xlsx", limit_invoice_rows())
    import_dpd_invoice(factory, settings, path, path.name)
    return run_analysis(factory, settings)
