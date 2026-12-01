"""Findings of the WP4 verification review, cycle 1 (docs/reviews/2026-12-01-wp4-verify.md)."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.journal import Actor
from app.core.credentials import service as credentials
from app.core.credentials.models import RightsMark
from app.core.db import create_session_factory
from app.core.errors import AppError
from app.core.jobs import enqueue
from app.core.security.secret_box import SecretBox
from app.integrations.erply import allowlist, schedule
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import (
    AccountState,
    DatasetFreshness,
    PurchaseLine,
    SalesLine,
    SyncError,
    SyncRun,
)
from app.integrations.erply.sync import catalog, documents, jobs, stock
from app.integrations.erply.sync import engine as sync_engine
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.test_erply_sync_catalog import client as erply_client
from tests.integration.test_erply_sync_catalog import ok
from tests.integration.test_erply_sync_documents import DocErply, sale
from tests.integration.test_erply_sync_stock import StockErply, states

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
BOX = SecretBox.parse(TEST_SECRET_KEYS)
KEYS = frozenset(BOX.keys)
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def erply_account(engine: Engine) -> None:
    """Working credentials of the synthetic account: a run starts only with them."""
    with Session(engine) as db:
        if credentials.active(db, "erply") is None:
            credentials.replace(
                db, BOX, ACTOR, "erply", credentials.Credentials("123456", "r", "pw")
            )
            db.commit()


@pytest.fixture
def factory(app_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(app_engine)


def store(engine: Engine, account: str = "123456", mark: RightsMark | None = None) -> int:
    with Session(engine) as db:
        row = credentials.replace(
            db, BOX, ACTOR, "erply", credentials.Credentials(account, "r", "pw")
        )
        if mark is not None:
            credentials.set_mark(db, ACTOR, "erply", mark, row.version)
        db.commit()
        return row.version


def run(
    factory: sessionmaker[Session],
    erply: Any,
    dataset: str,
    mode: str = "full",
    options: dict[str, Any] | None = None,
) -> int:
    work = {
        "catalog": catalog.sync_catalog,
        "stock": stock.sync_stock,
        "sales": documents.sync_sales,
        "purchases": documents.sync_purchases,
    }[dataset]
    return sync_engine.run(factory, erply_client(erply), dataset, mode, work, options)


# --- credentials and accounts


def test_a_replacement_between_the_workers_reads_cannot_slip_in(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker checks and decrypts one version: a version activated after that read is not
    used, even if it appears while the first one is being decrypted."""
    store(engine, mark=RightsMark.VERIFIED)
    original = SecretBox.decrypt

    def decrypt_and_replace(self: SecretBox, token: str, key_id: str) -> str:
        with Session(engine) as other:
            credentials.replace(
                other,
                BOX,
                ACTOR,
                "erply",
                credentials.Credentials("123456", "r", "unchecked-password"),
            )
            other.commit()
        return original(self, token, key_id)

    monkeypatch.setattr(SecretBox, "decrypt", decrypt_and_replace)
    working = jobs.load_credentials(factory, BOX, "prod")
    assert working.password == "pw"


def test_a_run_started_meanwhile_binds_the_account_under_the_same_lock(engine: Engine) -> None:
    item = credentials.INTEGRATIONS["erply"]
    with Session(engine) as db:
        db.add(
            SyncRun(
                dataset="catalog",
                mode="full",
                status="running",
                counts={},
                cursor={},
                account="123456",
            )
        )
        db.commit()
    with Session(engine) as db, pytest.raises(AppError) as refused:
        credentials.replace(
            db, BOX, ACTOR, "erply", credentials.Credentials("999999", "r", "pw"), item
        )
    assert refused.value.code == ErplyError.ACCOUNT_CHANGE_REFUSED


