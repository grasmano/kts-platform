"""Journal retention (SECURITY_BASELINE §9, §11): once a day the worker purges journal rows older
than 24 months through the database function ``core.purge_audit_log()``, which journals the purge
itself. The application role has no DELETE on the journal; only that function removes rows.

The worker asks every minute with its other schedules; a purge is queued when the last one was
queued a day ago or more, or never (Gate 5, slice 8: the job was registered, but nothing queued
it).
"""

from datetime import datetime
from typing import Final

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.jobs import JobContext, enqueue_daily

JOB: Final = "core.audit_retention"


def purge(context: JobContext) -> None:
    """Only through the database function: it removes rows older than the retention and journals
    the purge, with the count."""
    context.set_step("purge")
    context.session.execute(text("SELECT core.purge_audit_log()"))


def tick(db: Session, now: datetime | None = None) -> int | None:
    """Queue a purge when none was queued in the last day; the queued job id."""
    return enqueue_daily(db, JOB, now)
