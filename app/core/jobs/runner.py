"""Job queue and worker (D-07, ARCHITECTURE §7).

- A job is a row in ``core.job_run``. Enqueueing the same type with the same parameters while one
  is still queued returns the queued one, atomically (partial unique index): several triggers in
  a row collapse into one run (D-47).
- The handler's work and the ``succeeded`` status are committed in one transaction.
- At most one job of a type runs at a time across all workers: the worker holds the session-level
  ``pg_try_advisory_lock`` of the type while the handler runs. The lock connection is in
  autocommit mode, so it never sits idle in a transaction (``idle_in_transaction_session_timeout``
  would otherwise kill it and drop the lock).
- A failure records a catalogued error code and the step; the exception text never reaches the
  database or the log (SECURITY_BASELINE §11.2).
- A ``running`` row whose type lock nobody holds was left by a stopped worker or a lost
  connection: it is marked failed with ``E1010`` on worker start and after the database returns.
"""

import hashlib
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final

from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.db import create_session_factory, session_scope
from app.core.errors import AppError, ErrorCode
from app.core.jobs.models import QUEUED_PREDICATE, JobRun, JobStatus
from app.core.types import utc_now

logger = logging.getLogger(__name__)

CANDIDATE_LIMIT: Final = 50


@dataclass
class JobContext:
    session: Session
    job_id: int
    job_type: str
    params: Mapping[str, Any]
    step: str | None = None

    def set_step(self, name: str) -> None:
        """Name the current step, so a failure shows where it happened."""
        self.step = name[:64]


Handler = Callable[[JobContext], None]


@dataclass
class JobRegistry:
    handlers: dict[str, Handler] = field(default_factory=dict)

    def register(self, job_type: str, handler: Handler) -> None:
        if not job_type or len(job_type) > 64:
            raise ValueError("job type must be 1-64 characters")
        if job_type in self.handlers:
            raise ValueError(f"job type already registered: {job_type}")
        self.handlers[job_type] = handler

    def get(self, job_type: str) -> Handler | None:
        return self.handlers.get(job_type)


def lock_key(job_type: str) -> int:
    """A stable signed 64-bit advisory lock key for a job type."""
    digest = hashlib.sha256(f"kts.job:{job_type}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def enqueue(
    session: Session,
    job_type: str,
    params: Mapping[str, Any] | None = None,
    *,
    requested_by: str,
) -> int:
    """Queue a job, or return the id of the one already queued with the same type and params.

    Atomic across concurrent callers: the partial unique index ``uq_job_run_queued`` allows one
    queued row per (type, params). A concurrent insert waits for the other transaction and then
    does nothing, so several triggers in a row give one run (D-47).
    """
    payload = dict(params or {})
    inserted = session.execute(
        pg_insert(JobRun)
        .values(
            job_type=job_type,
            params=payload,
            status=JobStatus.QUEUED.value,
            attempts=0,
            requested_by=requested_by[:64],
            queued_at=utc_now(),
        )
        .on_conflict_do_nothing(
            index_elements=[JobRun.job_type, JobRun.params],
            # A literal, the same text as the partial index: with a bound parameter PostgreSQL
            # cannot match the index under a generic (prepared) plan.
            index_where=QUEUED_PREDICATE,
        )
        .returning(JobRun.id)
    ).scalar()
    if inserted is not None:
        return int(inserted)
    existing = session.execute(
        select(JobRun.id).where(
            JobRun.job_type == job_type,
            JobRun.status == JobStatus.QUEUED.value,
            JobRun.params == payload,
        )
    ).scalar()
    if existing is None:
        # The queued twin was claimed between the two statements: queue a fresh one.
        return enqueue(session, job_type, payload, requested_by=requested_by)
    return int(existing)


def enqueue_daily(session: Session, job_type: str, now: datetime | None = None) -> int | None:
    """Queue a job of a daily schedule: when none of its type was queued in the last day, or ever.
    The queued job id, or None when it is not due (Gate 5, slice 8: the journal retention and
    the session cleanup)."""
    last = session.execute(
        select(func.max(JobRun.queued_at)).where(JobRun.job_type == job_type)
    ).scalar()
    if last is not None and (now or utc_now()) - last < timedelta(days=1):
        return None
    return enqueue(session, job_type, requested_by="schedule:daily")


