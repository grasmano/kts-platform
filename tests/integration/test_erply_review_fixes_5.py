"""Findings of the WP4 verification review, cycle 4 (docs/reviews/2026-12-01-wp4-verify-4.md)."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, event, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Product
from app.core.audit.journal import Actor
from app.core.credentials import service as credentials
from app.core.credentials.models import RightsMark
from app.core.db import create_session_factory
from app.core.errors import AppError
from app.core.security.secret_box import SecretBox
from app.integrations.erply import schedule
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import DatasetFreshness, SalesLine, SyncRun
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
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
# Inside a 35-day window and the current month's window whatever today is.
# One date for the fixtures and for the windows of the runs (the clock of the sales sync is
# fixed below): the tests do not depend on today or on midnight between collection and run.
TODAY = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
RECENT = TODAY.date().isoformat()


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(documents, "utc_now", lambda: TODAY)


@pytest.fixture(autouse=True)
def erply_account(engine: Engine) -> None:
    with Session(engine) as db:
        if credentials.active(db, "erply") is None:
            row = credentials.replace(
                db, BOX, ACTOR, "erply", credentials.Credentials("123456", "r", "pw")
            )
            credentials.set_mark(db, ACTOR, "erply", RightsMark.DEVELOPMENT, row.version)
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


# --- marks of another or no known account


def test_marks_without_a_known_owner_are_not_the_accounts(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    """Rows kept from before migration 0012 have no account: they are not taken as this one's."""
    with Session(engine) as db:
        db.add(
            DatasetFreshness(
                dataset="sales",
                account=None,
                last_full_at=NOW,
                last_success_at=NOW,
                erply_since=1_700_000_000,
                last_attempt_at=NOW,
                last_status="succeeded",
            )
        )
        db.commit()
        plan = dict(schedule.due(db, "dev", NOW + timedelta(minutes=5), key_ids=KEYS))
        row = {r.dataset: r for r in schedule.freshness(db, "dev", KEYS, NOW)}["sales"]
    assert plan["erply.sales"] == {"mode": "full"}
    assert row.last_success_at is None and row.stale
    erply = DocErply()
    run(factory, erply, "sales", "incremental")
    assert not [c for c in erply.calls if "changedSince" in c]


