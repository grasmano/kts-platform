"""The planning table, the module's navigation and the rule registry screen (WP6 slice 12; SUP-14,
SUP-15, SP09, SP11, E03, the [P2] of WP5 review). The world and the hand calculation are those of
``test_supply_planner_run``: 168 to order by 1 March 2027, the deadline missed."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.core.jobs.models import JobRun
from app.modules.supply_planner.services import rules
from app.modules.supply_planner.services import run as planning_run
from tests.integration.conftest import make_person, other_client, post_form, sign_in
from tests.integration.test_supply_planner_run import NOW, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]  # fixtures of the run test
TABLE = "/supply-planner/"


def test_viewers_see_the_table_without_money_and_reach_data_quality(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
) -> None:
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    empty = client.get(TABLE)
    assert empty.status_code == 200 and "Расчёта ещё не было" in empty.text
    planning_run.run_all(factory, "test", NOW)
    page = client.get(TABLE).text
    assert "SKU-1" in page and ">168<" in page and "01.03.2027" in page
    assert "срок пропущен" in page and "допущение" in page
    assert "70" in page and "не предотвратить заказом" in page
    assert "Ориентировочно" not in page  # money only with financials
    # The [P2] of WP5 review: the data quality screen is linked for viewers.
    assert 'href="/supply-planner/data-quality"' in page
    assert "/supply-planner/admin/rules" not in page and "Пересчитать" not in page
    assert client.get("/supply-planner/data-quality").status_code == 200
    assert 'href="/supply-planner/"' in client.get("/").text  # the module is in the navigation


def test_financials_see_the_cost_columns(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
) -> None:
    planning_run.run_all(factory, "test", NOW)
    sign_in(
        client,
        make_person(engine, app, "buyer", ("supply_planner.viewer", "supply_planner.financials")),
    )
    page = client.get(TABLE).text
    assert "Ориентировочно" in page and "нет цены" in page
    # Owner, UAT of Gate 5: without a default container type no rate is looked up; the table
    # says so instead of "no rate".
    assert "не выбран тип контейнера по умолчанию" in page and "нет ставки" not in page


def test_filters_by_mark(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
) -> None:
    planning_run.run_all(factory, "test", NOW)
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    assert "SKU-1" in client.get(TABLE, params={"flagged": "missed_deadline"}).text
    assert "SKU-1" not in client.get(TABLE, params={"flagged": "possible_double_count"}).text
    assert client.get(TABLE, params={"sort": "nonsense"}).status_code == 422


def test_recalculate_needs_edit_and_is_journalled(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    refused = post_form(client, TABLE, "/supply-planner/recalculate", {})
    assert refused.status_code == 403
    planner = other_client(app)
    sign_in(planner, make_person(engine, app, "planner", ("supply_planner.editor",)))
    for _ in range(2):
        done = post_form(planner, TABLE, "/supply-planner/recalculate", {}, follow_redirects=False)
        assert done.status_code == 303
    with Session(engine) as db:
        jobs = db.scalars(select(JobRun).where(JobRun.job_type == planning_run.JOB)).all()
        entries = db.scalars(
            select(AuditLog).where(AuditLog.action == "supply_planner.recalculation_requested")
        ).all()
    assert len(jobs) == 1 and len(entries) == 2


def test_the_rule_registry_screen(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    sign_in(client, make_person(engine, app, "sp_admin", ("supply_planner.admin",)))
    page = "/supply-planner/admin/rules"
    assert "Нехватка регулярного спроса (F)" in client.get(page).text
    manual = post_form(
        client,
        page,
        f"{page}/q32_f",
        {"value": "lost", "origin": "manual", "reason": "chosen by us"},
    )
    assert manual.status_code == 200
    confirmed = post_form(
        client,
        page,
        f"{page}/q32_e",
        {
            "value": "deferred",
            "origin": "confirmed",
            "confirmed_by": "KTS purchasing",
            "confirmed_on": "2026-11-30",
            "reason": "mail",
        },
    )
    assert confirmed.status_code == 200
    bad = post_form(
        client, page, f"{page}/q32_e", {"value": "sometimes", "origin": "manual", "reason": "x y"}
    )
    assert bad.status_code == 422
    with Session(engine) as db:
        states = rules.current(db)
    # A manual choice is a manual setting (D-61), no longer an assumption (review WP6 data).
    assert (states["q32_f"].value, states["q32_f"].status) == ("lost", "manual")
    assert (states["q32_e"].value, states["q32_e"].status) == ("deferred", "confirmed")
    viewer = other_client(app)
    sign_in(viewer, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    assert viewer.get(page).status_code == 403
