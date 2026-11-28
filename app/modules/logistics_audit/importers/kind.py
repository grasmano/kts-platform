"""Telling an invoice from an order file by its structure, so the person only picks files (R108).

The container is checked first, as for every import (R031-R033): a workbook is opened only after
it has passed intake's checks. An order book is recognised by its two sheets, an invoice by a
single sheet whose header names the invoice and the consignment. Anything else is refused here,
with its own explanation, rather than by the importer of a guessed kind.
"""

from pathlib import Path

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers import company_orders, intake
from app.modules.logistics_audit.importers.workbook import open_workbook, sheet_rows
from app.modules.logistics_audit.models import SourceType

INVOICE_MARKS = frozenset({"Invoice_No", "Consignment_No"})
# The carrier's one-line tax invoice (FV) has columns of its own; it is named in the refusal.
TAX_INVOICE_MARKS = frozenset({"Invoice_no", "Service_name"})
ORDER_SHEETS = frozenset({company_orders.ORDERS_SHEET, company_orders.PRODUCTS_SHEET})


def detect_kind(path: Path, settings: Settings) -> SourceType:
    intake.check_container(path, settings)
    with open_workbook(path, settings) as workbook:
        # Both sheets of an order book: the invoice importer takes any name for its one sheet.
        if ORDER_SHEETS <= set(workbook.sheetnames):
            return SourceType.COMPANY_ORDERS
        if len(workbook.worksheets) == 1:
            with sheet_rows(workbook.worksheets[0], settings) as rows:
                _, header = next(rows, (0, ()))
            names = {str(cell).strip() for cell in header if cell is not None}
            if INVOICE_MARKS <= names:
                return SourceType.DPD_INVOICE
            if TAX_INVOICE_MARKS <= names:
                raise AppError(ErrorCode.TAX_INVOICE_NOT_CHECKED)
    raise AppError(ErrorCode.FILE_KIND_UNKNOWN)
