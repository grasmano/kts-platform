"""Action journal: append-only grants, retention function, contents, export (S06, S07, S09, S17)."""

import io
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session

from app.core.audit import journal, retention
from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog
from app.core.jobs import JobRun, JobStatus, Worker
from app.core.types import utc_now
from app.worker import build_registry
from tests.integration.conftest import make_person, post_form, sign_in

pytestmark = pytest.mark.db


def add_entry(
    engine: Engine, action: str = "auth.login", age_days: int = 0, **details: object
) -> None:
    with Session(engine) as db:
        db.add(
            AuditLog(
                occurred_at=utc_now() - timedelta(days=age_days),
                actor_login="seed",
                module="core",
                action=action,
                outcome="success",
                details=details,
            )
        )
        db.commit()


def test_application_role_cannot_change_or_delete_journal_rows(
    app_engine: Engine, engine: Engine
) -> None:
    add_entry(engine)
    with app_engine.connect() as connection:
        assert connection.execute(text("SELECT current_user")).scalar() == "kts_app"
        for statement in (
            "UPDATE core.audit_log SET action = 'x'",
            "DELETE FROM core.audit_log",
            "TRUNCATE core.audit_log",
        ):
            with pytest.raises(ProgrammingError, match="permission denied"):
                connection.execute(text(statement))
            connection.rollback()
        # Appending works.
        connection.execute(
            text(
                "INSERT INTO core.audit_log (occurred_at, actor_login, module, "
                "action, outcome, details) VALUES (now(), 'x', 'core', 'a', "
                "'success', '{}')"
            )
        )
        connection.rollback()


def test_application_login_is_not_privileged(app_engine: Engine, engine: Engine) -> None:
    """The login itself (not only the role it sets) is unprivileged: RESET ROLE gains nothing."""
    add_entry(engine)
    with app_engine.connect() as connection:
        login, superuser = connection.execute(
            text("SELECT session_user, rolsuper FROM pg_roles WHERE rolname = session_user")
        ).one()
        assert (login, superuser) == ("kts_web", False)
        connection.execute(text("RESET ROLE"))
        with pytest.raises(ProgrammingError, match="permission denied"):
            connection.execute(text("DELETE FROM core.audit_log"))


def test_application_role_has_no_ddl(app_engine: Engine) -> None:
    with app_engine.connect() as connection:
        with pytest.raises(ProgrammingError, match="permission denied"):
            connection.execute(text("CREATE TABLE core.evil (id int)"))


def test_purge_removes_only_rows_older_than_retention(app_engine: Engine, engine: Engine) -> None:
    add_entry(engine, age_days=800)  # older than 24 months
    add_entry(engine, age_days=600)  # younger than 24 months
    with app_engine.begin() as connection:
        removed = connection.execute(text("SELECT core.purge_audit_log()")).scalar()
    assert removed == 1
    with Session(engine) as db:
        actions = db.scalars(select(AuditLog.action).order_by(AuditLog.id)).all()
    assert actions == ["auth.login", "audit.purged"]


def test_the_schedule_queues_a_purge_once_a_day(engine: Engine) -> None:
    """Gate 5, slice 8: the purge job was registered, but nothing queued it."""
    with Session(engine) as db:
        first = retention.tick(db)
        assert first is not None
        # Within the day: nothing more, also 23 hours on.
        assert retention.tick(db) is None
        assert retention.tick(db, utc_now() + timedelta(hours=23)) is None
        # A day later (the first run done): the next purge.
        db.execute(
            update(JobRun)
            .where(JobRun.id == first)
            .values(
                status=JobStatus.SUCCEEDED.value,
                queued_at=utc_now() - timedelta(days=1, minutes=1),
            )
        )
        later = retention.tick(db)
        assert later is not None and later != first
        assert retention.tick(db) is None
        jobs = db.scalars(select(JobRun).where(JobRun.job_type == retention.JOB)).all()
        assert [job.requested_by for job in jobs] == ["schedule:daily"] * 2
        db.rollback()


def test_the_worker_purges_as_the_application_login(app_engine: Engine, engine: Engine) -> None:
    """The queued purge runs through the worker's registry, with the application's own rights:
    an old row goes, the purge is journalled with its count."""
    add_entry(engine, age_days=800)
    with Session(engine) as db:
        assert retention.tick(db) is not None
        db.commit()
    assert Worker(app_engine, build_registry()).run_once() is True
    with Session(engine) as db:
        job = db.scalars(select(JobRun).where(JobRun.job_type == retention.JOB)).one()
        entries = db.scalars(select(AuditLog).order_by(AuditLog.id)).all()
    assert job.status == JobStatus.SUCCEEDED.value
    assert [(entry.action, entry.details.get("count")) for entry in entries] == [
        ("audit.purged", 1)
    ]


def test_financial_values_never_reach_the_journal(engine: Engine) -> None:
    with Session(engine) as db:
        journal.write(
            db,
            Actor(user_id=None, login="t"),
            module="core",
            action="settings.changed",
            details={
                "key": "x",
                "before": {"purchase_price": "12.50"},
                "after": {"purchase_price": "13.10"},
                "secret": "dropped",
            },
        )
        db.commit()
        entry = db.scalars(select(AuditLog)).one()
    assert entry.details["before"] == {"purchase_price": "changed"}
    assert entry.details["after"] == {"purchase_price": "changed"}
    assert "secret" not in entry.details and entry.details["dropped_keys"] == 1


def test_login_at_event_time_survives_a_rename(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    from tests.integration.conftest import other_client

    admin_client = other_client(app)
    sign_in(admin_client, admin)
    post_form(
        admin_client,
        f"/admin/users/{person.id}",
        f"/admin/users/{person.id}",
        {"login": "anna.k", "display_name": "Anna K", "is_active": "on"},
    )
    with Session(engine) as db:
        logins = db.scalars(
            select(AuditLog.actor_login).where(
                AuditLog.action == "auth.login", AuditLog.actor_user_id == person.id
            )
        ).all()
    assert logins == ["anna"]
    card = admin_client.get(f"/admin/users/{person.id}").text
    assert "anna.k" in card


def test_user_card_shows_last_login_and_last_failure(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    person = make_person(engine, app, "anna")
    post_form(client, "/login", "/login", {"login": "anna", "password": "wrong one entirely"})
    sign_in(client, admin)
    card = client.get(f"/admin/users/{person.id}").text
    assert card.count("—") >= 1  # never signed in
    users = client.get("/admin/users").text
    assert "anna" in users


def test_export_is_formula_safe_and_journalled(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    add_entry(
        engine,
        action="users.updated",
        changed=["display_name"],
        before={"display_name": '=HYPERLINK("http://evil")'},
    )
    auditor = make_person(engine, app, "auditor", ("core.auditor",))
    sign_in(client, auditor)
    response = post_form(client, "/admin/audit", "/admin/audit/export", {})
    assert response.status_code == 200
    sheet = load_workbook(io.BytesIO(response.content), read_only=True).active
    assert sheet is not None
    cells = [
        cell for row in sheet.iter_rows(values_only=True) for cell in row if isinstance(cell, str)
    ]
    assert not any(cell.startswith("=") for cell in cells)
    with Session(engine) as db:
        exported = db.scalar(
            select(func.count()).select_from(AuditLog).where(AuditLog.action == "audit.exported")
        )
    assert exported == 1
