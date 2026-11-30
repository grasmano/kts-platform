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

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import settings_store
from app.core.config import Environment
from app.core.credentials.service import DatasetStatus
from app.core.jobs import enqueue
from app.core.jobs.models import JobRun, JobStatus
from app.core.settings_store import SettingDefinition
from app.core.types import utc_now
from app.integrations.erply.models import DatasetFreshness
from app.integrations.erply.sync import jobs

BUSINESS_TZ: Final = ZoneInfo("Europe/Tallinn")
RECONCILE_DAYS: Final = 35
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


def _busy(db: Session, job_type: str) -> bool:
    return (
        db.scalar(
            select(JobRun.id)
            .where(
                JobRun.job_type == job_type,
                JobRun.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]),
            )
            .limit(1)
        )
        is not None
    )


def due(
    db: Session, environment: Environment, now: datetime | None = None
) -> list[tuple[str, dict[str, Any]]]:
    """Jobs to queue now: (job type, params)."""
    now = now or utc_now()
    if _setting(db, "enabled") != "on" or not jobs.ready(db, environment):
        return []
    nightly = _nightly_start(now, int(_setting(db, "full_hour")))
    found: list[tuple[str, dict[str, Any]]] = []
    for plan in PLANS:
        job_type = f"erply.{plan.dataset}"
        if _busy(db, job_type):
            continue
        fresh = db.get(DatasetFreshness, plan.dataset)
        last_full = fresh.last_full_at if fresh else None
        last_attempt = fresh.last_attempt_at if fresh else None
        if last_full is None or last_full < nightly:
            params: dict[str, Any] = {"mode": "full"}
            if plan.dataset in {"sales", "purchases"} and last_full is not None:
                params["window_days"] = RECONCILE_DAYS
            found.append((job_type, params))
            continue
        period = timedelta(minutes=int(_setting(db, f"{plan.dataset}_minutes")))
        if last_attempt is None or now - last_attempt >= period:
            mode = "full" if plan.dataset == "stock" else "incremental"
            found.append((job_type, {"mode": mode}))
    return found


def tick(db: Session, environment: Environment, now: datetime | None = None) -> list[int]:
    """Queue what is due; the queued job ids."""
    return [
        enqueue(db, job_type, params, requested_by="schedule")
        for job_type, params in due(db, environment, now)
    ]


def freshness(db: Session, now: datetime | None = None) -> list[DatasetStatus]:
    """State of each data set for the Integrations page and the planning screens (ERP-08)."""
    now = now or utc_now()
    rows: list[DatasetStatus] = []
    for plan in PLANS:
        fresh = db.get(DatasetFreshness, plan.dataset)
        success = fresh.last_success_at if fresh else None
        attempt = fresh.last_attempt_at if fresh else None
        threshold = timedelta(minutes=int(_setting(db, plan.stale_setting)))
        period = timedelta(minutes=int(_setting(db, f"{plan.dataset}_minutes")))
        rows.append(
            DatasetStatus(
                dataset=plan.dataset,
                title_key=plan.title_key,
                last_success_at=success,
                last_attempt_at=attempt,
                last_status=fresh.last_status if fresh else None,
                last_error_code=fresh.last_error_code if fresh else None,
                next_at=(attempt + period) if attempt else None,
                stale=success is None or now - success > threshold,
            )
        )
    return rows


def run_now(db: Session, dataset: str, requested_by: str) -> int:
    """ "Run now" from the Integrations page: an incremental run (stock: full)."""
    if dataset not in {plan.dataset for plan in PLANS}:
        raise KeyError(dataset)
    mode = "full" if dataset == "stock" else "incremental"
    return enqueue(db, f"erply.{dataset}", {"mode": mode}, requested_by=requested_by)
