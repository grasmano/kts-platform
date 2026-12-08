"""Versioned settings (P02) and the technical errors screen (S16)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core.audit.models import AuditLog, SettingVersion
from app.core.db import create_session_factory, session_scope
from app.core.errors import AppError, ErrorCode
from app.core.jobs import JobContext, JobRegistry, Worker, enqueue
from tests.integration.conftest import make_person, post_form, sign_in

pytestmark = pytest.mark.db


def test_setting_change_creates_a_version_and_keeps_the_old_value(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    post_form(
        client,
        "/admin/settings",
        "/admin/settings/core.default_language",
        {"value": "en", "comment": "team works in English"},
    )
    post_form(client, "/admin/settings", "/admin/settings/core.default_language", {"value": "ru"})
    with Session(engine) as db:
        versions = db.scalars(select(SettingVersion).order_by(SettingVersion.id)).all()
        changes = db.scalars(select(AuditLog).where(AuditLog.action == "settings.changed")).all()
    assert [v.value for v in versions] == ["en", "ru"]
    assert all(v.created_by_login == "admin" for v in versions)
    assert [c.details["before"] for c in changes] == ["ru", "en"]
    page = client.get("/admin/settings/platform").text
    assert "team works in English" in page


def test_invalid_setting_value_is_refused(engine: Engine, app: FastAPI, client: TestClient) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    response = post_form(
        client, "/admin/settings", "/admin/settings/core.default_language", {"value": "de"}
    )
    assert response.status_code == 422
    unknown = post_form(client, "/admin/settings", "/admin/settings/core.nothing", {"value": "x"})
    assert unknown.status_code == 404


def test_failed_job_is_visible_with_code_time_and_step(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    def broken(context: JobContext) -> None:
        context.set_step("load_rows")
        raise AppError(ErrorCode.DATABASE_UNAVAILABLE)

    registry = JobRegistry()
    registry.register("test.broken", broken)
    with session_scope(create_session_factory(engine)) as db:
        enqueue(db, "test.broken", requested_by="test")
    Worker(engine, registry).run_once()
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    page = client.get("/admin/errors").text
    assert "test.broken" in page and "E1001" in page and "load_rows" in page
    assert "База данных недоступна" in page
    assert "Traceback" not in page
