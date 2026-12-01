"""What the catalog and modules may read from the integration's normalised layer (D-06).

The raw layer stays private to the integration. Each function returns plain values, not models.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.integrations.erply.models import SalesLine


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
