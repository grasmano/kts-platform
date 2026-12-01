"""Findings of the WP4 verification review, cycle 3 (docs/reviews/2026-12-01-wp4-verify-3.md)."""

import threading
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.journal import Actor
from app.core.credentials import service as credentials
from app.core.credentials.models import RightsMark
from app.core.db import create_session_factory
from app.core.errors import AppError
from app.core.security.secret_box import SecretBox
from app.core.types import utc_now
from app.integrations.erply import schedule
from app.integrations.erply.client import ErplyClient
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import (
    DatasetFreshness,
    PurchaseLine,
    SalesLine,
    SyncError,
    SyncRun,
)
from app.integrations.erply.sync import catalog, documents, stock
from app.integrations.erply.sync import engine as sync_engine
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.test_erply_sync_catalog import client as erply_client
from tests.integration.test_erply_sync_catalog import ok
from tests.integration.test_erply_sync_documents import DocErply, sale
from tests.integration.test_erply_sync_stock import StockErply

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
BOX = SecretBox.parse(TEST_SECRET_KEYS)
KEYS = frozenset(BOX.keys)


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


def waiting_on_advisory_locks(engine: Engine) -> int:
    with engine.connect() as connection:
        return int(
            connection.execute(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
            ).scalar()
            or 0
        )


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


# --- accounts