class Worker:
    def __init__(self, engine: Engine, registry: JobRegistry) -> None:
        self.engine = engine
        self.registry = registry
        self.sessions: sessionmaker[Session] = create_session_factory(engine)

    def recover_abandoned(self) -> int:
        """Mark ``running`` jobs of types whose lock nobody holds as failed (E1010)."""
        recovered = 0
        with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as lock_conn:
            with session_scope(self.sessions) as session:
                running = session.execute(
                    select(JobRun.id, JobRun.job_type).where(
                        JobRun.status == JobStatus.RUNNING.value
                    )
                ).all()
            for job_id, job_type in running:
                key = lock_key(job_type)
                if not lock_conn.execute(select(func.pg_try_advisory_lock(key))).scalar():
                    continue  # another worker is running this type right now
                try:
                    if not self._finish(job_id, JobStatus.FAILED, ErrorCode.JOB_ABANDONED, None):
                        continue  # finished by its worker between the listing and the lock
                    recovered += 1
                    logger.warning(
                        "job.abandoned",
                        extra={"job_id": job_id, "job_type": job_type, "error_code": "E1010"},
                    )
                finally:
                    lock_conn.execute(select(func.pg_advisory_unlock(key)))
        return recovered

    def run_once(self) -> bool:
        """Run at most one queued job. Returns whether a job was run."""
        with session_scope(self.sessions) as session:
            candidates = (
                session.execute(
                    select(JobRun.job_type)
                    .where(JobRun.status == JobStatus.QUEUED.value)
                    .order_by(JobRun.queued_at, JobRun.id)
                    .limit(CANDIDATE_LIMIT)
                )
                .scalars()
                .all()
            )
        types = list(dict.fromkeys(candidates))
        if not types:
            return False
        with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as lock_conn:
            for job_type in types:
                key = lock_key(job_type)
                if not lock_conn.execute(select(func.pg_try_advisory_lock(key))).scalar():
                    continue  # a job of this type is running elsewhere
                try:
                    claimed = self._claim(job_type)
                    if claimed is None:
                        continue
                    self._execute(*claimed)
                    return True
                finally:
                    lock_conn.execute(select(func.pg_advisory_unlock(key)))
        return False

    def _claim(self, job_type: str) -> tuple[int, str, dict[str, Any]] | None:
        with session_scope(self.sessions) as session:
            row = session.execute(
                text(
                    "UPDATE core.job_run SET status = 'running', started_at = :now, "
                    "attempts = attempts + 1 "
                    "WHERE id = (SELECT id FROM core.job_run "
                    "WHERE job_type = :job_type AND status = 'queued' "
                    "ORDER BY queued_at, id LIMIT 1 FOR UPDATE SKIP LOCKED) "
                    "RETURNING id, params"
                ),
                {"now": utc_now(), "job_type": job_type},
            ).first()
        if row is None:
            return None
        return int(row[0]), job_type, dict(row[1] or {})

    def _execute(self, job_id: int, job_type: str, params: dict[str, Any]) -> None:
        handler = self.registry.get(job_type)
        if handler is None:
            self._finish(job_id, JobStatus.FAILED, ErrorCode.JOB_TYPE_UNKNOWN, None)
            logger.error(
                "job.unknown_type",
                extra={"job_id": job_id, "job_type": job_type, "error_code": "E1011"},
            )
            return
        session = self.sessions()
        context = JobContext(session=session, job_id=job_id, job_type=job_type, params=params)
        started = utc_now()
        try:
            handler(context)
            # The handler's work and the "succeeded" status commit together: a stop between them
            # cannot leave saved work under a job that later looks abandoned.
            self._mark_succeeded(session, job_id)
            session.commit()
        except AppError as exc:
            session.rollback()
            self._finish(job_id, JobStatus.FAILED, exc.code, context.step)
            logger.warning(
                "job.failed",
                extra={
                    "job_id": job_id,
                    "job_type": job_type,
                    "error_code": exc.code.value,
                    "step": context.step,
                },
            )
            return
        except Exception as exc:
            session.rollback()
            self._finish(job_id, JobStatus.FAILED, ErrorCode.INTERNAL, context.step)
            logger.error(
                "job.crashed",
                exc_info=exc,
                extra={
                    "job_id": job_id,
                    "job_type": job_type,
                    "error_code": ErrorCode.INTERNAL.value,
                    "step": context.step,
                },
            )
            return
        finally:
            session.close()
        duration_ms = int((utc_now() - started).total_seconds() * 1000)
        logger.info(
            "job.succeeded",
            extra={"job_id": job_id, "job_type": job_type, "duration_ms": duration_ms},
        )

    def _mark_succeeded(self, session: Session, job_id: int) -> None:
        """Mark the job succeeded in the handler's transaction, or fail that transaction.

        Exactly one ``running`` row must change. If none does, the job was closed meanwhile (for
        example, recovered as abandoned after this worker's lock connection broke): the handler's
        work must then be rolled back, not saved under a job the journal shows as failed.
        """
        result = session.execute(
            update(JobRun)
            .where(JobRun.id == job_id, JobRun.status == JobStatus.RUNNING.value)
            .values(
                status=JobStatus.SUCCEEDED.value,
                finished_at=utc_now(),
                error_code=None,
                error_step=None,
            )
        )
        if getattr(result, "rowcount", 0) != 1:
            raise AppError(ErrorCode.JOB_ABANDONED)

    def _finish(
        self, job_id: int, status: JobStatus, code: StrEnum | None, step: str | None
    ) -> bool:
        """Close a ``running`` job. A job already closed elsewhere is left as it is.

        For example, the database committed "succeeded" but the connection broke before the
        acknowledgement: the failure handler must not overwrite the real result.
        """
        with session_scope(self.sessions) as session:
            result = session.execute(
                update(JobRun)
                .where(JobRun.id == job_id, JobRun.status == JobStatus.RUNNING.value)
                .values(
                    status=status.value,
                    finished_at=utc_now(),
                    error_code=code.value if code else None,
                    error_step=step,
                )
            )
            return bool(getattr(result, "rowcount", 0))
