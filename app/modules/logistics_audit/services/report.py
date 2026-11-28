"""The Excel report of a saved analysis (R089, R090, R038).

Five sheets, the same as the result's tabs (R110): every audited shipment; the anomalies, one row
per verdict with a problem; what could not be checked, one row per verdict short of data or a
tariff; the technical-limit charges under the tab's summary (R112); the shipments of each product
with the product's spread of DPD's weights (R113). The last two take the tabs' own data
(``technical_limit_tab``, ``products_tab``), nothing is reckoned anew. The column set is a
reasonable default until the customer's users say otherwise (R090). Pickup requests have no
verdicts and are in no sheet (R015).

Every text cell is stored as text and marked so (``quotePrefix``): a value from a customer file
that begins with ``=``, ``+``, ``-`` or ``@`` would otherwise be a formula to Excel (R038).
Amounts and weights are numbers, exact from ``Decimal``, never binary floats on the way (R002).
"""

import io
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.logistics_audit.config import Language
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.models import AnalysisRun, AuditResult, ChargeLine, Shipment
from app.modules.logistics_audit.services.products import products_tab
from app.modules.logistics_audit.services.results import PROBLEM_STATUSES, UNCHECKED_STATUSES
from app.modules.logistics_audit.services.shipment_results import MONEY_RULES, RULE_ORDER, STAKE
from app.modules.logistics_audit.services.technical_limit import technical_limit_tab

MONEY_FORMAT = "0.00"
WEIGHT_FORMAT = "0.0##"
DATE_FORMAT = "DD.MM.YYYY"
GROSZ = Decimal("0.01")
COLUMN_WIDTH = 18
BOX_SEPARATOR = " \u00d7 "

Verdict = tuple[AuditResult, str | None, int | None, Decimal | None]


@dataclass(frozen=True)
class _Money:
    value: Decimal


@dataclass(frozen=True)
class _Weight:
    value: Decimal


class _Sheet:
    """One sheet written row after row: the lines above the table, if any, and an empty row,
    then the header and the table, filtered and frozen below its header."""

    def __init__(self, sheet: Worksheet, titles: Sequence[str], notes: Sequence[str] = ()) -> None:
        self.sheet = sheet
        self.next_row = 1
        for note in notes:
            self.row([note])
        if notes:
            self.next_row += 1
        self.header_row = self.next_row
        self.columns = len(titles)
        self.row(titles)
        for index in range(1, self.columns + 1):
            sheet.cell(row=self.header_row, column=index).font = Font(bold=True)
            sheet.column_dimensions[get_column_letter(index)].width = COLUMN_WIDTH
        sheet.freeze_panes = f"A{self.header_row + 1}"

    def row(self, values: Sequence[Any]) -> None:
        for column, value in enumerate(values, start=1):
            _write(self.sheet.cell(row=self.next_row, column=column), value)
        self.next_row += 1

    def finish(self) -> None:
        last = get_column_letter(self.columns)
        self.sheet.auto_filter.ref = f"A{self.header_row}:{last}{self.next_row - 1}"


