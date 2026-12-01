"""Findings of the WP4 verification review, cycle 12 (docs/reviews/2026-12-01-wp4-verify-12-2.md).

Expected windows are counted by hand from the decision (D-66, cycle 11: the windows and the
reference day are stored when computed, before the first request of a window): on 20 November
2026 with ``months=1`` the run reads October whole and November up to the 20th.
"""

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.journal import Actor
from app.core.credentials import service as credentials
from app.core.db import create_session_factory
from app.core.errors import AppError
from app.core.security.secret_box import SecretBox
from app.integrations.erply.models import SyncRun
from app.integrations.erply.sync import documents
from app.integrations.erply.sync import engine as sync_engine
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.test_erply_sync_catalog import client as erply_client
from tests.integration.test_erply_sync_catalog import ok
from tests.integration.test_erply_sync_documents import DocErply

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
BOX = SecretBox.parse(TEST_SECRET_KEYS)
FIRST_DAY = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
LATER_DAY = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
# Counted by hand: one month back from 20 November 2026, oldest first, the current month cut at
# the reference day.
PLAN = [
    {"dateFrom": "2026-10-01", "dateTo": "2026-10-31"},
    {"dateFrom": "2026-11-01", "dateTo": "2026-11-20"},
]


@pytest.fixture(autouse=True)
def erply_account(engine: Engine) -> None:
    with Session(engine) as db:
        if credentials.active(db, "erply") is None:
            credentials.replace(
                db, BOX, ACTOR, "erply", credentials.Credentials("123456", "r", "pw")
            )
            db.commit()


@pytest.fixture
def factory(app_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(app_engine)


def _windows(calls: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {"dateFrom": c["dateFrom"], "dateTo": c["dateTo"]}
        for c in calls
        if c["request"] == "getSalesDocuments" and "dateFrom" in c
    ]


def test_the_whole_window_plan_is_committed_before_the_first_request(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seen from another database session at the moment of every window request: the reference
    day and both windows whole, not only the start of the first one."""
    monkeypatch.setattr(documents, "utc_now", lambda: FIRST_DAY)
    seen: list[dict[str, Any]] = []

    class Watching(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                with Session(engine) as other:  # what is committed right now
                    run = other.scalars(select(SyncRun).where(SyncRun.status == "running")).one()
                    seen.append(dict(run.cursor))
                return ok([])
            return super().answer(request, sent)

    erply = Watching()
    erply.sales = []
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )
    assert _windows(erply.calls) == PLAN
    assert len(seen) == 2
    for cursor in seen:
        assert cursor["run:today"] == "2026-11-20"
        assert cursor["getSalesDocuments:all:windows"] == PLAN


def test_a_run_failed_on_its_first_request_resumes_the_whole_plan(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first window request fails before any answer; resumed on 25 November, the run reads
    both windows of 20 November, not windows of the later day (November would end on the 25th)."""
    monkeypatch.setattr(documents, "utc_now", lambda: FIRST_DAY)

    class FailsAtOnce(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                return {"status": {"responseStatus": "error", "errorCode": 9999}}
            return super().answer(request, sent)

    with pytest.raises(AppError):
        sync_engine.run(
            factory,
            erply_client(FailsAtOnce()),
            "sales",
            "full",
            documents.sync_sales,
            {"months": 1},
        )
    monkeypatch.setattr(documents, "utc_now", lambda: LATER_DAY)
    resumed = DocErply()
    resumed.sales = []
    sync_engine.run(
        factory, erply_client(resumed), "sales", "full", documents.sync_sales, {"months": 1}
    )
    assert _windows(resumed.calls) == PLAN