def test_a_real_run_start_holds_the_form_back_and_the_form_is_refused(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's own ``_start`` holds the lock while the form tries to save account B."""
    inside = threading.Event()
    release = threading.Event()
    original = credentials.active

    def active_then_pause(db: Session, integration: str) -> Any:
        found = original(db, integration)
        if threading.current_thread().name == "run-start":
            inside.set()  # the start holds the credentials lock now
            release.wait(10)
        return found

    monkeypatch.setattr(credentials, "active", active_then_pause)
    started: dict[str, Any] = {}

    def start_run() -> None:
        started["run"] = sync_engine._start(
            factory, erply_client(StockErply()), "catalog", "full", {}, utc_now()
        )

    outcome: dict[str, Any] = {}

    def save_form() -> None:
        with Session(engine) as form:
            try:
                credentials.replace(
                    form,
                    BOX,
                    ACTOR,
                    "erply",
                    credentials.Credentials("999999", "r", "pw"),
                    credentials.INTEGRATIONS["erply"],
                )
                form.commit()
                outcome["saved"] = True
            except AppError as exc:
                outcome["code"] = exc.code

    runner = threading.Thread(target=start_run, name="run-start")
    runner.start()
    assert inside.wait(10)
    form = threading.Thread(target=save_form, name="form")
    form.start()
    for _ in range(50):
        if waiting_on_advisory_locks(engine):
            break
        threading.Event().wait(0.1)
    assert waiting_on_advisory_locks(engine) == 1  # the form waits for the run's lock
    release.set()
    runner.join(10)
    form.join(10)
    assert "run" in started and outcome == {"code": ErplyError.ACCOUNT_CHANGE_REFUSED}


def test_rows_of_a_rolled_back_document_bind_no_account(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    broken = sale(100, [(1, 1, 1)])
    broken["rows"].append({"productID": 2, "amount": 1})  # no stableRowID: the document fails
    erply.sales = [broken]
    run(factory, erply, "sales", "full", {"months": 1})
    with Session(engine) as db:
        assert db.scalars(select(SalesLine)).all() == []
        assert sync_engine.bound_account(db) is None


def test_the_binding_run_is_found_behind_any_number_of_empty_attempts(engine: Engine) -> None:
    with Session(engine) as db:
        db.add(
            SyncRun(
                dataset="catalog",
                mode="full",
                status="succeeded",
                counts={"records": 5},
                cursor={},
                account="123456",
            )
        )
        for _ in range(600):
            db.add(
                SyncRun(
                    dataset="stock",
                    mode="full",
                    status="failed",
                    counts={},
                    cursor={},
                    account="123456",
                )
            )
        db.commit()
        assert sync_engine.bound_account(db) == "123456"


def test_a_new_account_starts_with_a_full_load_not_the_old_marks(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    erply.sales = []
    run(factory, erply, "sales", "full", {"months": 1})  # nothing written: account not bound
    with Session(engine) as db:
        fresh = db.get(DatasetFreshness, "sales")
        assert fresh is not None and fresh.last_full_at is not None and fresh.account == "123456"
        row = credentials.replace(
            db, BOX, ACTOR, "erply", credentials.Credentials("999999", "r", "pw")
        )
        credentials.set_mark(db, ACTOR, "erply", RightsMark.DEVELOPMENT, row.version)
        db.commit()
        plan = dict(schedule.due(db, "dev", key_ids=KEYS))
    assert plan["erply.sales"] == {"mode": "full"}  # 24 months, not a 35-day window
    other = DocErply()
    sync_engine.run(
        factory,
        ErplyClient(credentials.Credentials("999999", "r", "pw"), other, sleep=lambda _s: None),
        "sales",
        "incremental",
        documents.sync_sales,
    )
    assert not [c for c in other.calls if "changedSince" in c]  # no mark of the old account
    with Session(engine) as db:
        fresh = db.get(DatasetFreshness, "sales")
        assert fresh is not None and fresh.account == "999999"


# --- complete answers and damaged ids


def test_an_unreadable_id_in_a_reread_removes_nothing(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    old_open_order(engine)
    damaged = dict(DocErply().purchases["PRCORDER"][0], id=None)

    class Damaged(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getPurchaseDocuments" and "ids" in sent:
                return ok([damaged], total=1)
            if request == "getPurchaseDocuments":
                return ok([])
            return super().answer(request, sent)

    fake = Damaged()
    run(factory, fake, "purchases", "full", {"window_days": 35})
    assert any("ids" in c for c in fake.calls)
    with Session(engine) as db:
        line = db.scalars(select(PurchaseLine)).one()
    assert line.removed_at is None


def test_a_contradicting_answer_by_id_removes_nothing(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    old_open_order(engine)

    class Contradicting(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getPurchaseDocuments" and "ids" in sent:
                answer = ok([])
                answer["status"]["recordsInResponse"] = 1
                return answer
            if request == "getPurchaseDocuments":
                return ok([])
            return super().answer(request, sent)

    contradicting = Contradicting()
    # A contradicting answer fails the run (E3013) but concludes nothing (review WP4, cycle 8).
    with pytest.raises(AppError) as refused:
        run(factory, contradicting, "purchases", "full", {"window_days": 35})
    assert refused.value.code == ErplyError.INCOMPLETE_ANSWER
    assert any("ids" in c for c in contradicting.calls)
    with Session(engine) as db:
        assert db.scalars(select(PurchaseLine)).one().removed_at is None


def test_a_repeated_full_page_with_a_damaged_id_ends_the_paging(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(catalog, "DOCUMENT_PAGE", 2)
    page: list[dict[str, Any]] = [
        {"brandID": None, "name": "Damaged"},
        {"brandID": 18, "name": "Brand A"},
    ]

    class IgnoresPaging(StockErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getBrands":
                return ok(page)  # the same full page whatever pageNo, no total
            return super().answer(request, sent)

    erply = IgnoresPaging()
    with pytest.raises(AppError) as cut:
        run(factory, erply, "catalog")
    # The repeat ends the reading at once, as a failed run (cycle 5: no partial "success").
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER
    assert len([c for c in erply.calls if c["request"] == "getBrands"]) == 2


def test_a_damaged_id_is_journalled_without_its_content(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    erply.sales.append(
        dict(
            sale(102, [(1, 3, 1)], reserveGoods=0),
            id={"email": "someone@example.com", "name": "Private Person"},
        )
    )
    run_id = run(factory, erply, "sales", "full", {"months": 1})
    with Session(engine) as db:
        keys = {
            e.record_key
            for e in db.scalars(select(SyncError).where(SyncError.sync_run_id == run_id))
        }
    assert keys == {"unreadable"}
    assert not any("example.com" in k or "Private" in k for k in keys)


def test_record_labels_keep_numbers_only() -> None:
    assert sync_engine.record_label("123") == "123"
    assert sync_engine.record_label(7) == "7"
    for value in ("a@b.c", "{'x': 1}", "", None, [1], True, "1" * 30):
        assert sync_engine.record_label(value) == "unreadable"


def test_stock_rows_counted_against_products_in_one_statement(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    run(factory, erply, "catalog")
    run(factory, erply, "stock")
    with Session(engine) as db:
        fresh = stock.warehouse_freshness(db)
    assert fresh[1] is not None and fresh[2] is not None
