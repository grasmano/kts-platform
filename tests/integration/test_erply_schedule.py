"""Erply schedule, freshness and the Integrations page state (ERP-07, ERP-08, E10, E13, D-59)."""

import threading
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core import settings_store
from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog
from app.core.credentials import service as credentials
from app.core.credentials.models import RightsMark
from app.core.jobs.models import JobRun
from app.core.security.secret_box import SecretBox
from app.integrations.erply import schedule
from app.integrations.erply.models import DatasetFreshness
from app.worker import run_loop
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.conftest import make_person, post_form, sign_in

pytestmark = pytest.mark.db

KEYS = frozenset(SecretBox.parse(TEST_SECRET_KEYS).keys)

ACTOR = Actor(user_id=None, login="test")
# 10:00 in Tallinn (UTC+2 in winter); the nightly run is at 02:00 local.
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def credentials_with(engine: Engine, mark: RightsMark | None) -> None:
    with Session(engine) as db:
        credentials.replace(
            db,
            SecretBox.parse(TEST_SECRET_KEYS),
            ACTOR,
            "erply",
            credentials.Credentials("123456", "reader", "pw"),
        )
        if mark is not None:
            credentials.set_mark(db, ACTOR, "erply", mark, 1)
        db.commit()


def due(
    engine: Engine, environment: str = "dev", now: datetime = NOW
) -> dict[str, dict[str, object]]:
    with Session(engine) as db:
        return dict(schedule.due(db, environment, now, key_ids=KEYS))  # type: ignore[arg-type]


def freshness_row(engine: Engine, dataset: str, **values: object) -> None:
    with Session(engine) as db:
        row = db.get(DatasetFreshness, dataset) or DatasetFreshness(
            account="123456", dataset=dataset
        )
        for key, value in values.items():
            setattr(row, key, value)
        db.add(row)
        db.commit()


def test_nothing_is_queued_without_credentials_the_mark_or_when_switched_off(
    engine: Engine,
) -> None:
    assert due(engine) == {}
    credentials_with(engine, None)
    assert due(engine) == {}
    with Session(engine) as db:
        credentials.set_mark(db, ACTOR, "erply", RightsMark.DEVELOPMENT, 1)
        db.commit()
    assert due(engine, "prod") == {}  # production needs "verified" (D-59)
    # Stock waits for the first successful catalogue: it is read against it (review WP4).
    assert set(due(engine)) == {"erply.catalog", "erply.sales", "erply.purchases"}
    with Session(engine) as db:
        settings_store.change(db, ACTOR, "integrations.erply.enabled", "off", None)
        db.commit()
    assert due(engine) == {}


def test_first_runs_are_full_then_incremental_by_period_and_nightly_full(engine: Engine) -> None:
    credentials_with(engine, RightsMark.VERIFIED)
    first = due(engine, "prod")
    assert first["erply.sales"] == {"mode": "full"}  # the first load: 24 months (D-28)
    after_night = NOW - timedelta(hours=1)
    for dataset in ("catalog", "stock", "sales", "purchases"):
        freshness_row(
            engine,
            dataset,
            last_full_at=after_night,
            last_attempt_at=after_night,
            last_success_at=after_night,
        )
    plan = due(engine, "prod")
    assert plan == {
        "erply.stock": {"mode": "full"},
        "erply.sales": {"mode": "incremental"},
        "erply.purchases": {"mode": "incremental"},
    }  # catalogue every 4 h
    # Before tonight's run time nothing full is due; after it, the nightly reconciliation.
    tomorrow = NOW + timedelta(days=1)
    nightly = due(engine, "prod", tomorrow)
    assert nightly["erply.sales"] == {"mode": "full", "window_days": 35}
    assert nightly["erply.catalog"] == {"mode": "full"}


def test_a_queued_or_running_job_is_not_queued_again(engine: Engine) -> None:
    credentials_with(engine, RightsMark.DEVELOPMENT)
    with Session(engine) as db:
        ids = schedule.tick(db, "dev", NOW, key_ids=KEYS)
        again = schedule.tick(db, "dev", NOW, key_ids=KEYS)
        db.commit()
        jobs = db.scalars(select(JobRun)).all()
    assert len(ids) == 3 and again == [] and len(jobs) == 3
    assert all(job.requested_by == "schedule" for job in jobs)


def test_periods_and_thresholds_come_from_settings(engine: Engine) -> None:
    credentials_with(engine, RightsMark.DEVELOPMENT)
    recent = NOW - timedelta(minutes=30)
    for dataset in ("catalog", "stock", "sales", "purchases"):
        freshness_row(
            engine,
            dataset,
            last_full_at=NOW - timedelta(hours=1),
            last_attempt_at=recent,
            last_success_at=recent,
        )
    assert due(engine) == {}
    with Session(engine) as db:
        settings_store.change(db, ACTOR, "integrations.erply.stock_minutes", "15", None)
        settings_store.change(db, ACTOR, "integrations.erply.stale_stock_minutes", "20", None)
        db.commit()
        state = {row.dataset: row for row in schedule.freshness(db, "dev", KEYS, NOW)}
    assert set(due(engine)) == {"erply.stock"}
    assert state["stock"].stale and not state["sales"].stale
    assert state["stock"].next_at == NOW  # overdue: due now
    assert state["sales"].next_at == recent + timedelta(minutes=60)


def test_the_integration_page_shows_state_and_runs_a_data_set_now(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    freshness_row(
        engine,
        "stock",
        last_success_at=NOW,
        last_attempt_at=NOW,
        last_status="failed",
        last_error_code="E3008",
    )
    page = client.get("/admin/integrations/erply").text
    assert "Остатки и резервы" in page and "E3008" in page and "устарели" in page
    queued = post_form(
        client, "/admin/integrations/erply", "/admin/integrations/erply/run", {"dataset": "stock"}
    )
    assert queued.status_code == 200 and "поставлена в очередь" in queued.text
    unknown = post_form(
        client, "/admin/integrations/erply", "/admin/integrations/erply/run", {"dataset": "nothing"}
    )
    assert unknown.status_code == 404
    with Session(engine) as db:
        job = db.scalars(select(JobRun)).one()
        entry = db.scalars(
            select(AuditLog).where(AuditLog.action == "integrations.sync_requested")
        ).one()
    assert (job.job_type, job.params, job.requested_by) == (
        "erply.stock",
        {"mode": "full"},
        "admin",
    )
    assert entry.details["dataset"] == "stock"
    settings_page = client.get("/admin/settings/integrations").text
    assert "integrations.erply.stock_minutes" in settings_page


def test_the_worker_asks_the_schedule_at_most_once_a_minute() -> None:
    stop = threading.Event()
    ticks: list[float] = []
    now = [0.0]

    class Idle:
        def recover_abandoned(self) -> int:
            return 0

        def run_once(self) -> bool:
            now[0] += 20
            if now[0] >= 200:
                stop.set()
            return False

    run_loop(Idle(), stop, 0.0, tick=lambda: ticks.append(now[0]), clock=lambda: now[0])
    assert ticks == [0.0, 60.0, 120.0, 180.0]
