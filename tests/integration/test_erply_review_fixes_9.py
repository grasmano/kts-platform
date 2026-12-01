"""Findings of the WP4 verification review, cycle 9 (docs/reviews/2026-12-01-wp4-verify-9.md)."""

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
from app.integrations.erply import allowlist
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import SalesLine, SyncRun
from app.integrations.erply.sync import catalog, documents
from app.integrations.erply.sync import engine as sync_engine
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.test_erply_review_fixes_6 import brand, brands, run_catalog
from tests.integration.test_erply_sync_catalog import client as erply_client
from tests.integration.test_erply_sync_catalog import ok
from tests.integration.test_erply_sync_documents import DocErply, sale

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
BOX = SecretBox.parse(TEST_SECRET_KEYS)
FIRST_DAY = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
LATER_DAY = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
WINDOW = {"dateFrom": "2026-10-16", "dateTo": "2026-11-20"}  # 35 days back from FIRST_DAY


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


def test_ids_are_counted_and_written_by_one_reading(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    padded = " " * 24 + "3"
    assert sync_engine._dedup_key(padded) == allowlist.integer({"id": padded}, "id") == 3
    beyond = str(2**63)
    assert sync_engine._dedup_key(beyond) is None
    with pytest.raises(allowlist.BadValue):
        allowlist.integer({"id": beyond}, "id", required=True)
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 3)
    page_two = [{"brandID": padded, "name": "Brand 3"}, brand(4)]
    with pytest.raises(AppError) as cut:
        run_catalog(factory, brands({1: ok([brand(1), brand(2), brand(3)], total=5), 2: page_two}))
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER


