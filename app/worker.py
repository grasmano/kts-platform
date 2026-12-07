"""Worker process: runs queued background jobs (D-07). Run: ``python -m app.worker``.

Composition root for job handlers: modules register their job types here as they are delivered
(Erply synchronisation in WP4, recalculation in WP6). The schedules are asked once a minute what is
due: Erply's (ERP-07; it queues nothing without credentials and the rights mark, D-59), the
recalculation's, and once a day the journal retention's and the session cleanup's.

The worker survives a database outage: every failure is logged through ``SafeFormatter``
(without exception text), the loop pauses and retries, and abandoned ``running`` jobs are
recovered on start and again once the database answers after an error.
"""

import logging
import signal
import threading
import time
from collections.abc import Callable
from types import FrameType
from typing import Final, Protocol

from app.core.audit import retention as audit_retention
from app.core.auth import cleanup as session_cleanup
from app.core.config import Settings, get_settings
from app.core.db import create_db_engine, create_session_factory, session_scope
from app.core.jobs import JobRegistry, Worker
from app.core.logging import configure_logging
from app.core.security.secret_box import SecretBox
from app.integrations import erply
from app.integrations.erply import schedule as erply_schedule
from app.integrations.erply.sync import jobs as erply_jobs
from app.modules import logistics_audit, supply_planner
from app.modules.supply_planner.services import run as planning_run

logger = logging.getLogger(__name__)

# How often the schedule is asked what is due (ERP-07).
TICK_SECONDS: Final = 60.0

# The modules' error codes, texts and journal keys (D-06: the core imports no module).
logistics_audit.register()
supply_planner.register()
erply.register()


class JobWorker(Protocol):
    def recover_abandoned(self) -> int: ...

    def run_once(self) -> bool: ...


def build_registry(settings: Settings | None = None) -> JobRegistry:
    registry = JobRegistry()
    # Journal retention, once a day (app/core/audit/retention.py).
    registry.register(audit_retention.JOB, audit_retention.purge)
    # Ended sessions and one-time links, once a day (app/core/auth/cleanup.py).
    registry.register(session_cleanup.JOB, session_cleanup.run)
    # Supply Planner runs after synchronisation, changes and each business day (D-47, D-62).
    registry.register(planning_run.JOB, planning_run.make_handler())
    if settings is not None:
        # Erply synchronisation (WP4): the credentials' key from the server environment (D-64).
        spec = settings.secret_keys.get_secret_value().strip() if settings.secret_keys else ""
        box = SecretBox.parse(spec) if spec else None
        for dataset in erply_jobs.DATASETS:
            registry.register(
                f"erply.{dataset}", erply_jobs.make_handler(dataset, box, settings.environment)
            )
    return registry


def run_loop(
    worker: JobWorker,
    stop: threading.Event,
    poll_seconds: float,
    tick: Callable[[], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Run jobs until stopped. ``tick`` queues scheduled jobs, at most once a minute."""
    needs_recovery = True
    last_tick: float | None = None
    while not stop.is_set():
        try:
            if needs_recovery:
                recovered = worker.recover_abandoned()
                needs_recovery = False
                logger.info("worker.recovered", extra={"count": recovered})
            if tick is not None and (last_tick is None or clock() - last_tick >= TICK_SECONDS):
                last_tick = clock()
                tick()
            ran = worker.run_once()
        except Exception as exc:
            # The database may be restarting: log safely, pause, recover once it answers.
            logger.error("worker.loop_error", exc_info=exc)
            needs_recovery = True
            ran = False
        if not ran:
            stop.wait(poll_seconds)


def main() -> None:
    configure_logging()
    settings = get_settings()
    engine = create_db_engine(settings, "worker")
    stop = threading.Event()

    def request_stop(signum: int, _frame: FrameType | None) -> None:
        logger.info("worker.stopping")
        stop.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    logger.info("worker.started")
    try:
        factory = create_session_factory(engine)
        spec = settings.secret_keys.get_secret_value().strip() if settings.secret_keys else ""
        # The key versions this worker can decrypt; the schedule checks the working version's.
        key_ids = frozenset(SecretBox.parse(spec).keys) if spec else frozenset()

        def schedule_tick() -> None:
            with session_scope(factory) as db:
                erply_schedule.tick(db, settings.environment, key_ids=key_ids)
            with session_scope(factory) as db:
                planning_run.tick(db)
            with session_scope(factory) as db:
                audit_retention.tick(db)
            with session_scope(factory) as db:
                session_cleanup.tick(db)

        run_loop(
            Worker(engine, build_registry(settings)),
            stop,
            settings.worker_poll_seconds,
            schedule_tick,
        )
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
