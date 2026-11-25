"""Background job journal ``core.job_run`` (D-07, ARCHITECTURE §7)."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, Identity, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import CORE_SCHEMA, Base
from app.core.types import UTCDateTime, utc_now

# The partial-index predicate, written once: the index and ON CONFLICT must use the same text.
QUEUED_PREDICATE = text("status = 'queued'")


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class JobRun(Base):
    __tablename__ = "job_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')", name="status_known"
        ),
        Index("ix_job_run_status_queued_at", "status", "queued_at"),
        # One queued row per (type, params): concurrent triggers collapse atomically (D-47).
        Index(
            "uq_job_run_queued",
            "job_type",
            "params",
            unique=True,
            postgresql_where=QUEUED_PREDICATE,
        ),
        {"schema": CORE_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    job_type: Mapped[str] = mapped_column(String(64))
    # Technical parameters only (identifiers, dates); never personal data (SECURITY_BASELINE §11).
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)
    status: Mapped[str] = mapped_column(String(16), default=JobStatus.QUEUED.value)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    requested_by: Mapped[str] = mapped_column(String(64))
    queued_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # Catalogued code and the step that failed; never the exception text.
    error_code: Mapped[str | None] = mapped_column(String(8), nullable=True)
    error_step: Mapped[str | None] = mapped_column(String(64), nullable=True)