def test_a_resumed_reconciliation_reads_its_window_again_with_its_own_dates(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A row that left a document of 18 October was found on 20 November; the run failed on
    the log; resumed on 25 November, the window (16 October - 20 November) is read again with
    the same dates, and the row goes."""
    monkeypatch.setattr(documents, "utc_now", lambda: FIRST_DAY)
    both = sale(100, [(1, 1, 2), (2, 2, 1)], date="2026-10-18")
    erply = DocErply()
    erply.sales = [both]
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 2}
    )
    one_row = sale(100, [(1, 1, 2)], date="2026-10-18")

    class LogFails(DocErply):
        def __call__(self, url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
            if b"request=getUserOperationsLog" in body:
                return 503, b""
            return super().__call__(url, body, timeout)

    failing = LogFails()
    failing.sales = [one_row]
    with pytest.raises(AppError):
        sync_engine.run(
            factory,
            erply_client(failing),
            "sales",
            "full",
            documents.sync_sales,
            {"window_days": 35},
        )
    monkeypatch.setattr(documents, "utc_now", lambda: LATER_DAY)
    resumed = DocErply()
    resumed.sales = [one_row]
    sync_engine.run(
        factory, erply_client(resumed), "sales", "full", documents.sync_sales, {"window_days": 35}
    )
    dated = [c for c in resumed.calls if c["request"] == "getSalesDocuments" and "dateFrom" in c]
    assert dated and {(c["dateFrom"], c["dateTo"]) for c in dated} == {
        (WINDOW["dateFrom"], WINDOW["dateTo"])
    }
    with Session(engine) as db:
        rows = {r.stable_row_id: r for r in db.scalars(select(SalesLine))}
    assert rows[2].removed_at is not None and rows[1].removed_at is None


def test_a_purchase_type_started_after_a_resume_gets_the_runs_window(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(documents, "utc_now", lambda: FIRST_DAY)
    first_purchases = DocErply()
    first_purchases.purchases = {}
    sync_engine.run(
        factory,
        erply_client(first_purchases),
        "purchases",
        "full",
        documents.sync_purchases,
        {"months": 0},
    )

    class InvoiceFails(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getPurchaseDocuments" and sent.get("type") == "PRCWAYBILL":
                return {"status": {"responseStatus": "error", "errorCode": 9999}}
            return super().answer(request, sent)

    in_window = dict(DocErply().purchases["PRCORDER"][0], date="2026-11-01")
    failing = InvoiceFails()
    failing.purchases = {"PRCORDER": [in_window]}  # a page of PRCORDER is stored first
    with pytest.raises(AppError):
        sync_engine.run(
            factory,
            erply_client(failing),
            "purchases",
            "full",
            documents.sync_purchases,
            {"window_days": 35},
        )
    monkeypatch.setattr(documents, "utc_now", lambda: LATER_DAY)
    resumed = DocErply()
    resumed.purchases = {"PRCORDER": [in_window]}
    sync_engine.run(
        factory,
        erply_client(resumed),
        "purchases",
        "full",
        documents.sync_purchases,
        {"window_days": 35},
    )
    by_type = {
        c["type"]: (c["dateFrom"], c["dateTo"])
        for c in resumed.calls
        if c["request"] == "getPurchaseDocuments" and "dateFrom" in c
    }
    assert by_type and set(by_type.values()) == {(WINDOW["dateFrom"], WINDOW["dateTo"])}
    assert "PRCINVOICE" in by_type  # a type first read after the resume


def test_the_reference_day_is_kept_even_when_the_first_window_was_empty(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cycle 10: PRCORDER answers an empty page, PRCWAYBILL fails; resumed later, PRCINVOICE
    still gets the run's window (16 October - 20 November)."""
    monkeypatch.setattr(documents, "utc_now", lambda: FIRST_DAY)
    sync_engine.run(
        factory,
        erply_client(DocErply()),
        "purchases",
        "full",
        documents.sync_purchases,
        {"months": 0},
    )

    class EmptyThenFails(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getPurchaseDocuments" and sent.get("type") == "PRCWAYBILL":
                return {"status": {"responseStatus": "error", "errorCode": 9999}}
            if request == "getPurchaseDocuments":
                return ok([])
            return super().answer(request, sent)

    with pytest.raises(AppError):
        sync_engine.run(
            factory,
            erply_client(EmptyThenFails()),
            "purchases",
            "full",
            documents.sync_purchases,
            {"window_days": 35},
        )
    monkeypatch.setattr(documents, "utc_now", lambda: LATER_DAY)
    resumed = DocErply()
    sync_engine.run(
        factory,
        erply_client(resumed),
        "purchases",
        "full",
        documents.sync_purchases,
        {"window_days": 35},
    )
    by_type = {
        c["type"]: (c["dateFrom"], c["dateTo"])
        for c in resumed.calls
        if c["request"] == "getPurchaseDocuments" and "dateFrom" in c
    }
    assert by_type["PRCINVOICE"] == (WINDOW["dateFrom"], WINDOW["dateTo"])
    assert set(by_type.values()) == {(WINDOW["dateFrom"], WINDOW["dateTo"])}


def test_the_cursor_is_committed_before_each_window_is_asked_for(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cycle 11: seen from another database session at the moment of each request - the
    reference day and the windows before the first window is asked for, the index of a
    finished (empty) window before the next window of the same request is asked for."""
    monkeypatch.setattr(documents, "utc_now", lambda: FIRST_DAY)
    seen: list[dict[str, Any]] = []

    class Watching(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                with Session(engine) as other:  # what is committed right now
                    run = other.scalars(select(SyncRun).where(SyncRun.status == "running")).one()
                    seen.append({"dateFrom": sent["dateFrom"], **dict(run.cursor)})
                return ok([])  # every window empty: nothing else would commit the cursor
            return super().answer(request, sent)

    erply = Watching()
    erply.sales = []
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )
    first, second = seen[0], seen[1]
    assert first["run:today"] == FIRST_DAY.date().isoformat()
    assert first["getSalesDocuments:all:windows"][0]["dateFrom"] == first["dateFrom"]
    assert second["getSalesDocuments:all:window"] == 1  # the first, empty window is done
