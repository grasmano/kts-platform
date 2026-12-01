"""Findings of the WP4 verification review, cycle 8 (docs/reviews/2026-12-01-wp4-verify-8.md),
fixed by the owner's choice of 01.12.2026 (variant A: fix all, review again)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Brand, Warehouse
from app.core.audit.journal import Actor
from app.core.credentials import service as credentials
from app.core.db import create_session_factory
from app.core.errors import AppError
from app.core.security.secret_box import SecretBox
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import PurchaseLine, SalesLine, SyncError, SyncRun
from app.integrations.erply.sync import catalog, documents
from app.integrations.erply.sync import engine as sync_engine
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.test_erply_review_fixes_6 import brand, brands, run_catalog
from tests.integration.test_erply_sync_catalog import client as erply_client
from tests.integration.test_erply_sync_catalog import ok
from tests.integration.test_erply_sync_documents import DocErply, sale
from tests.integration.test_erply_sync_stock import StockErply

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


def purchases(
    factory: sessionmaker[Session],
    erply: Any,
    mode: str = "full",
    options: dict[str, Any] | None = None,
) -> int:
    return sync_engine.run(
        factory,
        erply_client(erply),
        "purchases",
        mode,
        documents.sync_purchases,
        options if options is not None else {"months": 0},
    )


# 1. one reading of ids


def test_an_id_with_spaces_is_the_same_id_for_counting_and_writing(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 3)
    page_two = [{"brandID": " 3 ", "name": "Brand 3"}, brand(4)]
    erply = brands({1: ok([brand(1), brand(2), brand(3)], total=5), 2: page_two})
    with pytest.raises(AppError) as cut:
        run_catalog(factory, erply)  # four brands, not four plus an "unreadable" one
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER
    assert sync_engine._dedup_key(" 3 ") == 3


# 2. conclusions dropped with a failed run are drawn again


def test_a_step_whose_conclusion_was_dropped_is_read_again(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    run_catalog(factory, erply)  # warehouses 1 and 2
    erply.warehouses = erply.warehouses[:1]  # warehouse 2 is gone in Erply
    erply.fail, erply.fail_times = "getProducts", 4  # the first try and every retry
    with pytest.raises(AppError):
        run_catalog(factory, erply)
    with Session(engine) as db:
        assert (
            db.scalars(select(Warehouse).where(Warehouse.external_id == 2)).one().missing_since
            is None
        )
    run_catalog(factory, erply)  # resumed: the warehouses step is read again, its mark drawn
    with Session(engine) as db:
        assert db.scalars(select(Warehouse).where(Warehouse.external_id == 2)).one().missing_since


def test_a_document_type_whose_conclusion_was_dropped_is_read_again(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    order: dict[str, Any] = {
        "id": 500,
        "type": "PRCORDER",
        "status": "PENDING",
        "date": RECENT,
        "warehouseID": 1,
        "supplierID": 501,
        "rows": [
            {"stableRowID": 1, "productID": 1, "amount": 40},
            {"stableRowID": 2, "productID": 2, "amount": 5},
        ],
    }
    erply = DocErply()
    erply.purchases = {"PRCORDER": [order]}
    purchases(factory, erply)
    one_row = dict(order, rows=order["rows"][:1])

    class OrderThenFail(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getPurchaseDocuments" and sent.get("type") == "PRCWAYBILL":
                return {"status": {"responseStatus": "error", "errorCode": 9999}}
            return super().answer(request, sent)

    failing = OrderThenFail()
    failing.purchases = {"PRCORDER": [one_row]}
    with pytest.raises(AppError):
        purchases(factory, failing, "incremental", {})
    ok_now = DocErply()
    ok_now.purchases = {"PRCORDER": [one_row]}
    purchases(factory, ok_now, "incremental", {})
    asked = [c.get("type") for c in ok_now.calls if c["request"] == "getPurchaseDocuments"]
    assert "PRCORDER" in asked  # read again: its conclusion was dropped
    with Session(engine) as db:
        rows = {r.stable_row_id: r for r in db.scalars(select(PurchaseLine))}
    assert rows[2].removed_at is not None and rows[1].removed_at is None


# 3. a step read again collects its ids anew


def test_a_reference_read_again_does_not_count_ids_of_the_failed_reading(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 2)
    first = brands({1: [brand(1), brand(2)], 2: [brand(3), brand(4)], 3: [brand(5)]}, fail_on=3)
    with pytest.raises(AppError):
        run_catalog(factory, first)
    again = brands({1: [brand(2), brand(3)], 2: [brand(4)]})
    run_catalog(factory, again)
    with Session(engine) as db:
        one = db.scalars(select(Brand).where(Brand.external_id == 1)).one()
    assert one.missing_since is not None


# 4. open orders of the new reading only


def test_an_open_order_closed_before_the_step_is_read_again_is_reread_by_id(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    order = {
        "id": 500,
        "type": "PRCORDER",
        "status": "PENDING",
        "date": "2020-01-15",
        "warehouseID": 1,
        "supplierID": 501,
        "rows": [{"stableRowID": 1, "productID": 1, "amount": 40}],
    }
    monkeypatch.setattr(documents, "PAGE", 1)

    class OpenThenFail(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getPurchaseDocuments" and "status" in sent:
                if sent["pageNo"] == "1":
                    return ok([order])
                return {"status": {"responseStatus": "error", "errorCode": 9999}}
            if request == "getPurchaseDocuments":
                return ok([])
            return super().answer(request, sent)

    with pytest.raises(AppError):
        purchases(factory, OpenThenFail(), "full", {"months": 0})
    received = dict(order, status="RECEIVED")

    class ClosedNow(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getPurchaseDocuments" and "ids" in sent:
                return ok([received], total=1)
            if request == "getPurchaseDocuments":
                return ok([])
            return super().answer(request, sent)

    closed = ClosedNow()
    purchases(factory, closed, "full", {"months": 0})
    assert any(c.get("ids") == "500" for c in closed.calls)
    with Session(engine) as db:
        assert db.scalars(select(PurchaseLine)).one().status == "RECEIVED"


# 5. the deletion log of a reconciliation starts at its saved window


def test_the_log_of_a_resumed_reconciliation_starts_at_its_window(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    erply = DocErply()
    erply.sales = [sale(100, [(1, 1, 2)], date=RECENT)]
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 0}
    )

    monkeypatch.setattr(documents, "PAGE", 1)

    class WindowFailsOnPage2(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent and sent["pageNo"] == "2":
                return {"status": {"responseStatus": "error", "errorCode": 9999}}
            return super().answer(request, sent)

    failing = WindowFailsOnPage2()
    failing.sales = [sale(100, [(1, 1, 2)], date=RECENT), sale(101, [(1, 2, 1)], date=RECENT)]
    with pytest.raises(AppError):
        sync_engine.run(
            factory,
            erply_client(failing),
            "sales",
            "full",
            documents.sync_sales,
            {"window_days": 35},
        )
    later = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(documents, "utc_now", lambda: later)
    resumed = DocErply()
    resumed.sales = failing.sales
    sync_engine.run(
        factory, erply_client(resumed), "sales", "full", documents.sync_sales, {"window_days": 35}
    )
    window_start = int(datetime(2026, 10, 16, tzinfo=UTC).timestamp())  # 20.11 - 35 days
    log = [c for c in resumed.calls if c["request"] == "getUserOperationsLog"]
    assert log and all(c["addedFrom"] == str(window_start) for c in log)


# 6. a re-read by id is judged after its records are stored


def test_a_contradicting_reread_fails_after_journalling_its_bad_record(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    erply.sales = [sale(100, [(1, 1, 2)], date=RECENT)]
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 0}
    )

    class Contradicting(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "ids" in sent:
                answer = ok([dict(sale(100, [(1, 1, 2)], date=RECENT), id=None)])
                answer["status"]["recordsInResponse"] = 2
                return answer
            return super().answer(request, sent)

    with pytest.raises(AppError) as cut:
        sync_engine.run(
            factory, erply_client(Contradicting()), "sales", "incremental", documents.sync_sales
        )
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER
    with Session(engine) as db:
        assert {e.record_key for e in db.scalars(select(SyncError))} == {"unreadable"}
        record = db.scalars(select(SyncRun).order_by(SyncRun.id.desc())).first()
        assert record is not None and record.status == "failed"


# 7. pending rows of a document with a large id


def test_a_document_with_a_large_id_read_twice_in_a_run(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    big = 2_147_483_648
    both = sale(big, [(1, 1, 2), (2, 2, 1)], date=RECENT)
    erply = DocErply()
    erply.sales = [both]
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 0}
    )

    class ShortThenFull(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and sent.get("getUnfulfilledDocuments") == "1":
                return ok([sale(big, [(1, 1, 2)], date=RECENT)], total=1)
            if request == "getSalesDocuments" and "dateFrom" in sent:
                return ok([both], total=1)
            return super().answer(request, sent)

    twice = ShortThenFull()
    twice.sales = [both]
    sync_engine.run(
        factory, erply_client(twice), "sales", "full", documents.sync_sales, {"months": 0}
    )
    with Session(engine) as db:
        rows = {r.stable_row_id: r for r in db.scalars(select(SalesLine))}
    assert rows[1].removed_at is None and rows[2].removed_at is None
    assert rows[1].amount == Decimal(2)