def test_a_run_whose_credentials_name_another_account_does_not_start(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    store(engine, account="999999")
    erply = StockErply()
    with pytest.raises(AppError) as refused:
        run(factory, erply, "catalog")
    assert refused.value.code == ErplyError.ACCOUNT_CHANGE_REFUSED and erply.calls == []
    with Session(engine) as db:
        fresh = db.get(DatasetFreshness, "catalog")
        assert fresh is not None and fresh.last_error_code == "E3014"


def test_a_first_attempt_that_wrote_nothing_binds_no_account(engine: Engine) -> None:
    with Session(engine) as db:
        db.add(
            SyncRun(
                dataset="catalog",
                mode="full",
                status="failed",
                counts={},
                cursor={},
                account="123456",
            )
        )
        db.commit()
        assert sync_engine.bound_account(db) is None
        db.add(
            SyncRun(
                dataset="catalog",
                mode="full",
                status="failed",
                counts={"records": 3},
                cursor={},
                account="123456",
            )
        )
        db.commit()
        assert sync_engine.bound_account(db) == "123456"


# --- resume and marks


def test_a_resumed_reconciliation_keeps_the_incremental_mark(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    with Session(engine) as db:
        db.add(DatasetFreshness(dataset="purchases", erply_since=1_700_000_000))
        db.add(
            SyncRun(
                dataset="purchases",
                mode="full",
                status="failed",
                counts={"rows": 1},
                account="123456",
                cursor={
                    "since": None,
                    "options": {"window_days": 35},
                    "purchases:types": list(documents.PURCHASE_TYPES),
                },
            )
        )
        db.commit()
    run(factory, erply, "purchases", "full", {"window_days": 35})
    with Session(engine) as db:
        fresh = db.get(DatasetFreshness, "purchases")
        assert fresh is not None and fresh.erply_since == 1_700_000_000


def test_an_interrupted_incremental_run_resumes_after_a_nightly_run(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    with Session(engine) as db:
        db.add(
            SyncRun(
                dataset="catalog",
                mode="incremental",
                status="running",
                counts={"r": 1},
                account="123456",
                cursor={"since": 1_600_000_000, "options": {}, "done:warehouses": True},
            )
        )
        db.commit()
    run(factory, erply, "catalog", "full")
    before = len(erply.calls)
    run(factory, erply, "catalog", "incremental")
    asked = [c["request"] for c in erply.calls[before:]]
    assert "getWarehouses" not in asked
    products = [c for c in erply.calls[before:] if c["request"] == "getProducts"]
    assert products and products[0]["changedSince"] == "1600000000"


def test_a_warehouse_whose_transaction_failed_is_read_again(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    erply = StockErply()
    run(factory, erply, "catalog")
    original = stock._apply
    failing = {"left": 1}

    def apply(state: Any, db: Session, warehouse_id: int, wanted: Any) -> None:
        original(state, db, warehouse_id, wanted)
        if warehouse_id == max(w for w, _ in stock._warehouses(state)) and failing["left"]:
            failing["left"] -= 1
            raise RuntimeError("commit failed")

    monkeypatch.setattr(stock, "_apply", apply)
    with pytest.raises(RuntimeError):
        run(factory, erply, "stock")
    before = len(erply.calls)
    run(factory, erply, "stock")
    asked = [
        c.get("warehouseID") for c in erply.calls[before:] if c["request"] == "getProductStock"
    ]
    assert asked == ["2"]
    with Session(engine) as db:
        assert states(db)[(1, 2)].physical == Decimal("2.5")


# --- documents


def test_unfulfilled_documents_are_read_whatever_their_date_on_a_full_run(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    run(factory, erply, "sales", "full", {"months": 1})
    assert any(
        c.get("getUnfulfilledDocuments") == "1" and "dateFrom" not in c
        for c in erply.calls
        if c["request"] == "getSalesDocuments"
    )


def test_the_reserve_refresh_resumes_its_own_fixed_list(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(documents, "PAGE", 1)
    erply = DocErply()
    with Session(engine) as db:
        db.add(
            SyncRun(
                dataset="sales",
                mode="incremental",
                status="failed",
                counts={"rows": 1},
                account="123456",
                cursor={
                    "since": 1_800_000_000,
                    "options": {},
                    "reserves:ids": [100, 777],
                    "reserves:offset": 1,
                },
            )
        )
        db.commit()
    run(factory, erply, "sales", "incremental")
    asked = [c["ids"] for c in erply.calls if c["request"] == "getSalesDocuments" and "ids" in c]
    assert asked[0] == "777"


def test_an_open_order_that_left_the_open_selection_is_read_again(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    run(factory, erply, "purchases", "full", {"months": 1})
    received = dict(erply.purchases["PRCORDER"][0], status="RECEIVED", date="2020-01-01")

    class Received(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getPurchaseDocuments" and "ids" in sent:
                return ok([received])
            if request == "getPurchaseDocuments" and "status" in sent:
                return ok([])
            if request == "getPurchaseDocuments":
                return ok([])
            return super().answer(request, sent)

    run(factory, Received(), "purchases", "full", {"window_days": 35})
    with Session(engine) as db:
        line = db.scalars(select(PurchaseLine)).one()
    assert line.status == "RECEIVED"


def test_a_document_with_a_bad_id_does_not_take_its_page_down(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    erply.sales.append(dict(sale(102, [(1, 3, 1)], reserveGoods=0), id="not-a-number"))
    run_id = run(factory, erply, "sales", "full", {"months": 1})
    with Session(engine) as db:
        assert db.scalars(select(SalesLine).where(SalesLine.document_id == 100)).all()
        errors = db.scalars(select(SyncError).where(SyncError.sync_run_id == run_id)).all()
    # The fake returns the document in several passes; each one journals it and goes on.
    assert errors and {e.record_key for e in errors} == {"not-a-number"}


# --- stock


@pytest.mark.parametrize(
    "answer",
    [
        {"status": {"responseStatus": "ok", "errorCode": 0}},
        {"status": {"responseStatus": "ok", "errorCode": 0, "recordsTotal": "2"}, "records": []},
        {"status": {"responseStatus": "ok", "errorCode": 0}, "records": "nothing"},
    ],
)
def test_a_damaged_stock_answer_is_not_an_empty_warehouse(
    engine: Engine, factory: sessionmaker[Session], answer: dict[str, Any]
) -> None:
    erply = StockErply()
    run(factory, erply, "catalog")
    run(factory, erply, "stock")

    class Damaged(StockErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getProductStock":
                return answer
            return super().answer(request, sent)

    with pytest.raises(AppError) as refused:
        run(factory, Damaged(), "stock")
    assert refused.value.code == ErplyError.INCOMPLETE_ANSWER
    with Session(engine) as db:
        assert states(db)[(1, 1)].physical == Decimal(10)


def test_precision_is_counted_like_the_column_type() -> None:
    with pytest.raises(allowlist.BadValue):
        allowlist.decimal({"x": Decimal("0.0000001")}, "x")
    assert allowlist.decimal({"x": Decimal("0.000001")}, "x") == Decimal("0.000001")


def test_a_named_product_without_a_quantity_keeps_its_stock_and_its_time(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    run(factory, erply, "catalog")
    run(factory, erply, "stock")
    with Session(engine) as db:
        first = states(db)[(1, 1)].checked_at
    erply.stock[1][0] = {"productID": 1, "amountReserved": 0}
    run(factory, erply, "stock")
    with Session(engine) as db:
        found = states(db)
        assert found[(1, 1)].physical == Decimal(10) and found[(1, 1)].checked_at == first
        assert found[(2, 1)].checked_at > first
        assert stock.warehouse_freshness(db)[1] == first


def test_stock_needs_a_successful_catalogue_not_just_some_rows(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    erply.fail, erply.fail_times = "getProducts", 8
    with pytest.raises(AppError):
        run(factory, erply, "catalog")
    with pytest.raises(AppError) as early:
        run(factory, StockErply(), "stock")
    assert early.value.code == ErplyError.CATALOG_NOT_READY


# --- quota and queue


def test_the_quota_pause_stops_queued_jobs_and_counts_from_the_error(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    quota = {"status": {"responseStatus": "error", "errorCode": 1002}}

    class Quota(StockErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getWarehouses":
                return quota
            return super().answer(request, sent)

    with pytest.raises(AppError):
        run(factory, Quota(), "catalog")
    with Session(engine) as db:
        state = db.get(AccountState, "123456")
        assert state is not None and state.quota_until is not None
        assert state.quota_until.minute == 0 and state.quota_until > datetime.now(UTC)
    with pytest.raises(AppError) as paused:
        run(factory, erply, "sales")
    assert paused.value.code == ErplyError.QUOTA_EXCEEDED and erply.calls == []


def test_a_queued_data_set_shows_the_queue_not_a_time(engine: Engine) -> None:
    store(engine, mark=RightsMark.DEVELOPMENT)
    with Session(engine) as db:
        enqueue(db, "erply.catalog", {"mode": "full"}, requested_by="schedule")
        db.commit()
        rows = {r.dataset: r for r in schedule.freshness(db, "dev", KEYS, NOW)}
    assert rows["catalog"].queue == "queued" and rows["catalog"].next_at is None
    assert rows["sales"].queue is None and rows["sales"].next_at is not None
