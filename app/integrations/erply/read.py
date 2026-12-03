"""What the catalog and modules may read from the integration's normalised layer (D-06).

The raw layer stays private to the integration. Each function returns plain values, not models.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.orm import Session

from app.integrations.erply.models import (
    DatasetFreshness,
    PurchaseLine,
    SalesLine,
    StockHistory,
    StockState,
)


def sales_document_types(db: Session) -> list[tuple[str, int, date | None]]:
    """Every sales document type in the data: (type, line count, last document date). Lines that
    left their document in Erply are not counted."""
    rows = db.execute(
        select(SalesLine.doc_type, func.count(), func.max(SalesLine.doc_date))
        .where(SalesLine.removed_at.is_(None))
        .group_by(SalesLine.doc_type)
        .order_by(SalesLine.doc_type)
    ).all()
    return [(doc_type, int(lines), last) for doc_type, lines, last in rows]


def reserve_mismatches(db: Session) -> list[tuple[int, int, Decimal, Decimal]]:
    """E12, D-18: product and warehouse (Erply ids) whose open reserving rows do not sum to the
    reserve in the stock answer: (product, warehouse, rows sum, stock reserve)."""
    from app.integrations.erply.sync.documents import reserve_mismatches as found

    return [(p, w, Decimal(rows), Decimal(stock)) for p, w, rows, stock in sorted(found(db))]


@dataclass(frozen=True)
class SalesRow:
    """A sales line as planning reads it (D-18, D-43): no customer data."""

    document_id: int
    stable_row_id: int
    doc_type: str
    doc_date: date | None
    amount: Decimal


def sales_rows(
    db: Session, product_external_id: int, warehouse_external_id: int, since: date
) -> list[SalesRow]:
    """Lines of a product in a warehouse dated ``since`` or later, still in their documents."""
    rows = db.execute(
        select(
            SalesLine.document_id,
            SalesLine.stable_row_id,
            SalesLine.doc_type,
            SalesLine.doc_date,
            SalesLine.amount,
        )
        .where(
            SalesLine.product_external_id == product_external_id,
            SalesLine.warehouse_external_id == warehouse_external_id,
            SalesLine.removed_at.is_(None),
            SalesLine.doc_date >= since,
        )
        .order_by(SalesLine.doc_date, SalesLine.document_id, SalesLine.stable_row_id)
    ).all()
    return [SalesRow(*row) for row in rows]


def first_sale_date(
    db: Session, product_external_id: int, warehouse_external_id: int, doc_types: Iterable[str]
) -> date | None:
    """The date of the first line of ``doc_types`` with a quantity, still in its document: where
    a product's history really begins, whatever window of it is read."""
    wanted = sorted(set(doc_types))
    if not wanted:
        return None
    found: date | None = db.scalar(
        select(func.min(SalesLine.doc_date)).where(
            SalesLine.removed_at.is_(None),
            SalesLine.product_external_id == product_external_id,
            SalesLine.warehouse_external_id == warehouse_external_id,
            SalesLine.doc_type.in_(wanted),
            SalesLine.amount > Decimal(0),
        )
    )
    return found


def sales_row_exists(db: Session, document_id: int, stable_row_id: int) -> bool:
    found = db.scalar(
        select(SalesLine.id).where(
            SalesLine.document_id == document_id,
            SalesLine.stable_row_id == stable_row_id,
            SalesLine.removed_at.is_(None),
        )
    )
    return found is not None


@dataclass(frozen=True)
class StockRow:
    """One period of the stock history (D-53): ``valid_to`` None — still current."""

    valid_from: datetime
    valid_to: datetime | None
    physical: Decimal
    reserved: Decimal


def stock_history(db: Session, product_id: int, warehouse_id: int) -> list[StockRow]:
    """Internal catalogue ids; oldest first."""
    rows = db.execute(
        select(
            StockHistory.valid_from,
            StockHistory.valid_to,
            StockHistory.physical,
            StockHistory.reserved,
        )
        .where(StockHistory.product_id == product_id, StockHistory.warehouse_id == warehouse_id)
        .order_by(StockHistory.valid_from, StockHistory.id)
    ).all()
    return [StockRow(*row) for row in rows]


def stock_now(db: Session, product_id: int, warehouse_id: int) -> StockRow | None:
    """The current stock of a product in a warehouse; None — never read."""
    row = db.get(StockState, (product_id, warehouse_id))
    if row is None:
        return None
    return StockRow(row.changed_at, None, row.physical, row.reserved)


@dataclass(frozen=True)
class DocumentLineRow:
    """A sales line with what D-18 needs: no customer data."""

    document_id: int
    stable_row_id: int
    product_external_id: int | None
    warehouse_external_id: int | None
    doc_date: date | None
    amount: Decimal
    reserve_goods: bool
    base_documents: tuple[int, ...]
    invoice_state: str | None = None
    reserve_until: date | None = None

    def reserves_on(self, day: date) -> bool:
        """The line holds a reserve on ``day``: its document reserves goods, is not cancelled and
        the reservation has not expired — the rule of the reserve check E12 (D-18, Q-04)."""
        return (
            self.reserve_goods
            and self.invoice_state != "CANCELLED"
            and (self.reserve_until is None or self.reserve_until >= day)
        )