def build_report(session: Session, run_id: int, language: Language) -> bytes:
    """The report as the bytes of an XLSX workbook, texts in ``language``."""
    if session.get(AnalysisRun, run_id) is None:
        raise AppError(ErrorCode.NOT_FOUND)
    by_shipment: dict[int, list[Verdict]] = defaultdict(list)
    for result, charge, line_row, stake in session.execute(
        select(AuditResult, ChargeLine.charge_type, ChargeLine.source_row, STAKE)
        .outerjoin(ChargeLine, AuditResult.charge_line_id == ChargeLine.id)
        .where(AuditResult.analysis_run_id == run_id)
    ):
        by_shipment[result.shipment_id].append((result, charge, line_row, stake))
    shipments = session.scalars(
        select(Shipment)
        .where(Shipment.id.in_(by_shipment))
        .order_by(Shipment.import_file_id, Shipment.source_row, Shipment.id)
    ).all()

    def t(key: str, **params: Any) -> str:
        return translate(key, language, **params)

    workbook = Workbook()
    first = workbook.active
    assert first is not None
    first.title = t("report.sheet.all")
    front = ["invoice", "consignment", "reference", "status", "check", "charge"]
    everything = _Sheet(
        first,
        [
            t(f"report.col.{name}")
            for name in (
                "invoice", "consignment", "reference", "article", "sending_date", "service_date",
                "kind", "country", "parcels", "weight", "total", "statuses", "at_stake",
            )
        ],
    )  # fmt: skip
    anomalies = _Sheet(
        workbook.create_sheet(t("report.sheet.anomalies")),
        [
            t(f"report.col.{name}")
            for name in (*front, "expected", "actual", "difference", "unit", "at_stake", "reason")
        ],
    )
    unverifiable = _Sheet(
        workbook.create_sheet(t("report.sheet.unverifiable")),
        [t(f"report.col.{name}") for name in (*front, "reason")],
    )

    for shipment in shipments:
        # The order of the card: whole-shipment verdicts first, then the invoice's lines (R007).
        verdicts = sorted(
            by_shipment[shipment.id],
            key=lambda item: (item[2] if item[2] is not None else -1, RULE_ORDER[item[0].rule]),
        )
        stakes = [stake for _, _, _, stake in verdicts if stake is not None]
        statuses = sorted({result.status for result, _, _, _ in verdicts})
        everything.row(
            [
                shipment.invoice_no,
                shipment.consignment_no,
                shipment.customer_ref,
                shipment.sku_token,
                shipment.sending_date,
                shipment.service_date,
                t(f"ui.kind.{shipment.service_kind}"),
                shipment.destination_country,
                shipment.parcel_count,
                _weight(shipment.dpd_weight),
                _money(shipment.total_price),
                ", ".join(t(f"ui.status.{status}") for status in statuses),
                _money(sum(stakes, Decimal(0))) if stakes else None,
            ]
        )
        for result, charge, _, stake in verdicts:
            named = [
                shipment.invoice_no,
                shipment.consignment_no,
                shipment.customer_ref,
                t(f"ui.status.{result.status}"),
                t(f"ui.rule.{result.rule}"),
                charge,
            ]
            reason = translate(f"result.{result.rule}.{result.reason}", language, **result.params)
            if result.status in PROBLEM_STATUSES:
                in_money = result.rule in MONEY_RULES
                figure = _money if in_money else _weight
                anomalies.row(
                    [
                        *named,
                        figure(result.expected),
                        figure(result.actual),
                        figure(result.difference),
                        "PLN" if in_money else "kg",
                        _money(stake),
                        reason,
                    ]
                )
            elif result.status in UNCHECKED_STATUSES:
                unverifiable.row([*named, reason])

    limit = _limit_sheet(workbook, technical_limit_tab(session, run_id), t)
    products = _products_sheet(workbook, products_tab(session, run_id), t)

    for sheet in (everything, anomalies, unverifiable, limit, products):
        sheet.finish()
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _limit_sheet(workbook: Workbook, tab: dict[str, Any], t: Callable[..., str]) -> _Sheet:
    """The "Technical limit" tab: its summary above, a row per charge in the tab's order (R112)."""
    summary, rows = tab["summary"], tab["rows"]
    notes = []
    if not summary["charged"]:
        notes.append(t("ui.limit.none"))
    else:
        notes.append(t("ui.limit.summary", charged=summary["charged"],
                       amount=summary["charged_amount"]))  # fmt: skip
        if summary["unfounded"]:
            notes.append(t("ui.limit.unfounded", count=summary["unfounded"],
                           amount=summary["unfounded_amount"]))  # fmt: skip
        notes.append(t("ui.limit.doubtful", count=summary["doubtful"],
                       amount=summary["doubtful_amount"]))  # fmt: skip
        if summary["no_data"]:
            notes.append(t("ui.limit.no_data", count=summary["no_data"]))
        if rows[0]["limit"] is not None:
            notes.append(t("ui.limit.rule", limit=rows[0]["limit"]))
    sheet = _Sheet(
        workbook.create_sheet(t("report.sheet.limit")),
        [
            t("report.col.invoice"), t("report.col.consignment"), t("report.col.reference"),
            t("report.col.sending_date"), t("report.col.country"), t("ui.limit.col_article"),
            t("ui.limit.col_box"), t("ui.limit.col_gross"), t("ui.limit.col_volumetric"),
            t("report.col.divisor"), t("ui.limit.col_ours"), t("ui.limit.col_dpd"),
            t("report.col.limit"), t("ui.limit.col_charged"), t("ui.limit.col_conclusion"),
        ],
        notes,
    )  # fmt: skip
    for row in rows:
        sheet.row(
            [
                row["invoice_no"],
                row["consignment_no"],
                row["customer_ref"],
                _day(row["sending_date"]),
                row["destination_country"],
                row["article"],
                BOX_SEPARATOR.join(row["dimensions"]) if row["dimensions"] else None,
                _weight(_number(row["gross"])),
                _weight(_number(row["volumetric"])),
                row["divisor"],
                _weight(_number(row["expected"])),
                _weight(_number(row["dpd_weight"])),
                _weight(_number(row["limit"])),
                _money(_number(row["charged"])),
                t(f"ui.limit.conclusion.{row['conclusion']}"),
            ]
        )
    return sheet


