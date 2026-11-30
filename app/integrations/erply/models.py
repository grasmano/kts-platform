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

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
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
