"""Erply synchronisation schedule and freshness (ERP-07, ERP-08, D-47, D-53, D-59, D-64).

The administrator sets the period of each data set, the hour of the nightly full run and the
freshness thresholds in Settings → Integrations (section permission ``core.integrations``). The
worker asks ``due`` about once a minute and queues what is due; nothing is queued while the
integration is switched off, has no credentials or lacks the rights mark for the environment.

- An incremental run follows the period; the first run of a data set and the nightly run are
  full. The nightly sales and purchase run reconciles the last 35 days; the very first one loads
  24 months (D-28).
- Freshness counts from the last successful run (D-53): older than its threshold is stale.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import settings_store
from app.core.config import Environment
from app.core.credentials import service as credentials
from app.core.credentials.service import DatasetStatus
from app.core.jobs import enqueue
from app.core.jobs.models import JobRun, JobStatus
from app.core.settings_store import SettingDefinition
from app.core.types import utc_now
from app.integrations.erply.models import DatasetFreshness
from app.integrations.erply.sync import engine, jobs

BUSINESS_TZ: Final = ZoneInfo("Europe/Tallinn")
RECONCILE_DAYS: Final = 35
RETRY_AFTER: Final = timedelta(minutes=15)
PREFIX: Final = "integrations.erply."


@dataclass(frozen=True)
class DatasetPlan:
    dataset: str
    title_key: str
    default_minutes: int
    minimum: int
    stale_setting: str


PLANS: Final = (
    DatasetPlan("catalog", "erply.ui.dataset.catalog", 240, 60, "stale_catalog_minutes"),
    DatasetPlan("stock", "erply.ui.dataset.stock", 60, 15, "stale_stock_minutes"),
    DatasetPlan("sales", "erply.ui.dataset.sales", 60, 15, "stale_documents_minutes"),
    DatasetPlan("purchases", "erply.ui.dataset.purchases", 60, 15, "stale_documents_minutes"),
)


def setting_definitions() -> list[SettingDefinition]:
    items = [
        SettingDefinition(
            key=PREFIX + "enabled",
            title_key="erply.ui.setting.enabled",
            default="on",
            section="integrations",
            choices=("on", "off"),
        ),
        SettingDefinition(
            key=PREFIX + "full_hour",
            title_key="erply.ui.setting.full_hour",
            default=2,
            section="integrations",
            integer=True,
            minimum=0,
            maximum=23,
        ),
    ]
    for plan in PLANS:
        items.append(
            SettingDefinition(
                key=f"{PREFIX}{plan.dataset}_minutes",
                title_key=f"erply.ui.setting.{plan.dataset}_minutes",
                default=plan.default_minutes,
                section="integrations",
                integer=True,
                minimum=plan.minimum,
                maximum=1440,
            )
        )
    for key, default in (
        ("stale_catalog_minutes", 1440),
        ("stale_stock_minutes", 180),
        ("stale_documents_minutes", 360),
    ):
        items.append(
            SettingDefinition(
                key=PREFIX + key,
                title_key=f"erply.ui.setting.{key}",
                default=default,
                section="integrations",
                integer=True,
                minimum=15,
                maximum=10080,
            )
        )
    return items


def _setting(db: Session, name: str) -> Any:
    return settings_store.current(db, PREFIX + name)


def _nightly_start(now: datetime, hour: int) -> datetime:
    """The most recent nightly run time at or before ``now`` (business time zone)."""
    local = now.astimezone(BUSINESS_TZ)
    start = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if start > local:
        start -= timedelta(days=1)
    return start


def _job(db: Session, job_type: str) -> int | None:
    """A queued or running job of the type."""
    found = db.scalar(
        select(JobRun.id)
        .where(
            JobRun.job_type == job_type,
            JobRun.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]),
        )
        .order_by(JobRun.id)
        .limit(1)
    )
    return int(found) if found is not None else None


def _quota_pause_until(db: Session) -> datetime | None:
    """The pause after Erply's hourly quota for the working account, kept when the error came
    (``account_state``); every job checks it again before sending (review WP4)."""
    row = credentials.active(db, jobs.INTEGRATION)
    return engine.quota_until(db, row.account) if row is not None else None


def _plan_next(
    db: Session, plan: DatasetPlan, now: datetime, pause_until: datetime | None
) -> tuple[datetime, dict[str, Any]] | None:
    """When the data set is next due and with which parameters; None: not until something
    else changes (the catalogue for stock)."""
    fresh = db.get(DatasetFreshness, plan.dataset)
    if plan.dataset == "stock":
        catalog = db.get(DatasetFreshness, "catalog")
        if catalog is None or catalog.last_success_at is None:
            return None  # stock is read against the catalogue (review WP4)
    last_full = fresh.last_full_at if fresh else None
    last_attempt = fresh.last_attempt_at if fresh else None
    if not _owned(db, fresh):
        last_full = None  # marks of another or no known account: a full load first
    nightly = _nightly_start(now, int(_setting(db, "full_hour")))
    next_nightly = nightly + timedelta(days=1)
    params: dict[str, Any]
    if last_full is None or last_full < nightly:
        params = {"mode": "full"}
        if plan.dataset in {"sales", "purchases"} and last_full is not None:
            params["window_days"] = RECONCILE_DAYS
        when = now
    else:
        period = timedelta(minutes=int(_setting(db, f"{plan.dataset}_minutes")))
        params = {"mode": "full" if plan.dataset == "stock" else "incremental"}
        when = now if last_attempt is None else max(now, last_attempt + period)
        if when >= next_nightly:
            when, params = next_nightly, {"mode": "full"}
            if plan.dataset in {"sales", "purchases"}:
                params["window_days"] = RECONCILE_DAYS
    # A failed run is not repeated at once: a pause from the moment it ended (review WP4).
    if fresh and fresh.last_status == "failed":
        ended = fresh.last_finished_at or last_attempt
        if ended is not None:
            when = max(when, ended + RETRY_AFTER)
    if pause_until is not None:
        when = max(when, pause_until)
    return when, params


def _owned(db: Session, fresh: DatasetFreshness | None) -> bool:
    """Whether the data set's marks belong to the working account."""
    if fresh is None:
        return True
    working = credentials.active(db, jobs.INTEGRATION)
    return working is not None and fresh.account == working.account


