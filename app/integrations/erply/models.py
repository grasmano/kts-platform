"""Erply raw layer and synchronisation journal (ERP-06, ERP-08, ERP-09, ARCHITECTURE §5.1, §6).

- ``raw_record``: the last answer for each source key, only fields on the allow-list
  (``allowlist.py``), with its hash, the time it was fetched and the run that fetched it.
- ``sync_run``: one row per run of a data set: mode, status, counters, the step and code of a
  failure, and the cursor (page reached, timestamps) a later run resumes from.
- ``sync_error``: one row per record that could not be normalised; the other records of the
  page go on (ERP-09). Only a key and a code, never the record.
- ``dataset_freshness``: the last successful run per data set, also when nothing changed
  (D-53), and the Erply timestamp the next incremental run starts from.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Identity,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.types import StrictNumeric, UTCDateTime, utc_now

SCHEMA = "erply"


class RawRecord(Base):
    __tablename__ = "raw_record"
    __table_args__ = (UniqueConstraint("dataset", "source_key"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    dataset: Mapped[str] = mapped_column(String(32))
    source_key: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_hash: Mapped[str] = mapped_column(String(64))
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    sync_run_id: Mapped[int] = mapped_column(BigInteger)


class SyncRun(Base):
    __tablename__ = "sync_run"
    __table_args__ = (
        CheckConstraint("status IN ('running', 'succeeded', 'failed')", name="status_known"),
        CheckConstraint("mode IN ('full', 'incremental')", name="mode_known"),
        Index("ix_sync_run_dataset_started_at", "dataset", "started_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    dataset: Mapped[str] = mapped_column(String(32))
    mode: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    step: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    counts: Mapped[dict[str, int]] = mapped_column(JSONB, default=dict)
    cursor: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    # The Erply account the run read from: the data must not mix two accounts.
    account: Mapped[str | None] = mapped_column(String(16), nullable=True)


class SyncError(Base):
    __tablename__ = "sync_error"
    __table_args__ = (Index("ix_sync_error_sync_run_id", "sync_run_id"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    sync_run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.sync_run.id", ondelete="CASCADE")
    )
    step: Mapped[str] = mapped_column(String(64))
    record_key: Mapped[str] = mapped_column(String(64))
    code: Mapped[str] = mapped_column(String(32))
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class DatasetFreshness(Base):
    __tablename__ = "dataset_freshness"
    __table_args__ = ({"schema": SCHEMA},)

    dataset: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Erply's requestUnixTime of the last successful incremental or full run.
    erply_since: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_full_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # When the last run ended; the pause after a failure counts from here.
    last_finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # The Erply account the marks above belong to; another account starts from scratch.
    account: Mapped[str | None] = mapped_column(String(16), nullable=True)


class AccountState(Base):
    """Per Erply account: the end of the pause after the hourly quota (1002) was hit."""

    __tablename__ = "account_state"
    __table_args__ = ({"schema": SCHEMA},)

    account: Mapped[str] = mapped_column(String(16), primary_key=True)
    quota_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class StockState(Base):
    """Current stock of a product in a warehouse (ERP-03, D-53). ``checked_at`` moves on every
    successful run; the row changes only when a quantity does."""

    __tablename__ = "stock_state"
    __table_args__ = ({"schema": SCHEMA},)

    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT"), primary_key=True
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT"), primary_key=True
    )
    physical: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    reserved: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    available: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    # Not in Erply's answer (Erply leaves out zero stock): zero, restored from the catalogue.
    reconstructed_zero: Mapped[bool] = mapped_column(Boolean)
    changed_at: Mapped[datetime] = mapped_column(UTCDateTime())
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime())


class StockHistory(Base):
    """One row per period with the same quantities: a new row only when a value changed
    (D-53). The open row has no ``valid_to``."""

    __tablename__ = "stock_history"
    __table_args__ = (
        Index("ix_stock_history_product_id", "product_id", "warehouse_id", "valid_from"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )
    physical: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    reserved: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    reconstructed_zero: Mapped[bool] = mapped_column(Boolean)
    valid_from: Mapped[datetime] = mapped_column(UTCDateTime())
    valid_to: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class _DocumentLine:
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source_system: Mapped[str] = mapped_column(String(16), default="erply")
    document_id: Mapped[int] = mapped_column(BigInteger)
    # Erply's stable row id; the key of a line across edits of its document (D-18).
    stable_row_id: Mapped[int] = mapped_column(BigInteger)
    doc_type: Mapped[str] = mapped_column(String(32))
    doc_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    doc_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    warehouse_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    product_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    amount: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    confirmed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    base_documents: Mapped[list[int]] = mapped_column(JSONB, default=list)
    erply_changed_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    synced_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    # The line left its document (edited away) or the document was deleted in Erply.
    removed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class SalesLine(_DocumentLine, Base):
    """A row of a sales document (ERP-04, D-18, D-19): the customer only as an id."""

    __tablename__ = "sales_line"
    __table_args__ = (
        UniqueConstraint("source_system", "document_id", "stable_row_id"),
        Index("ix_sales_line_product_external_id", "product_external_id", "doc_date"),
        {"schema": SCHEMA},
    )

    shipping_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    client_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    invoice_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reserve_goods: Mapped[bool] = mapped_column(Boolean, default=False)
    reserve_until: Mapped[date | None] = mapped_column(Date, nullable=True)
    follow_up_documents: Mapped[list[int]] = mapped_column(JSONB, default=list)


class PurchaseLine(_DocumentLine, Base):
    """A row of a purchase document: orders, receipts, invoices, returns (ERP-05, Q-05)."""

    __tablename__ = "purchase_line"
    __table_args__ = (
        UniqueConstraint("source_system", "document_id", "stable_row_id"),
        Index("ix_purchase_line_product_external_id", "product_external_id"),
        {"schema": SCHEMA},
    )

    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    supplier_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # The row's delivery date: the ETA of the line (Q-06).
    delivery_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Financial: only with *.financials (SECURITY_BASELINE §5).
    unit_cost: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)


class PendingChange(Base):
    """A conclusion about absence waiting for its run's success (review WP4): ``kind`` is
    ``remove_documents`` (ids), ``catalog_deleted`` (ids) or ``catalog_missing`` (the ids seen;
    the rest is missing); ``target`` names the table."""

    __tablename__ = "pending_change"
    __table_args__ = (Index("ix_pending_change_sync_run_id", "sync_run_id"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    sync_run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.sync_run.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(32))
    target: Mapped[str] = mapped_column(String(32))
    ids: Mapped[list[int]] = mapped_column(JSONB)