def _rows(db: Session, *conditions: Any) -> list[DocumentLineRow]:
    rows = db.execute(
        select(
            SalesLine.document_id,
            SalesLine.stable_row_id,
            SalesLine.product_external_id,
            SalesLine.warehouse_external_id,
            SalesLine.doc_date,
            SalesLine.amount,
            SalesLine.reserve_goods,
            SalesLine.base_documents,
            SalesLine.invoice_state,
            SalesLine.reserve_until,
        )
        .where(SalesLine.removed_at.is_(None), *conditions)
        .order_by(SalesLine.document_id, SalesLine.stable_row_id)
    ).all()
    return [
        DocumentLineRow(
            d,
            r,
            p,
            w,
            day,
            amount,
            bool(reserve),
            tuple(int(x) for x in bases or ()),
            state,
            until,
        )
        for d, r, p, w, day, amount, reserve, bases, state, until in rows
    ]


def sales_row(db: Session, document_id: int, stable_row_id: int) -> DocumentLineRow | None:
    found = _rows(
        db, SalesLine.document_id == document_id, SalesLine.stable_row_id == stable_row_id
    )
    return found[0] if found else None


def sales_rows_of(
    db: Session, product_external_id: int, refs: Iterable[tuple[int, int]]
) -> list[DocumentLineRow]:
    """The lines among ``refs`` (document, stableRowID) of one product, in one query."""
    wanted = sorted(set(refs))
    if not wanted:
        return []
    return _rows(
        db,
        SalesLine.product_external_id == product_external_id,
        tuple_(SalesLine.document_id, SalesLine.stable_row_id).in_(wanted),
    )


def reserving_rows(db: Session, product_external_id: int) -> list[DocumentLineRow]:
    """Lines of reserving documents of a product (``reserveGoods``), still in their documents."""
    return _rows(
        db,
        SalesLine.product_external_id == product_external_id,
        SalesLine.reserve_goods.is_(True),
    )


def shipping_rows(
    db: Session, product_external_id: int, base_documents: Iterable[int]
) -> list[DocumentLineRow]:
    """Lines of the product that name one of ``base_documents`` as their base document and do not
    reserve themselves: the shipments of those reservations."""
    wanted = sorted(set(base_documents))
    if not wanted:
        return []
    return _rows(
        db,
        SalesLine.product_external_id == product_external_id,
        SalesLine.reserve_goods.is_(False),
        or_(*(SalesLine.base_documents.contains([doc]) for doc in wanted)),
    )


@dataclass(frozen=True)
class PurchaseRow:
    """A purchase line as planning reads it: no price (financial)."""

    document_id: int
    stable_row_id: int
    doc_type: str
    status: str | None
    product_external_id: int | None
    warehouse_external_id: int | None
    amount: Decimal
    delivery_date: date | None
    base_documents: tuple[int, ...]


OPEN_ORDER_STATUSES = ("PENDING", "PARTIALLY_RECEIVED", "READY")
# Documents that bring goods in (an assumption until Q-05); an invoice-only moves no goods.
RECEIVING_TYPES = ("PRCWAYBILL", "PRCINVOICE")


def _purchase_rows(db: Session, *conditions: Any) -> list[PurchaseRow]:
    rows = db.execute(
        select(
            PurchaseLine.document_id,
            PurchaseLine.stable_row_id,
            PurchaseLine.doc_type,
            PurchaseLine.status,
            PurchaseLine.product_external_id,
            PurchaseLine.warehouse_external_id,
            PurchaseLine.amount,
            PurchaseLine.delivery_date,
            PurchaseLine.base_documents,
        )
        .where(PurchaseLine.removed_at.is_(None), *conditions)
        .order_by(PurchaseLine.document_id, PurchaseLine.stable_row_id)
    ).all()
    return [
        PurchaseRow(d, r, t, st, p, w, amount, eta, tuple(int(x) for x in bases or ()))
        for d, r, t, st, p, w, amount, eta, bases in rows
    ]


def open_order_rows(
    db: Session, product_external_id: int, warehouse_external_id: int | None = None
) -> list[PurchaseRow]:
    """Lines of purchase orders in an open status for a product (ERP-05), in one warehouse or,
    without ``warehouse_external_id``, in all of them."""
    conditions = [
        PurchaseLine.doc_type == "PRCORDER",
        PurchaseLine.status.in_(OPEN_ORDER_STATUSES),
        PurchaseLine.product_external_id == product_external_id,
    ]
    if warehouse_external_id is not None:
        conditions.append(PurchaseLine.warehouse_external_id == warehouse_external_id)
    return _purchase_rows(db, *conditions)


def receiving_rows(
    db: Session, product_external_id: int, base_documents: Iterable[int]
) -> list[PurchaseRow]:
    wanted = sorted(set(base_documents))
    if not wanted:
        return []
    return _purchase_rows(
        db,
        PurchaseLine.doc_type.in_(RECEIVING_TYPES),
        PurchaseLine.product_external_id == product_external_id,
        or_(*(PurchaseLine.base_documents.contains([doc]) for doc in wanted)),
    )


def warehouse_stock_times(db: Session) -> dict[int, datetime | None]:
    """Warehouse external id -> when its stock was last read in full; None — not yet in full
    (review WP4): stock freshness is judged per warehouse (D-61, D-66)."""
    from app.integrations.erply.sync.stock import warehouse_freshness

    return dict(warehouse_freshness(db))


def data_times(db: Session) -> dict[str, datetime | None]:
    """The last successful run of each data set (D-47): what the planning data is as of."""
    return {row.dataset: row.last_success_at for row in db.scalars(select(DatasetFreshness))}