def _products_sheet(workbook: Workbook, tab: dict[str, Any], t: Callable[..., str]) -> _Sheet:
    """The "By product" tab: a row per shipment of a product, next to the product's spread of
    DPD's weights, in the tab's order (R113)."""
    notes = []
    if not tab["products"]:
        notes.append(t("ui.products.none"))
    if tab["without_product"]:
        notes.append(t("ui.products.without", count=tab["without_product"]))
    sheet = _Sheet(
        workbook.create_sheet(t("report.sheet.products")),
        [
            t("ui.products.col_article"), t("ui.products.col_dpd_min"),
            t("ui.products.col_dpd_avg"), t("ui.products.col_dpd_max"),
            t("report.col.consignment"), t("report.col.sending_date"), t("report.col.kind"),
            t("report.col.country"), t("ui.products.col_ours"), t("ui.limit.col_dpd"),
            t("report.col.discrepancy"), t("ui.limit.col_charged"), t("ui.limit.col_conclusion"),
        ],
        notes,
    )  # fmt: skip
    for product in tab["products"]:
        spread = [_weight(_number(product[key])) for key in ("dpd_min", "dpd_avg", "dpd_max")]
        for item in product["shipments_list"]:
            conclusion = item["limit_conclusion"]
            sheet.row(
                [
                    product["article"],
                    *spread,
                    item["consignment_no"],
                    _day(item["sending_date"]),
                    t(f"ui.kind.{item['service_kind']}"),
                    item["destination_country"],
                    _weight(_number(item["expected"])),
                    _weight(_number(item["dpd_weight"])),
                    t("ui.common.yes" if item["discrepancy"] else "ui.common.no"),
                    _money(_number(item["limit_charged"])),
                    t(f"ui.limit.conclusion.{conclusion}") if conclusion else None,
                ]
            )
    return sheet


def _number(text: str | None) -> Decimal | None:
    """A tab's amount or weight, sent as a string (R002), back to a number."""
    return None if text is None else Decimal(text)


def _day(text: str | None) -> date | None:
    return None if text is None else date.fromisoformat(text)


def _money(value: Decimal | None) -> _Money | None:
    return None if value is None else _Money(value.quantize(GROSZ))


def _weight(value: Decimal | None) -> _Weight | None:
    return None if value is None else _Weight(value)


def _write(cell: Any, value: Any) -> None:
    if isinstance(value, str):
        # Stored as text and marked as text: Excel never reads it as a formula (R038).
        cell.value = value
        cell.data_type = "s"
        cell.quotePrefix = True
    elif isinstance(value, _Money):
        cell.value = value.value
        cell.number_format = MONEY_FORMAT
    elif isinstance(value, _Weight):
        cell.value = value.value
        cell.number_format = WEIGHT_FORMAT
    elif isinstance(value, date):
        cell.value = value
        cell.number_format = DATE_FORMAT
    elif value is None or isinstance(value, int):
        cell.value = value
    else:
        raise TypeError(f"no report cell for {type(value).__name__}")
