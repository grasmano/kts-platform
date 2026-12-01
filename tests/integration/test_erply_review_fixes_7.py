"""Findings of the WP4 verification review, cycle 7 (docs/reviews/2026-12-01-wp4-verify-7.md),
fixed by the owner's decision of 01.12.2026 (variant 1): no resume inside a reading, conclusions
about absence only within one successful run, deletions of documents only from Erply's log."""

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
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import SalesLine, SyncError, SyncRun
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
TODAY = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
RECENT = TODAY.date().isoformat()


@pytest.fixture(autouse=True)
def erply_account(engine: Engine) -> None:
    with Session(engine) as db:
        if credentials.active(db, "erply") is None:
            credentials.replace(
                db, BOX, ACTOR, "erply", credentials.Credentials("123456", "r", "pw")
            )
            db.commit()


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "utc_now", lambda: TODAY)


@pytest.fixture
def factory(app_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(app_engine)


def sales(
    factory: sessionmaker[Session],
    erply: Any,
    mode: str = "full",
    options: dict[str, Any] | None = None,
) -> int:
    return sync_engine.run(
        factory,
        erply_client(erply),
        "sales",
        mode,
        documents.sync_sales,
        options if options is not None else {"months": 0},
    )


def test_every_stated_total_must_be_the_same(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 2)
    erply = brands({1: ok([brand(1), brand(2)], total=2), 2: ok([brand(3)], total=3)})
    with pytest.raises(AppError) as cut:
        run_catalog(factory, erply)
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER


def test_ids_are_one_number_whatever_their_spelling(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 3)
    page_two = [{"brandID": "3", "name": "Brand 3"}, brand(4)]
    erply = brands({1: ok([brand(1), brand(2), brand(3)], total=5), 2: page_two})
    with pytest.raises(AppError) as cut:
        run_catalog(factory, erply)  # 3 and "3" are one id: four brands, not the stated five
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER
    assert sync_engine._dedup_key("3") == 3 and sync_engine._dedup_key(3) == 3
    for value in ("a@b.c", "x3", "-1", "0", None, [3], {"id": 3}, True, "1" * 19):
        assert sync_engine._dedup_key(value) is None


def test_a_record_is_journalled_even_when_its_page_fails_on_records_in_response(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    class Contradicting(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                damaged = dict(sale(101, [(1, 3, 1)], date=RECENT), id=None)
                answer = ok([damaged])
                answer["status"]["recordsInResponse"] = 2
                return answer
            return super().answer(request, sent)

    with pytest.raises(AppError) as cut:
        sales(factory, Contradicting())
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER
    with Session(engine) as db:
        keys = {e.record_key for e in db.scalars(select(SyncError))}
    assert keys == {"unreadable"}


def two_row_sale(rows: list[tuple[int, int, Any]]) -> dict[str, Any]:
    return sale(100, rows, date=RECENT)


def test_rows_that_left_a_document_go_only_when_the_run_succeeds(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    erply.sales = [two_row_sale([(1, 1, 2), (2, 2, 1)])]
    sales(factory, erply)

    class OneRowThenFails(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                return ok([two_row_sale([(1, 1, 2)])], total=2)  # one of two stated: E3013
            return super().answer(request, sent)

    with pytest.raises(AppError):
        sales(factory, OneRowThenFails())
    with Session(engine) as db:
        rows = {r.stable_row_id: r for r in db.scalars(select(SalesLine))}
    assert rows[2].removed_at is None


def test_the_latest_reading_of_a_document_in_a_run_decides_its_rows(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    erply.sales = [two_row_sale([(1, 1, 2), (2, 2, 1)])]
    sales(factory, erply)

    class ShortThenFull(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and sent.get("getUnfulfilledDocuments") == "1":
                return ok([two_row_sale([(1, 1, 2)])], total=1)  # read first, one row
            if request == "getSalesDocuments" and "dateFrom" in sent:
                return ok([two_row_sale([(1, 1, 2), (2, 2, 1)])], total=1)  # read later, both
            return super().answer(request, sent)

    sales(factory, ShortThenFull())
    with Session(engine) as db:
        rows = {r.stable_row_id: r for r in db.scalars(select(SalesLine))}
    assert rows[1].removed_at is None and rows[2].removed_at is None
    erply.sales = [two_row_sale([(1, 1, 2)])]
    sales(factory, erply)
    with Session(engine) as db:
        rows = {r.stable_row_id: r for r in db.scalars(select(SalesLine))}
    assert rows[2].removed_at is not None  # a successful run with one row removes the other


def test_the_period_of_the_deletion_log_is_fixed_for_a_resumed_run(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    erply = DocErply()
    erply.sales = [sale(100, [(1, 1, 2)], date=RECENT)]
    sales(factory, erply)

    class LogFails(DocErply):
        def __call__(self, url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
            if b"request=getUserOperationsLog" in body:
                return 503, b""
            return super().__call__(url, body, timeout)

    with pytest.raises(AppError):
        sales(factory, LogFails(), "full", {"window_days": 35})
    with Session(engine) as db:
        failed = db.scalars(
            select(SyncRun).where(SyncRun.dataset == "sales").order_by(SyncRun.id.desc())
        ).first()
    assert failed is not None
    bound = failed.cursor["removed:sales:from"]
    later = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)  # the clock moved on before the resume
    monkeypatch.setattr(documents, "utc_now", lambda: later)
    resumed = DocErply()
    sales(factory, resumed, "full", {"window_days": 35})
    log = [c for c in resumed.calls if c["request"] == "getUserOperationsLog"]
    assert log and all(c["addedFrom"] == str(bound) for c in log)


def test_a_document_missing_from_a_reread_by_id_is_not_removed(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    erply.sales = [sale(100, [(1, 1, 2)], date=RECENT)]
    sales(factory, erply)

    class NotById(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "ids" in sent:
                return ok([], total=0)
            return super().answer(request, sent)

    sales(factory, NotById(), "incremental", {})
    with Session(engine) as db:
        assert all(r.removed_at is None for r in db.scalars(select(SalesLine)))
