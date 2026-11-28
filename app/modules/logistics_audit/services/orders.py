"""Queries over imported order files: the day journal and the orders a carrier audit may use."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.logistics_audit.models import (
    ACTIVE_IMPORT_STATUSES,
    ImportFile,
    OrderRow,
    SourceType,
)

ACTIVE = [status.value for status in ACTIVE_IMPORT_STATUSES]


@dataclass(frozen=True)
class LoadedDay:
    day: date
    # Empty for a day without any order file: the gap the interface highlights (R019).
    import_file_ids: tuple[int, ...]


def loaded_days(session: Session, start: date, end: date) -> list[LoadedDay]:
    """Every calendar day from ``start`` to ``end`` with the order files loaded for it (R019).

    Which days count as missing is not decided here: weekends and holidays carry no files
    either, and telling them apart is the reader's call.
    """
    rows = session.execute(
        select(ImportFile.file_date, ImportFile.id)
        .where(ImportFile.source_type == SourceType.COMPANY_ORDERS.value)
        .where(ImportFile.status.in_(ACTIVE))
        .where(ImportFile.file_date.between(start, end))
        .order_by(ImportFile.file_date, ImportFile.id)
    )
    files: dict[date, list[int]] = defaultdict(list)
    for day, file_id in rows:
        files[day].append(file_id)
    return [
        LoadedDay(day, tuple(files.get(day, ())))
        for day in (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    ]


def orders_for_audit(session: Session, carrier: str) -> list[OrderRow]:
    """Orders from active order files shipped with ``carrier``; others stay out (R020)."""
    return list(
        session.scalars(
            select(OrderRow)
            .join(ImportFile, OrderRow.import_file_id == ImportFile.id)
            .where(ImportFile.status.in_(ACTIVE))
            .where(OrderRow.carrier == carrier)
            .order_by(OrderRow.id)
        )
    )
