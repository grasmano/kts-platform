"""Job queue and worker on PostgreSQL (D-07, D-47, ARCHITECTURE §7)."""

import logging
import threading
import time

import pytest
from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from app.core.db import create_session_factory, session_scope
from app.core.errors import AppError, ErrorCode
from app.core.jobs import JobContext, JobRegistry, JobRun, JobStatus, Worker, enqueue, lock_key

pytestmark = pytest.mark.db


def queue(engine: Engine, job_type: str, params: dict[str, object] | None = None) -> int:
    with session_scope(create_session_factory(engine)) as session:
        return enqueue(session, job_type, params, requested_by="test")


def job(engine: Engine, job_id: int) -> JobRun:
    with Session(engine) as session:
        found = session.get(JobRun, job_id)
        assert found is not None
        session.expunge(found)
        return found


def test_same_type_and_params_collapse_while_queued(engine: Engine) -> None:
    first = queue(engine, "test.recalc", {"sku": 1})
    assert queue(engine, "test.recalc", {"sku": 1}) == first
    assert queue(engine, "test.recalc", {"sku": 2}) != first
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(JobRun)) == 2


def test_concurrent_triggers_collapse_into_one_job(engine: Engine) -> None:
    """The second caller waits for the first transaction and then reuses its row."""
    factory = create_session_factory(engine)
    first = factory()
    first_id = enqueue(first, "test.race", {"sku": 7}, requested_by="first")  # not committed yet
    second_ids: list[int] = []

    def second_trigger() -> None:
        with session_scope(factory) as session:
            second_ids.append(enqueue(session, "test.race", {"sku": 7}, requested_by="second"))

    thread = threading.Thread(target=second_trigger)
    thread.start()
    time.sleep(0.5)  # the second insert is now blocked on the unique index
    assert second_ids == []
    first.commit()
    first.close()
    thread.join(timeout=10)

    assert second_ids == [first_id]
    with Session(engine) as session:
        count = session.scalar(
            select(func.count()).select_from(JobRun).where(JobRun.job_type == "test.race")
        )
    assert count == 1


def test_handler_work_and_success_status_commit_together(engine: Engine) -> None:
    def handler(context: JobContext) -> None:
        enqueue(context.session, "test.follow_up", requested_by="handler")

    registry = JobRegistry()
    registry.register("test.chain", handler)
    job_id = queue(engine, "test.chain")
    Worker(engine, registry).run_once()
    with Session(engine) as session:
        follow_up = session.scalars(select(JobRun).where(JobRun.job_type == "test.follow_up")).all()
        status = session.get(JobRun, job_id)
    assert len(follow_up) == 1
    assert status is not None and status.status == JobStatus.SUCCEEDED.value


class StatusWriteFails(Worker):
    """The handler succeeds; writing "succeeded" fails, as a lost connection would."""

    def _mark_succeeded(self, session: Session, job_id: int) -> None:
        super()._mark_succeeded(session, job_id)
        raise ConnectionError("connection lost before commit")


def test_failure_while_writing_success_rolls_the_work_back(engine: Engine) -> None:
    def handler(context: JobContext) -> None:
        enqueue(context.session, "test.follow_up", requested_by="handler")

    registry = JobRegistry()
    registry.register("test.chain", handler)
    job_id = queue(engine, "test.chain")
    StatusWriteFails(engine, registry).run_once()
    with Session(engine) as session:
        follow_up = session.scalars(select(JobRun).where(JobRun.job_type == "test.follow_up")).all()
    assert follow_up == []
    assert job(engine, job_id).error_code == "E1000"


def test_work_is_rolled_back_when_the_job_was_closed_meanwhile(engine: Engine) -> None:
    """Another worker recovered the job as abandoned while the handler was still running."""

    def handler(context: JobContext) -> None:
        enqueue(context.session, "test.follow_up", requested_by="handler")
        with session_scope(create_session_factory(engine)) as other:
            row = other.get(JobRun, context.job_id)
            assert row is not None
            row.status = JobStatus.FAILED.value
            row.error_code = ErrorCode.JOB_ABANDONED.value

    registry = JobRegistry()
    registry.register("test.closed", handler)
    job_id = queue(engine, "test.closed")
    Worker(engine, registry).run_once()

    with Session(engine) as session:
        follow_up = session.scalars(select(JobRun).where(JobRun.job_type == "test.follow_up")).all()
    assert follow_up == []
    closed = job(engine, job_id)
    assert (closed.status, closed.error_code) == (JobStatus.FAILED.value, "E1010")


def test_a_finished_job_is_not_overwritten_by_a_late_failure(engine: Engine) -> None:
    registry = JobRegistry()
    registry.register("test.done", lambda context: None)
    job_id = queue(engine, "test.done")
    worker = Worker(engine, registry)
    worker.run_once()
    assert worker._finish(job_id, JobStatus.FAILED, ErrorCode.INTERNAL, None) is False
    assert job(engine, job_id).status == JobStatus.SUCCEEDED.value


