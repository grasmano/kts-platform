"""Findings of the WP4 verification review, cycle 2 (docs/reviews/2026-12-01-wp4-verify-2.md)."""

import threading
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
from app.core.security.secret_box import SecretBox
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import AccountState, PurchaseLine, SalesLine, SyncRun
from app.integrations.erply.sync import catalog, documents, jobs, stock
from app.integrations.erply.sync import engine as sync_engine
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.test_erply_sync_catalog import client as erply_client
from tests.integration.test_erply_sync_catalog import ok, product
from tests.integration.test_erply_sync_documents import DocErply, sale
from tests.integration.test_erply_sync_stock import StockErply, states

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


def old_open_order(engine: Engine) -> None:
    """A PRCORDER of 2020, still open locally: outside every date window, whatever today is."""
    from datetime import date

    with Session(engine) as db:
        db.add(
            PurchaseLine(
                source_system="erply",
                document_id=500,
                stable_row_id=1,
                doc_type="PRCORDER",
                doc_date=date(2020, 1, 15),
                warehouse_external_id=1,
                product_external_id=1,
                amount=Decimal(40),
                status="PENDING",
                delivery_date=date(2020, 3, 1),
                base_documents=[],
            )
        )
        db.commit()


# --- credentials and accounts


def test_a_version_activated_right_after_the_workers_read_is_not_used(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with Session(engine) as db:
        row = credentials.replace(
            db, BOX, ACTOR, "erply", credentials.Credentials("123456", "r", "checked")
        )
        credentials.set_mark(db, ACTOR, "erply", RightsMark.VERIFIED, row.version)
        db.commit()
    original = credentials.active
    done = {"replaced": False}

    def read_then_replace(db: Session, integration: str) -> Any:
        found = original(db, integration)
        if not done["replaced"]:
            # Once, right after the worker's read: replace() itself reads the active version
            # too, and must see the real one.
            done["replaced"] = True
            with Session(engine) as other:
                credentials.replace(
                    other, BOX, ACTOR, "erply", credentials.Credentials("123456", "r", "unchecked")
                )
                other.commit()
        return found

    monkeypatch.setattr(credentials, "active", read_then_replace)
    assert jobs.load_credentials(factory, BOX, "prod").password == "checked"


def test_a_change_of_account_waits_for_a_run_that_starts_and_is_then_refused(
    engine: Engine,
) -> None:
    """Two transactions: a first run of account A holds the lock while the form saves B."""
    item = credentials.INTEGRATIONS["erply"]
    outcome: dict[str, Any] = {}
    worker = Session(engine)
    credentials.lock(worker, "erply")  # the run's start takes this lock first
    worker.add(
        SyncRun(
            dataset="catalog", mode="full", status="running", counts={}, cursor={}, account="123456"
        )
    )
    worker.flush()

    def save_form() -> None:
        with Session(engine) as form:
            try:
                credentials.replace(
                    form, BOX, ACTOR, "erply", credentials.Credentials("999999", "r", "pw"), item
                )
                form.commit()
                outcome["saved"] = True
            except AppError as exc:
                outcome["code"] = exc.code

    thread = threading.Thread(target=save_form)
    thread.start()
    thread.join(timeout=1.0)
    assert thread.is_alive()  # the form waits for the run's start
    worker.commit()
    worker.close()
    thread.join(timeout=10)
    assert outcome == {"code": ErplyError.ACCOUNT_CHANGE_REFUSED}
    with Session(engine) as db:
        working = credentials.active(db, "erply")
        assert working is not None and working.account == "123456"


def test_counters_of_attempts_bind_no_account(engine: Engine) -> None:
    with Session(engine) as db:
        db.add(
            SyncRun(
                dataset="catalog",
                mode="full",
                status="failed",
                counts={"missing": 0, "skipped": 2, "errors": 1},
                cursor={},
                account="123456",
            )
        )
        db.commit()
        assert sync_engine.bound_account(db) is None


def test_a_run_of_another_account_is_never_resumed(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    with Session(engine) as db:
        db.add(
            SyncRun(
                dataset="sales",
                mode="full",
                status="failed",
                counts={},
                account="999999",
                cursor={"since": None, "options": {"months": 1}, "unfulfilled:done": True},
            )
        )
        db.commit()
    erply = DocErply()
    run(factory, erply, "sales", "full", {"months": 1})
    assert any(c.get("getUnfulfilledDocuments") == "1" for c in erply.calls)


# --- documents


def test_an_old_open_reservation_outside_every_window_is_stored(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    old = sale(300, [(1, 2, Decimal("7"))], date="2023-01-15")

    class OldReservation(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and sent.get("getUnfulfilledDocuments") == "1":
                return ok([old], total=1)
            return super().answer(request, sent)

    erply = OldReservation()
    erply.extra_sales.append(old)
    run(factory, erply, "sales", "full", {"months": 1})
    with Session(engine) as db:
        line = db.scalars(select(SalesLine).where(SalesLine.document_id == 300)).one()
    assert (line.amount, line.reserve_goods, line.removed_at) == (Decimal(7), True, None)


def test_an_answer_by_id_removes_nothing(engine: Engine, factory: sessionmaker[Session]) -> None:
    """A re-read by id only refreshes documents: deletions come only from Erply's deletion log
    (owner's decision 01.12.2026, variant 1)."""
    old_open_order(engine)

    class Missing(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getPurchaseDocuments" and "ids" in sent:
                return ok([], total=1)
            if request == "getPurchaseDocuments":
                return ok([])
            return super().answer(request, sent)

    missing = Missing()
    # A contradicting answer fails the run (E3013) but concludes nothing (review WP4, cycle 8).
    with pytest.raises(AppError) as refused:
        run(factory, missing, "purchases", "full", {"window_days": 35})
    assert refused.value.code == ErplyError.INCOMPLETE_ANSWER
    assert any("ids" in c for c in missing.calls)  # the re-read by id did happen
    with Session(engine) as db:
        line = db.scalars(select(PurchaseLine)).one()
    assert line.removed_at is None and line.delivery_date is not None


@pytest.mark.parametrize("bad_id", [[1, 2], {"id": 5}, None])
def test_a_record_with_an_unusable_id_goes_to_its_handler(
    engine: Engine, factory: sessionmaker[Session], bad_id: Any
) -> None:
    erply = DocErply()
    erply.sales.append(dict(sale(102, [(1, 3, 1)], reserveGoods=0), id=bad_id))
    run(factory, erply, "sales", "full", {"months": 1})
    with Session(engine) as db:
        assert db.scalars(select(SalesLine).where(SalesLine.document_id == 100)).all()


# --- stock


def test_a_failed_commit_after_the_cursor_moved_reads_that_warehouse_again(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    erply = StockErply()
    run(factory, erply, "catalog")
    run(factory, erply, "stock")
    with Session(engine) as db:
        before = stock.warehouse_freshness(db)
    original = sync_engine.RunState.save
    failing = {"left": 1}

    def save(self: sync_engine.RunState, db: Session) -> None:
        original(self, db)
        if (
            self.dataset == "stock"
            and len(self.cursor.get("stock:done", [])) == 2
            and failing["left"]
        ):
            failing["left"] -= 1
            raise RuntimeError("commit failed")  # the cursor in memory already names warehouse 2

    monkeypatch.setattr(sync_engine.RunState, "save", save)
    with pytest.raises(RuntimeError):
        run(factory, erply, "stock")
    with Session(engine) as db:
        failed = db.scalars(
            select(SyncRun).where(SyncRun.dataset == "stock").order_by(SyncRun.id.desc())
        ).first()
        assert failed is not None and len(failed.cursor.get("stock:done", [])) == 1
        assert stock.warehouse_freshness(db)[2] == before[2]
    count = len(erply.calls)
    run(factory, erply, "stock")
    asked = [c.get("warehouseID") for c in erply.calls[count:] if c["request"] == "getProductStock"]
    assert asked == ["2"]


def test_an_unreadable_product_id_restores_no_zeros(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    run(factory, erply, "catalog")
    run(factory, erply, "stock")
    erply.stock[1] = [{"amountInStock": 3}]  # one row, its product cannot be told
    run(factory, erply, "stock")
    with Session(engine) as db:
        found = states(db)
        assert found[(1, 1)].physical == Decimal(10) and not found[(1, 1)].reconstructed_zero
        assert found[(2, 1)].physical == Decimal(4)


def test_a_new_product_never_read_in_a_warehouse_leaves_it_not_fully_checked(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    run(factory, erply, "catalog")
    run(factory, erply, "stock")
    erply.products.append(product(7))
    run(factory, erply, "catalog")
    erply.stock[1].append({"productID": 7, "amountReserved": 0})  # named, quantity missing
    run(factory, erply, "stock")
    with Session(engine) as db:
        assert stock.warehouse_freshness(db)[1] is None
        assert stock.warehouse_freshness(db)[2] is not None


def test_stock_refuses_after_a_catalogue_that_wrote_a_first_page_and_failed(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "PRODUCT_PAGE", 2)

    class SecondPageFails(StockErply):
        def __call__(self, url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
            if b"request=getProducts" in body and b"pageNo=2" in body:
                return 503, b""
            return super().__call__(url, body, timeout)

    with pytest.raises(AppError):
        run(factory, SecondPageFails(), "catalog")
    with Session(engine) as db:
        from app.catalog.models import Product

        assert len(db.scalars(select(Product)).all()) == 2  # the first page is there
    erply = StockErply()
    with pytest.raises(AppError) as early:
        run(factory, erply, "stock")
    assert early.value.code == ErplyError.CATALOG_NOT_READY
    assert not [c for c in erply.calls if c["request"] == "getProductStock"]


# --- quota


def test_the_quota_pause_counts_from_the_error_not_from_the_start(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    times = iter([datetime(2026, 12, 1, 8, 50, tzinfo=UTC)])
    error_time = datetime(2026, 12, 1, 9, 10, tzinfo=UTC)
    monkeypatch.setattr(sync_engine, "utc_now", lambda: next(times, error_time))

    class Quota(StockErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getWarehouses":
                return {"status": {"responseStatus": "error", "errorCode": 1002}}
            return super().answer(request, sent)

    with pytest.raises(AppError):
        run(factory, Quota(), "catalog")
    with Session(engine) as db:
        state = db.get(AccountState, "123456")
    assert state is not None and state.quota_until == datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    erply = StockErply()
    with pytest.raises(AppError) as paused:
        run(factory, erply, "sales")
    assert paused.value.code == ErplyError.QUOTA_EXCEEDED and erply.calls == []