def blocked(db: Session, environment: Environment, key_ids: frozenset[str]) -> str | None:
    """Why the schedule cannot run now, as a message key; None when it can (D-59, D-64)."""
    if _setting(db, "enabled") != "on":
        return "erply.ui.blocked.off"
    row = credentials.active(db, jobs.INTEGRATION)
    if row is None:
        return "erply.ui.blocked.no_credentials"
    if not jobs.rights_allowed(row.rights_mark, environment):
        return "erply.ui.blocked.no_mark"
    # The key of the working version itself: a restored database may hold a version encrypted
    # with a key this server does not have (review WP4).
    if row.key_id is None or row.key_id not in key_ids:
        return "erply.ui.blocked.no_key"
    return None


def _queue_lock(db: Session, job_type: str) -> None:
    """Serialise "is a run of this data set queued?" and queueing one, for the schedule and the
    "run now" button alike (review WP4)."""
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext("erply.queue:" + job_type))))


def due(
    db: Session,
    environment: Environment,
    now: datetime | None = None,
    *,
    key_ids: frozenset[str],
) -> list[tuple[str, dict[str, Any]]]:
    """Jobs to queue now: (job type, params)."""
    now = now or utc_now()
    if blocked(db, environment, key_ids) is not None:
        return []
    pause_until = _quota_pause_until(db)
    found: list[tuple[str, dict[str, Any]]] = []
    for plan in PLANS:
        job_type = f"erply.{plan.dataset}"
        if _job(db, job_type) is not None:
            continue
        planned = _plan_next(db, plan, now, pause_until)
        if planned is not None and planned[0] <= now:
            found.append((job_type, planned[1]))
    return found


def tick(
    db: Session,
    environment: Environment,
    now: datetime | None = None,
    *,
    key_ids: frozenset[str],
) -> list[int]:
    """Queue what is due; the queued job ids. Each data set is checked again under its queue
    lock just before queueing."""
    queued: list[int] = []
    for job_type, params in due(db, environment, now, key_ids=key_ids):
        _queue_lock(db, job_type)
        if _job(db, job_type) is None:
            queued.append(enqueue(db, job_type, params, requested_by="schedule"))
    return queued


def freshness(
    db: Session, environment: Environment, key_ids: frozenset[str], now: datetime | None = None
) -> list[DatasetStatus]:
    """State of each data set for the Integrations page and the planning screens (ERP-08). A
    queued or running data set shows that instead of a time; otherwise the next run follows the
    same rules as ``due``; none while the schedule cannot run."""
    now = now or utc_now()
    active = blocked(db, environment, key_ids) is None
    pause_until = _quota_pause_until(db) if active else None
    rows: list[DatasetStatus] = []
    for plan in PLANS:
        fresh = db.get(DatasetFreshness, plan.dataset)
        # Marks of another or no known account are not this account's freshness (review WP4).
        success = fresh.last_success_at if fresh is not None and _owned(db, fresh) else None
        threshold = timedelta(minutes=int(_setting(db, plan.stale_setting)))
        queue = _queue_state(db, f"erply.{plan.dataset}")
        planned = _plan_next(db, plan, now, pause_until) if active and queue is None else None
        rows.append(
            DatasetStatus(
                dataset=plan.dataset,
                title_key=plan.title_key,
                last_success_at=success,
                last_attempt_at=fresh.last_attempt_at if fresh else None,
                last_status=fresh.last_status if fresh else None,
                last_error_code=fresh.last_error_code if fresh else None,
                next_at=planned[0] if planned is not None else None,
                stale=success is None or now - success > threshold,
                queue=queue,
            )
        )
    return rows


def _queue_state(db: Session, job_type: str) -> str | None:
    """'running', 'queued' or None for the job type."""
    statuses = set(
        db.scalars(
            select(JobRun.status).where(
                JobRun.job_type == job_type,
                JobRun.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]),
            )
        )
    )
    if JobStatus.RUNNING.value in statuses:
        return "running"
    if JobStatus.QUEUED.value in statuses:
        return "queued"
    return None


def run_now(db: Session, dataset: str, requested_by: str) -> int:
    """ "Run now" from the Integrations page. A queued or running run of the data set is reused:
    a second one would only spend requests (review WP4). Checked and queued under the same lock
    as the schedule's."""
    if dataset not in {plan.dataset for plan in PLANS}:
        raise KeyError(dataset)
    job_type = f"erply.{dataset}"
    _queue_lock(db, job_type)
    existing = _job(db, job_type)
    if existing is not None:
        return existing
    mode = "full" if dataset == "stock" else "incremental"
    return enqueue(db, job_type, {"mode": mode}, requested_by=requested_by)