def test_a_reconciliation_queued_for_the_old_account_loads_the_new_one_in_full(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    with Session(engine) as db:
        db.add(
            DatasetFreshness(
                dataset="sales",
                account="999999",
                last_full_at=NOW,
                last_success_at=NOW,
                erply_since=1_700_000_000,
            )
        )
        db.commit()
    erply = DocErply()
    run_id = run(factory, erply, "sales", "full", {"window_days": 35})
    dated = [c for c in erply.calls if c["request"] == "getSalesDocuments" and "dateFrom" in c]
    assert len(dated) == 25  # 24 months back and the current one, not a 35-day window
    with Session(engine) as db:
        record = db.get(SyncRun, run_id)
        fresh = db.get(DatasetFreshness, "sales")
    assert record is not None and "window_days" not in record.cursor.get("options", {})
    assert fresh is not None and fresh.account == "123456" and fresh.erply_since == 1_800_000_000


# --- incomplete windows and answers


def test_a_window_cut_by_a_repeated_page_concludes_no_deletion(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    erply = DocErply()
    erply.sales.append(sale(101, [(1, 3, 1)], reserveGoods=0, date=RECENT))
    run(factory, erply, "sales", "full", {"months": 0})
    monkeypatch.setattr(documents, "PAGE", 2)
    page = [sale(100, [(1, 1, 2)]), dict(sale(102, [(1, 2, 1)], reserveGoods=0), id=None)]

    class Repeats(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                return ok(page)  # the same full page whatever pageNo, no total
            return super().answer(request, sent)

    with pytest.raises(AppError) as cut:
        run(factory, Repeats(), "sales", "full", {"window_days": 35})
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER
    with Session(engine) as db:
        line = db.scalars(select(SalesLine).where(SalesLine.document_id == 101)).one()
    assert line.removed_at is None


@pytest.mark.parametrize("field", ["recordsInResponse", "recordsTotal"])
def test_a_stated_count_given_as_null_is_not_complete(field: str) -> None:
    answer = {"status": {"responseStatus": "ok", field: None}, "records": []}
    with pytest.raises(AppError) as refused:
        sync_engine.complete_records(answer)
    assert refused.value.code == ErplyError.INCOMPLETE_ANSWER
    assert sync_engine.complete_records({"status": {"responseStatus": "ok"}, "records": []}) == []


def test_a_rolled_back_record_still_counts_as_an_error(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    broken = sale(100, [(1, 1, 1)])
    broken["rows"].append({"productID": 2, "amount": 1})  # no stableRowID
    erply.sales = [broken]
    run_id = run(factory, erply, "sales", "full", {"months": 0})
    with Session(engine) as db:
        record = db.get(SyncRun, run_id)
    assert record is not None and record.counts.get("errors", 0) >= 1
    assert record.counts.get("rows", 0) == 0


# --- warehouse completeness under a concurrent catalogue


def test_a_product_committed_while_freshness_is_read_makes_the_warehouse_incomplete(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    """Just before the statement that reads stock rows runs, the catalogue commits a new
    product. A version reading the product count in a statement of its own, before that, would
    compare the old count with the old rows and call the warehouse complete."""
    erply = StockErply()
    run(factory, erply, "catalog")
    run(factory, erply, "stock")
    reader = create_session_factory(engine)()
    added = {"done": False}

    def before(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "stock_state" in statement and not added["done"]:
            added["done"] = True
            with Session(engine) as other:
                other.add(Product(external_id=777, name="New", source_system="erply", active=True))
                other.commit()

    connection = reader.connection()
    event.listen(connection, "before_cursor_execute", before)
    try:
        fresh = stock.warehouse_freshness(reader)
    finally:
        event.remove(connection, "before_cursor_execute", before)
        reader.close()
    assert added["done"] and fresh[1] is None and fresh[2] is None
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM catalog.product WHERE external_id = 777"))


# --- cycle 5: complete readings only


def stored_recent_sale(factory: sessionmaker[Session]) -> None:
    erply = DocErply()
    erply.sales = [
        sale(100, [(1, 1, 2)], date=RECENT),
        sale(101, [(1, 3, 1)], reserveGoods=0, date=RECENT),
    ]
    run(factory, erply, "sales", "full", {"months": 0})


def sale_101_removed(engine: Engine) -> bool:
    with Session(engine) as db:
        line = db.scalars(select(SalesLine).where(SalesLine.document_id == 101)).one()
        return line.removed_at is not None


def test_ids_repeated_in_another_order_fail_the_reading(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    stored_recent_sale(factory)
    monkeypatch.setattr(documents, "PAGE", 2)
    first = [sale(100, [(1, 1, 2)], date=RECENT), sale(102, [(1, 2, 1)], date=RECENT)]

    class Reordered(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                page = first if sent["pageNo"] == "1" else list(reversed(first))
                return ok(page)
            return super().answer(request, sent)

    with pytest.raises(AppError) as cut:
        run(factory, Reordered(), "sales", "full", {"window_days": 35})
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER and not sale_101_removed(engine)


def test_a_short_page_below_the_stated_total_fails_the_reading(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    stored_recent_sale(factory)

    class Short(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                return ok([sale(100, [(1, 1, 2)], date=RECENT)], total=2)  # 1 of 2
            return super().answer(request, sent)

    with pytest.raises(AppError) as cut:
        run(factory, Short(), "sales", "full", {"window_days": 35})
    assert cut.value.code == ErplyError.INCOMPLETE_ANSWER and not sale_101_removed(engine)


def test_an_unreadable_id_in_a_window_concludes_no_deletion(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    stored_recent_sale(factory)

    class Damaged(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                damaged = dict(sale(101, [(1, 3, 1)], reserveGoods=0, date=RECENT), id=None)
                return ok([sale(100, [(1, 1, 2)], date=RECENT), damaged], total=2)
            return super().answer(request, sent)

    run(factory, Damaged(), "sales", "full", {"window_days": 35})
    assert not sale_101_removed(engine)


def test_an_incomplete_first_load_moves_no_marks(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(documents, "PAGE", 1)

    class Repeats(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                return ok([sale(100, [(1, 1, 2)], date=RECENT)])  # page 2 repeats page 1
            return super().answer(request, sent)

    with pytest.raises(AppError):
        run(factory, Repeats(), "sales", "full", {"months": 0})
    with Session(engine) as db:
        fresh = db.get(DatasetFreshness, "sales")
    assert fresh is not None and fresh.last_full_at is None and fresh.erply_since is None
    assert fresh.last_success_at is None and fresh.last_status == "failed"


def test_a_failed_run_keeps_the_corrected_options_for_its_resume(
    engine: Engine, factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reconciliation queued for the old account runs in full; if it fails after a committed
    page, its cursor holds the corrected options, so the next full run resumes it."""
    with Session(engine) as db:
        db.add(
            DatasetFreshness(
                dataset="sales",
                account="999999",
                last_full_at=NOW,
                last_success_at=NOW,
                erply_since=1_700_000_000,
            )
        )
        db.commit()
    monkeypatch.setattr(documents, "PAGE", 1)
    asked: list[str] = []

    class FailsInTheSecondWindow(DocErply):
        def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
            if request == "getSalesDocuments" and "dateFrom" in sent:
                if sent["dateFrom"] not in asked:
                    asked.append(sent["dateFrom"])
                second = asked.index(sent["dateFrom"]) == 1
                if second and sent["pageNo"] == "2":
                    return {"status": {"responseStatus": "error", "errorCode": 9999}}
                if sent["pageNo"] == "1":
                    return ok([sale(100, [(1, 1, 2)], date=RECENT)])
                return ok([])
            return super().answer(request, sent)

    failing = FailsInTheSecondWindow()
    # The same document everywhere: no conclusion is drawn, so nothing has to be read again.
    failing.sales = [sale(100, [(1, 1, 2)], date=RECENT)]
    with pytest.raises(AppError):
        run(factory, failing, "sales", "full", {"window_days": 35})
    with Session(engine) as db:
        failed = db.scalars(
            select(SyncRun).where(SyncRun.dataset == "sales").order_by(SyncRun.id.desc())
        ).first()
    assert failed is not None and failed.status == "failed"
    assert failed.cursor["options"] == {}  # the corrected options, not the queued window
    windows = failed.cursor["getSalesDocuments:all:windows"]
    assert len(windows) == 25 and failed.cursor["getSalesDocuments:all:window"] == 1
    resumed = DocErply()
    resumed.sales = [sale(100, [(1, 1, 2)], date=RECENT)]
    run(factory, resumed, "sales", "full", {})
    first = [c for c in resumed.calls if c["request"] == "getSalesDocuments" and "dateFrom" in c]
    # Resumed: it starts at the second window, where the failed run stopped, not at the first.
    assert first and first[0]["dateFrom"] == windows[1]["dateFrom"]
