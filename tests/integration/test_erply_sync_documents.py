"""Sales and purchase documents on a synthetic Erply (ERP-04, ERP-05, E12, D-18, D-19, D-28)."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.db import create_session_factory
from app.integrations.erply.models import PurchaseLine, RawRecord, SalesLine
from app.integrations.erply.sync import catalog, documents, stock
from app.integrations.erply.sync import engine as sync_engine
from tests.integration.test_erply_sync_catalog import client, ok
from tests.integration.test_erply_sync_stock import StockErply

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


@pytest.fixture
def factory(app_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(app_engine)


def sale(doc: int, rows: list[tuple[int, int, Any]], **extra: Any) -> dict[str, Any]:
    return {
        "id": doc,
        "type": "ORDER",
        "number": f"S-{doc}",
        "date": "2026-11-02",
        "warehouseID": 1,
        "clientID": 4242,
        "clientName": "Customer Ltd",  # not kept (D-19)
        "clientEmail": "someone@example.com",
        "notes": "free text",
        "reserveGoods": 1,
        "reserveGoodsUntilDate": "2099-01-01",
        "invoiceState": "READY",
        "followUpDocuments": [{"id": 900}],
        "rows": [
            {"stableRowID": stable, "productID": product, "amount": amount, "rowID": stable * 10}
            for stable, product, amount in rows
        ],
        **extra,
    }


def paged(records: list[dict[str, Any]], sent: dict[str, str]) -> dict[str, Any]:
    """One page of the records, as Erply pages them (pageNo, recordsOnPage), with the total."""
    size = int(sent.get("recordsOnPage", 20))
    page = int(sent.get("pageNo", 1))
    return ok(records[(page - 1) * size : page * size], total=len(records))


class DocErply(StockErply):
    def __init__(self) -> None:
        super().__init__()
        self.sales: list[dict[str, Any]] = [sale(100, [(1, 1, Decimal("2")), (2, 2, 1)])]
        self.purchases: dict[str, list[dict[str, Any]]] = {
            "PRCORDER": [
                {
                    "id": 500,
                    "type": "PRCORDER",
                    "status": "PENDING",
                    "date": "2026-10-01",
                    "warehouseID": 1,
                    "supplierID": 501,
                    "confirmed": 1,
                    "rows": [
                        {
                            "stableRowID": 1,
                            "productID": 1,
                            "amount": 40,
                            "price": Decimal("10.5"),
                            "deliveryDate": "2027-01-15",
                        }
                    ],
                },
            ],
        }
        self.windows: list[dict[str, str]] = []
        # Documents that exist in Erply but fall in no date window of the fake.
        self.extra_sales: list[dict[str, Any]] = []

    def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
        if request == "getSalesDocuments" and "ids" in sent:
            # By id, as Erply does: only the documents asked for that exist.
            wanted = {int(i) for i in sent["ids"].split(",")}
            found = [
                s
                for s in self.sales + self.extra_sales
                if isinstance(s["id"], int) and s["id"] in wanted
            ]
            return ok(found, total=len(found))
        if request == "getSalesDocuments":
            assert sent["getRowsForAllInvoices"] == "1"
            self.windows.append(
                {k: sent[k] for k in ("dateFrom", "dateTo", "changedSince") if k in sent}
            )
            in_window = [
                s
                for s in self.sales
                if "dateFrom" not in sent or sent["dateFrom"] <= s["date"] <= sent["dateTo"]
            ]
            return paged(in_window, sent)
        if request == "getPurchaseDocuments":
            found = [
                p
                for p in self.purchases.get(sent["type"], [])
                if "dateFrom" not in sent or sent["dateFrom"] <= p["date"] <= sent["dateTo"]
            ]
            return paged(found, sent)
        return super().answer(request, sent)


def test_months_cover_the_window_oldest_first() -> None:
    ranges = documents.months(date(2026, 11, 30), 2)
    assert ranges == [
        (date(2026, 9, 1), date(2026, 9, 30)),
        (date(2026, 10, 1), date(2026, 10, 31)),
        (date(2026, 11, 1), date(2026, 11, 30)),
    ]
    assert documents.months(date(2027, 1, 10), 1)[0] == (date(2026, 12, 1), date(2026, 12, 31))
    assert len(documents.months(date(2026, 11, 30), 24)) == 25


def test_sales_rows_are_kept_by_stable_row_without_customer_data(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    sync_engine.run(factory, client(erply), "sales", "full", documents.sync_sales, {"months": 2})
    dated = [w for w in erply.windows if "dateFrom" in w]
    assert len(dated) == 3  # two months back and the current one; then the open reserves by id
    with Session(engine) as db:
        lines = {line.stable_row_id: line for line in db.scalars(select(SalesLine))}
        raw = db.scalars(select(RawRecord).where(RawRecord.dataset == "sales_documents")).one()
    assert sorted(lines) == [1, 2]
    first = lines[1]
    assert (first.document_id, first.product_external_id, first.amount) == (100, 1, Decimal(2))
    assert (first.client_external_id, first.reserve_goods, first.follow_up_documents) == (
        4242,
        True,
        [900],
    )
    assert first.doc_date == date(2026, 11, 2)
    for absent in ("clientName", "clientEmail", "notes", "rows"):
        assert absent not in raw.payload


def test_an_edited_document_marks_rows_it_no_longer_has_and_reruns_add_no_duplicates(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    sync_engine.run(factory, client(erply), "sales", "full", documents.sync_sales, {"months": 1})
    erply.sales = [sale(100, [(1, 1, Decimal("3"))])]
    sync_engine.run(factory, client(erply), "sales", "full", documents.sync_sales, {"months": 1})
    with Session(engine) as db:
        lines = {line.stable_row_id: line for line in db.scalars(select(SalesLine))}
    assert len(lines) == 2
    assert lines[1].amount == Decimal(3) and lines[1].removed_at is None
    assert lines[2].removed_at is not None


def test_an_incremental_run_asks_for_changes_and_applies_deletions(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    sync_engine.run(factory, client(erply), "sales", "full", documents.sync_sales, {"months": 1})
    erply.deleted = [100]
    sync_engine.run(factory, client(erply), "sales", "incremental", documents.sync_sales)
    assert erply.windows[-1] == {"changedSince": "1800000000"}
    log = [c for c in erply.calls if c["request"] == "getUserOperationsLog"][-1]
    assert log["tableName"] == "salesDocuments"
    with Session(engine) as db:
        assert all(line.removed_at is not None for line in db.scalars(select(SalesLine)))


def test_purchase_rows_keep_the_row_eta_and_the_order_type(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = DocErply()
    sync_engine.run(
        factory, client(erply), "purchases", "full", documents.sync_purchases, {"months": 2}
    )
    asked = {c["type"] for c in erply.calls if c["request"] == "getPurchaseDocuments"}
    assert asked == set(documents.PURCHASE_TYPES)
    with Session(engine) as db:
        line = db.scalars(select(PurchaseLine)).one()
    assert (line.doc_type, line.status, line.amount) == ("PRCORDER", "PENDING", Decimal(40))
    assert (line.delivery_date, line.supplier_external_id, line.unit_cost) == (
        date(2027, 1, 15),
        501,
        Decimal("10.5"),
    )


def test_open_reserving_rows_are_reconciled_with_the_stock_reserve(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    """E12: product 1 in warehouse 1 has 3 reserved in stock; the open reserving rows sum to 2."""
    erply = DocErply()
    sync_engine.run(factory, client(erply), "catalog", "full", catalog.sync_catalog)
    sync_engine.run(factory, client(erply), "stock", "full", stock.sync_stock)
    sync_engine.run(factory, client(erply), "sales", "full", documents.sync_sales, {"months": 1})
    with Session(engine) as db:
        found = documents.reserve_mismatches(db)
    assert (1, 1, Decimal(2), Decimal(3)) in found
    # Product 2: a reserving row of 1, but nothing reserved in stock.
    assert (2, 1, Decimal(1), Decimal(0)) in found
    erply.stock[1][0]["amountReserved"] = Decimal("2")
    erply.stock[1][1]["amountReserved"] = Decimal("1")
    sync_engine.run(factory, client(erply), "stock", "full", stock.sync_stock)
    with Session(engine) as db:
        assert documents.reserve_mismatches(db) == []
