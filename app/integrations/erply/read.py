"""What the catalog and modules may read from the integration's normalised layer (D-06).

The raw layer stays private to the integration. Each function returns plain values, not models.
"""

from datetime import date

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
