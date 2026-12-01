"""Findings of the WP4 verification review, cycle 5 (docs/reviews/2026-12-01-wp4-verify-6.md):
a paged reading is complete or the run fails; conclusions about absence wait for success."""

from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Brand
from app.core.audit.journal import Actor
from app.core.credentials import service as credentials
from app.core.db import create_session_factory
from app.core.errors import AppError
from app.core.security.secret_box import SecretBox
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import PendingChange, SalesLine, SyncError, SyncRun
from app.integrations.erply.sync import catalog, documents
from app.integrations.erply.sync import engine as sync_engine
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.test_erply_sync_catalog import client as erply_client
from tests.integration.test_erply_sync_catalog import ok
from tests.integration.test_erply_sync_documents import DocErply
from tests.integration.test_erply_sync_stock import StockErply

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
BOX = SecretBox.parse(TEST_SECRET_KEYS)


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


def brands(pages: dict[int, Any], fail_on: int | None = None) -> StockErply:
    """getBrands answers by page; ``fail_on`` fails that page with every retry."""

    class Paged(StockErply):
        def __call__(self, url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
            if (
                fail_on is not None
                and b"request=getBrands" in body
                and f"pageNo={fail_on}".encode() in body
            ):
                return 503, b""
            return super().__call__(url, body, timeout)

        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getBrands":
                found = pages.get(int(sent["pageNo"]), ok([]))
                return found if isinstance(found, dict) else ok(found)
            return super().answer(request, sent)

    return Paged()


def brand(i: int) -> dict[str, Any]:
    return {"brandID": i, "name": f"Brand {i}"}


def run_catalog(factory: sessionmaker[Session], erply: Any) -> int:
    return sync_engine.run(factory, erply_client(erply), "catalog", "full", catalog.sync_catalog)


def test_a_resumed_run_reads_an_interrupted_request_from_its_first_page(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner's decision 01.12.2026 (variant 1): no resume inside a reading; the repeat check
    holds within the reading."""
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 2)
    first = brands({1: [brand(1), brand(2)], 2: [brand(3), brand(4)], 3: [brand(5)]}, fail_on=3)
    with pytest.raises(AppError):
        run_catalog(factory, first)
    again = brands({1: [brand(1), brand(2)], 2: [brand(3), brand(4)], 3: [brand(1)]})
    with pytest.raises(AppError) as cut:
        run_catalog(factory, again)
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER  # id 1 again on page 3
    assert [c["pageNo"] for c in again.calls if c["request"] == "getBrands"] == ["1", "2", "3"]


def test_a_total_stated_on_an_earlier_page_is_kept_and_null_is_refused(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 2)
    stated = ok([brand(1), brand(2)], total=3)
    with pytest.raises(AppError) as short:
        run_catalog(factory, brands({1: stated, 2: ok([])}))
    assert short.value.code == ErplyError.INCOMPLETE_ANSWER
    null_total = ok([brand(1)])
    null_total["status"]["recordsTotal"] = None
    with pytest.raises(AppError) as null:
        run_catalog(factory, brands({1: null_total}))
    assert null.value.code == ErplyError.INCOMPLETE_ANSWER


def test_the_reading_goes_on_to_a_short_page_even_after_the_stated_total(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 2)
    erply = brands({1: ok([brand(1), brand(2)], total=2), 2: [brand(3)]})
    with pytest.raises(AppError) as cut:
        run_catalog(factory, erply)  # page 2 brings a third brand: the total does not hold
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER
    assert [c["pageNo"] for c in erply.calls if c["request"] == "getBrands"] == ["1", "2"]


def test_repeated_ids_do_not_count_towards_the_total(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 3)
    erply = brands({1: ok([brand(1), brand(2), brand(3)], total=5), 2: [brand(3), brand(4)]})
    with pytest.raises(AppError) as cut:
        run_catalog(factory, erply)
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER


def test_conclusions_about_absence_wait_for_the_runs_success(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )

    class LogThenFail(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getUserOperationsLog":
                return ok([{"logID": 1, "itemID": 100}], total=2)  # one of two stated
            return super().answer(request, sent)

    with pytest.raises(AppError) as cut:
        sync_engine.run(
            factory, erply_client(LogThenFail()), "sales", "incremental", documents.sync_sales
        )
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER
    with Session(engine) as db:
        lines = db.scalars(select(SalesLine).where(SalesLine.document_id == 100)).all()
    assert lines and all(line.removed_at is None for line in lines)


def test_conclusions_of_a_failed_run_are_dropped_and_drawn_again_by_the_next(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Owner's decision 01.12.2026 (variant 1): conclusions live within one successful run."""
    erply = DocErply()
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )
    monkeypatch.setattr(documents, "PAGE", 1)

    class LogFailsOnPage2(DocErply):
        def __call__(self, url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
            if b"request=getUserOperationsLog" in body and b"pageNo=2" in body:
                return 503, b""
            return super().__call__(url, body, timeout)

        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getUserOperationsLog":
                return ok([{"logID": 1, "itemID": 100}])  # a full page of one: page 2 next
            return super().answer(request, sent)

    with pytest.raises(AppError):
        sync_engine.run(
            factory, erply_client(LogFailsOnPage2()), "sales", "incremental", documents.sync_sales
        )
    with Session(engine) as db:
        assert all(line.removed_at is None for line in db.scalars(select(SalesLine)))
        assert db.scalars(select(PendingChange)).all() == []  # dropped with the failed run

    class LogPage2Empty(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getUserOperationsLog":
                return ok([]) if sent["pageNo"] == "2" else ok([{"logID": 1, "itemID": 100}])
            return super().answer(request, sent)

    sync_engine.run(
        factory, erply_client(LogPage2Empty()), "sales", "incremental", documents.sync_sales
    )
    with Session(engine) as db:
        lines = db.scalars(select(SalesLine).where(SalesLine.document_id == 100)).all()
        assert lines and all(line.removed_at is not None for line in lines)
        assert db.scalars(select(PendingChange)).all() == []


def test_an_unreadable_record_is_journalled_before_its_page_fails(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 2)
    erply = brands(
        {
            1: ok([brand(1), brand(2)], total=3),
            2: ok([{"brandID": None, "name": "x"}], total=4),
        }
    )
    with pytest.raises(AppError):
        run_catalog(factory, erply)
    with Session(engine) as db:
        errors = db.scalars(select(SyncError)).all()
        runs = db.scalars(select(SyncRun)).all()
        assert {e.record_key for e in errors} == {"unreadable"}
        assert runs[-1].status == "failed"
        assert {b.external_id for b in db.scalars(select(Brand))} == {1, 2}