def test_enqueue_works_under_generic_prepared_plans(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as connection:
        connection.execute(text("SET plan_cache_mode = force_generic_plan"))
        session = Session(bind=connection)
        ids = [
            enqueue(session, "test.generic", {"n": n % 2}, requested_by="test") for n in range(8)
        ]
        assert len(set(ids)) == 2
        session.rollback()
        session.close()


def test_after_a_run_a_new_trigger_queues_a_new_job(engine: Engine) -> None:
    registry = JobRegistry()
    registry.register("test.recalc", lambda context: None)
    first = queue(engine, "test.recalc")
    assert Worker(engine, registry).run_once() is True
    assert queue(engine, "test.recalc") != first


def test_successful_job_commits_its_work_and_is_recorded(engine: Engine) -> None:
    seen: list[object] = []

    def handler(context: JobContext) -> None:
        context.set_step("count")
        seen.append(context.params["sku"])

    registry = JobRegistry()
    registry.register("test.ok", handler)
    job_id = queue(engine, "test.ok", {"sku": 42})

    assert Worker(engine, registry).run_once() is True
    finished = job(engine, job_id)
    assert seen == [42]
    assert finished.status == JobStatus.SUCCEEDED.value
    assert finished.attempts == 1
    assert finished.started_at is not None and finished.finished_at is not None
    assert finished.error_code is None


def test_empty_queue_runs_nothing(engine: Engine) -> None:
    assert Worker(engine, JobRegistry()).run_once() is False


def test_expected_failure_records_code_and_step(engine: Engine) -> None:
    def handler(context: JobContext) -> None:
        context.set_step("load")
        raise AppError(ErrorCode.DATABASE_UNAVAILABLE)

    registry = JobRegistry()
    registry.register("test.fail", handler)
    job_id = queue(engine, "test.fail")
    Worker(engine, registry).run_once()

    failed = job(engine, job_id)
    assert (failed.status, failed.error_code, failed.error_step) == ("failed", "E1001", "load")


def test_crash_records_internal_code_without_text(
    engine: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    def handler(context: JobContext) -> None:
        context.set_step("parse")
        raise RuntimeError("client Jane Doe owes 100")

    registry = JobRegistry()
    registry.register("test.crash", handler)
    job_id = queue(engine, "test.crash")
    with caplog.at_level(logging.ERROR):
        Worker(engine, registry).run_once()

    crashed = job(engine, job_id)
    assert (crashed.status, crashed.error_code, crashed.error_step) == ("failed", "E1000", "parse")
    assert any(record.msg == "job.crashed" for record in caplog.records)


def test_handler_work_is_rolled_back_on_failure(engine: Engine) -> None:
    def handler(context: JobContext) -> None:
        enqueue(context.session, "test.side_effect", requested_by="handler")
        raise AppError(ErrorCode.INTERNAL)

    registry = JobRegistry()
    registry.register("test.rollback", handler)
    queue(engine, "test.rollback")
    Worker(engine, registry).run_once()
    with Session(engine) as session:
        side = session.scalars(select(JobRun).where(JobRun.job_type == "test.side_effect")).all()
    assert side == []


def test_type_locked_elsewhere_is_not_run(engine: Engine) -> None:
    ran: list[str] = []
    registry = JobRegistry()
    registry.register("test.locked", lambda context: ran.append("locked"))
    registry.register("test.free", lambda context: ran.append("free"))
    locked_id = queue(engine, "test.locked")
    queue(engine, "test.free")

    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as other_worker:
        assert other_worker.execute(
            select(func.pg_try_advisory_lock(lock_key("test.locked")))
        ).scalar()
        worker = Worker(engine, registry)
        assert worker.run_once() is True
        assert worker.run_once() is False
        other_worker.execute(select(func.pg_advisory_unlock(lock_key("test.locked"))))

    assert ran == ["free"]
    assert job(engine, locked_id).status == JobStatus.QUEUED.value


def test_unknown_type_fails_with_its_code(engine: Engine) -> None:
    job_id = queue(engine, "test.nobody")
    Worker(engine, JobRegistry()).run_once()
    assert job(engine, job_id).error_code == "E1011"


def test_abandoned_running_job_is_marked_failed(engine: Engine) -> None:
    abandoned = queue(engine, "test.abandoned")
    held = queue(engine, "test.held")
    with session_scope(create_session_factory(engine)) as session:
        for job_id in (abandoned, held):
            row = session.get(JobRun, job_id)
            assert row is not None
            row.status = JobStatus.RUNNING.value

    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as live_worker:
        live_worker.execute(select(func.pg_try_advisory_lock(lock_key("test.held"))))
        assert Worker(engine, JobRegistry()).recover_abandoned() == 1
        live_worker.execute(select(func.pg_advisory_unlock(lock_key("test.held"))))

    assert job(engine, abandoned).error_code == "E1010"
    assert job(engine, held).status == JobStatus.RUNNING.value


def test_lock_key_is_stable_and_distinct() -> None:
    assert lock_key("erply.stock") == lock_key("erply.stock")
    assert lock_key("erply.stock") != lock_key("erply.sales")
    assert -(2**63) <= lock_key("erply.stock") < 2**63


def test_registry_refuses_duplicates() -> None:
    registry = JobRegistry()
    registry.register("test.one", lambda context: None)
    with pytest.raises(ValueError):
        registry.register("test.one", lambda context: None)
