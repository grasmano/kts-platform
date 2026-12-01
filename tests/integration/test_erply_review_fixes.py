"""Findings of the WP4 review (docs/reviews/2026-12-01-wp4.md), one test or more each."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Product
from app.core.audit.journal import Actor
from app.core.credentials import service as credentials
from app.core.credentials.models import RightsMark
from app.core.db import create_session_factory
from app.core.errors import AppError, ErrorCode
from app.core.jobs import JobContext, enqueue
from app.core.jobs.models import JobRun
from app.core.security.secret_box import SecretBox
from app.integrations.erply import allowlist, schedule
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import (
    AccountState,
    DatasetFreshness,
    PurchaseLine,
    SalesLine,
    StockState,
    SyncRun,
)
from app.integrations.erply.sync import catalog, documents, jobs, stock
from app.integrations.erply.sync import engine as sync_engine
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.conftest import make_person, post_form, sign_in
from tests.integration.test_erply_sync_catalog import client as erply_client
from tests.integration.test_erply_sync_catalog import ok, product
from tests.integration.test_erply_sync_documents import DocErply, sale
from tests.integration.test_erply_sync_stock import StockErply, states

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def erply_account(engine: Engine) -> None:
    """Working credentials of the synthetic account: a run starts only with them (review WP4)."""
    from app.core.audit.journal import Actor as _Actor
    from app.core.credentials import service as _credentials
    from app.core.security.secret_box import SecretBox as _Box
    from tests.conftest import TEST_SECRET_KEYS as _KEYS

    with Session(engine) as db:
        if _credentials.active(db, "erply") is None:
            _credentials.replace(
                db,
                _Box.parse(_KEYS),
                _Actor(user_id=None, login="test"),
                "erply",
                _credentials.Credentials("123456", "reader", "pw"),
            )
            db.commit()


KEYS = frozenset(SecretBox.parse(TEST_SECRET_KEYS).keys)

ACTOR = Actor(user_id=None, login="test")
BOX = SecretBox.parse(TEST_SECRET_KEYS)
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


@pytest.fixture
def factory(app_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(app_engine)


def store_credentials(
    engine: Engine, account: str = "123456", mark: RightsMark | None = None
) -> None:
    with Session(engine) as db:
        row = credentials.replace(
            db, BOX, ACTOR, "erply", credentials.Credentials(account, "r", "pw")
        )
        if mark is not None:
            credentials.set_mark(db, ACTOR, "erply", mark, row.version)
        db.commit()


def catalogue(factory: sessionmaker[Session], erply: Any) -> None:
    sync_engine.run(factory, erply_client(erply), "catalog", "full", catalog.sync_catalog)


# --- credentials and marks


def test_a_mark_for_a_version_replaced_meanwhile_is_refused(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, person)
    store_credentials(engine)
    store_credentials(engine)  # another administrator: version 2 is active now
    refused = post_form(
        client,
        "/admin/integrations/erply",
        "/admin/integrations/erply/mark",
        {"mark": "verified", "version": "1", "password": person.password, "code": person.code()},
    )
    assert refused.status_code == 409 and "Реквизиты заменили" in refused.text
    with Session(engine) as db:
        row = credentials.active(db, "erply")
        assert row is not None and row.version > 1 and row.rights_mark == "none"


def test_new_credentials_for_another_account_are_refused_once_data_exists(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
) -> None:
    catalogue(factory, StockErply())  # data of account 123456
    person = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, person)
    refused = post_form(
        client,
        "/admin/integrations/erply",
        "/admin/integrations/erply/credentials",
        {
            "account": "999999",
            "username": "r",
            "new_password": "pw",
            "password": person.password,
            "code": person.code(),
        },
    )
    assert refused.status_code == 409 and "E3014" in refused.text
    with Session(engine) as db:
        working = credentials.active(db, "erply")
        assert working is not None and working.account == "123456"
        assert sync_engine.bound_account(db) == "123456"


# --- the job


def test_the_job_checks_and_decrypts_one_version_and_leaves_its_session_unused(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    fake = StockErply()
    handler = jobs.make_handler("catalog", BOX, "dev", fake, sleep=lambda _s: None)
    store_credentials(engine, mark=RightsMark.DEVELOPMENT)
    with factory() as db:
        handler(JobContext(session=db, job_id=1, job_type="erply.catalog", params={"mode": "full"}))
        assert not db.in_transaction()


def test_a_job_that_cannot_start_shows_its_failure_in_the_data_set_state(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    store_credentials(engine, mark=RightsMark.DEVELOPMENT)
    for box, code in ((None, ErrorCode.SECRET_KEY_UNAVAILABLE.value),):
        handler = jobs.make_handler("stock", box, "dev", StockErply(), sleep=lambda _s: None)
        with factory() as db, pytest.raises(AppError):
            handler(JobContext(session=db, job_id=1, job_type="erply.stock", params={}))
        with Session(engine) as db:
            fresh = db.get(DatasetFreshness, "stock")
            assert fresh is not None and (fresh.last_status, fresh.last_error_code) == (
                "failed",
                code,
            )
    handler = jobs.make_handler("stock", BOX, "prod", StockErply(), sleep=lambda _s: None)
    with factory() as db, pytest.raises(AppError) as unmarked:
        handler(JobContext(session=db, job_id=1, job_type="erply.stock", params={}))
    assert unmarked.value.code == ErplyError.RIGHTS_NOT_MARKED


# --- runs, cursors, resume


def test_a_run_left_running_by_a_stopped_worker_is_closed_and_resumed(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    catalogue(factory, erply)
    with Session(engine) as db:
        db.add(
            SyncRun(
                dataset="catalog",
                mode="full",
                status="running",
                counts={},
                cursor={"since": None, "options": {}, "done:warehouses": True, "done:brands": True},
                account="123456",
            )
        )
        db.commit()
    before = len(erply.calls)
    catalogue(factory, erply)
    asked = [c["request"] for c in erply.calls[before:]]
    assert "getWarehouses" not in asked and "getBrands" not in asked and "getProducts" in asked
    with Session(engine) as db:
        abandoned = db.scalars(select(SyncRun).order_by(SyncRun.id)).all()[-2]
        assert (abandoned.status, abandoned.error_code) == ("failed", "E1010")


def test_a_resumed_document_run_keeps_its_original_windows(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    windows = [
        {"dateFrom": "2026-10-01", "dateTo": "2026-10-31"},
        {"dateFrom": "2026-11-01", "dateTo": "2026-11-30"},
    ]
    with Session(engine) as db:
        db.add(
            SyncRun(
                dataset="sales",
                mode="full",
                status="failed",
                counts={},
                account="123456",
                cursor={
                    "since": None,
                    "options": {"months": 1},
                    "getSalesDocuments:all:windows": windows,
                    "getSalesDocuments:all:window": 1,
                },
            )
        )
        db.commit()
    erply = DocErply()
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )
    dated = [w for w in erply.windows if "dateFrom" in w]
    assert dated == [{"dateFrom": "2026-11-01", "dateTo": "2026-11-30"}]


def test_a_reconciliation_does_not_move_the_incremental_mark(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )
    with Session(engine) as db:
        fresh = db.get(DatasetFreshness, "sales")
        assert fresh is not None and fresh.erply_since == 1_800_000_000
        fresh.erply_since = 1_700_000_000
        db.commit()
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"window_days": 35}
    )
    with Session(engine) as db:
        fresh = db.get(DatasetFreshness, "sales")
        assert fresh is not None and fresh.erply_since == 1_700_000_000


def test_a_reconciliation_window_removes_documents_erply_no_longer_returns(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    """Deletions come from Erply's deletion log, also in a reconciliation (for the window's
    period); a window never concludes them from absence (verification review WP4, cycle 6)."""
    erply = DocErply()
    erply.sales.append(sale(101, [(1, 3, 1)], date="2026-11-03", reserveGoods=0))
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )
    erply.sales = [s for s in erply.sales if s["id"] != 101]
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )
    with Session(engine) as db:
        assert (
            db.scalars(select(SalesLine).where(SalesLine.document_id == 101)).one().removed_at
            is None
        )
    erply.deleted = [101]
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"window_days": 35}
    )
    log = [c for c in erply.calls if c["request"] == "getUserOperationsLog"]
    assert log and log[-1]["tableName"] == "salesDocuments"
    with Session(engine) as db:
        gone = db.scalars(select(SalesLine).where(SalesLine.document_id == 101)).one()
        kept = db.scalars(select(SalesLine).where(SalesLine.document_id == 100)).all()
    assert gone.removed_at is not None and all(line.removed_at is None for line in kept)


def test_open_reserves_and_open_orders_are_read_whatever_their_date(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )
    # An old reservation outside every window: read again by id on each run.
    erply.sales = [sale(100, [(1, 1, Decimal("5"))], date="2020-01-01")]
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"window_days": 35}
    )
    ids = [c for c in erply.calls if c["request"] == "getSalesDocuments" and "ids" in c]
    assert ids and ids[-1]["ids"] == "100"
    with Session(engine) as db:
        line = db.scalars(select(SalesLine).where(SalesLine.stable_row_id == 1)).one()
    assert line.amount == Decimal(5)
    # Purchases: the nightly run asks for every open order without dates.
    sync_engine.run(
        factory,
        erply_client(erply),
        "purchases",
        "full",
        documents.sync_purchases,
        {"window_days": 35},
    )
    open_orders = [c for c in erply.calls if c.get("status") == "PENDING,PARTIALLY_RECEIVED,READY"]
    assert open_orders and "dateFrom" not in open_orders[-1]
    with Session(engine) as db:
        assert db.scalars(select(PurchaseLine)).all()


def test_links_keep_only_document_ids() -> None:
    kept = allowlist.pick(
        "sales_documents",
        {"id": 1, "baseDocuments": [{"id": 5, "clientEmail": "a@b.c", "number": "X"}]},
    )
    assert kept["baseDocuments"] == [5]


# --- stock


def test_stock_waits_for_the_catalogue(engine: Engine, factory: sessionmaker[Session]) -> None:
    with pytest.raises(AppError) as early:
        sync_engine.run(factory, erply_client(StockErply()), "stock", "full", stock.sync_stock)
    assert early.value.code == ErplyError.CATALOG_NOT_READY


def test_an_incomplete_stock_answer_restores_no_zeros(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    catalogue(factory, erply)
    sync_engine.run(factory, erply_client(erply), "stock", "full", stock.sync_stock)

    class FileAnswer(StockErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getProductStock":
                return ok([{"reportLink": "https://example.invalid/file.csv"}])
            return super().answer(request, sent)

    with pytest.raises(AppError) as refused:
        sync_engine.run(factory, erply_client(FileAnswer()), "stock", "full", stock.sync_stock)
    assert refused.value.code == ErplyError.INCOMPLETE_ANSWER
    with Session(engine) as db:
        assert states(db)[(1, 1)].physical == Decimal(10)


def test_a_bad_stock_row_keeps_the_previous_quantity(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    catalogue(factory, erply)
    sync_engine.run(factory, erply_client(erply), "stock", "full", stock.sync_stock)
    erply.stock[1][0]["amountInStock"] = "broken"
    erply.stock[1][1]["amountInStock"] = Decimal("1.1234567")
    sync_engine.run(factory, erply_client(erply), "stock", "full", stock.sync_stock)
    with Session(engine) as db:
        found = states(db)
        assert found[(1, 1)].physical == Decimal(10) and not found[(1, 1)].reconstructed_zero
        assert found[(2, 1)].physical == Decimal(4)
        assert stock.warehouse_freshness(db).keys() == {1, 2}


def test_a_product_with_a_bad_field_is_not_marked_missing(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = StockErply()
    catalogue(factory, erply)
    erply.products[0] = product(1, netWeight="broken")
    catalogue(factory, erply)
    with Session(engine) as db:
        one = db.scalars(select(Product).where(Product.external_id == 1)).one()
    assert one.missing_since is None and one.net_weight == Decimal("12.5")


# --- schedule and page


def test_no_schedule_without_the_key_and_a_pause_after_failures_and_the_quota(
    engine: Engine,
) -> None:
    store_credentials(engine, mark=RightsMark.DEVELOPMENT)
    with Session(engine) as db:
        assert schedule.due(db, "dev", NOW, key_ids=frozenset()) == []
        # A key ring without the version the credentials were saved with: blocked too.
        assert schedule.due(db, "dev", NOW, key_ids=frozenset({"other"})) == []
        assert schedule.blocked(db, "dev", frozenset({"other"})) == "erply.ui.blocked.no_key"
        assert all(r.next_at is None for r in schedule.freshness(db, "dev", frozenset(), NOW))
        # A run that began at 07:00 and failed at 07:55: the pause counts from its end.
        db.add(
            DatasetFreshness(
                account="123456",
                dataset="sales",
                last_status="failed",
                last_error_code="E3008",
                last_attempt_at=NOW - timedelta(hours=1),
                last_finished_at=NOW - timedelta(minutes=5),
            )
        )
        db.commit()
        assert "erply.sales" not in dict(schedule.due(db, "dev", NOW, key_ids=KEYS))
        later = NOW + timedelta(minutes=11)
        assert "erply.sales" in dict(schedule.due(db, "dev", later, key_ids=KEYS))
        # The quota belongs to the account: nothing until the pause it left is over.
        db.add(AccountState(account="123456", quota_until=NOW + timedelta(minutes=60)))
        db.commit()
        assert schedule.due(db, "dev", NOW + timedelta(minutes=20), key_ids=KEYS) == []
        assert schedule.due(db, "dev", NOW + timedelta(minutes=61), key_ids=KEYS)


def test_the_next_run_shows_the_nightly_run_when_it_comes_first(engine: Engine) -> None:
    store_credentials(engine, mark=RightsMark.DEVELOPMENT)
    # 23:00 in Tallinn; the catalogue ran at 22:30, its period is 4 h, the nightly run is 02:00.
    late = datetime(2026, 12, 1, 21, 0, tzinfo=UTC)
    with Session(engine) as db:
        db.add(
            DatasetFreshness(
                account="123456",
                dataset="catalog",
                last_status="succeeded",
                last_attempt_at=late - timedelta(minutes=30),
                last_success_at=late - timedelta(minutes=30),
                last_full_at=late - timedelta(hours=1),
            )
        )
        db.commit()
        row = {r.dataset: r for r in schedule.freshness(db, "dev", KEYS, late)}["catalog"]
    assert row.next_at == datetime(2026, 12, 2, 0, 0, tzinfo=UTC)  # 02:00 Tallinn


def test_run_now_reuses_a_queued_run(engine: Engine) -> None:
    with Session(engine) as db:
        queued = enqueue(
            db, "erply.sales", {"mode": "full", "window_days": 35}, requested_by="schedule"
        )
        assert schedule.run_now(db, "sales", "admin") == queued
        db.commit()
        assert len(db.scalars(select(JobRun)).all()) == 1


def test_reserve_discrepancies_are_shown_on_the_integration_page(
    engine: Engine, app: FastAPI, client: TestClient, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    catalogue(factory, erply)
    sync_engine.run(factory, erply_client(erply), "stock", "full", stock.sync_stock)
    sync_engine.run(
        factory, erply_client(erply), "sales", "full", documents.sync_sales, {"months": 1}
    )
    person = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, person)
    page = client.get("/admin/integrations/erply").text
    assert "Расхождения данных" in page and "Строки резерва" in page
    with Session(engine) as db:
        assert len(documents.reserve_problems(db)) == len(documents.reserve_mismatches(db)) >= 1
        assert db.scalars(select(StockState)).first() is not None
