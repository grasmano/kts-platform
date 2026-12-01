"""Stock synchronisation on a synthetic Erply (ERP-03, E01, E11, D-53)."""

from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Product, Warehouse
from app.core.db import create_session_factory
from app.core.errors import AppError
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import DatasetFreshness, StockHistory, StockState, SyncError
from app.integrations.erply.sync import catalog, engine, stock
from tests.integration.test_erply_sync_catalog import Erply, client, ok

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


class StockErply(Erply):
    def __init__(self) -> None:
        super().__init__()
        # warehouse external id -> records; products 1-5 and 9 exist in the catalogue.
        self.stock: dict[int, list[dict[str, Any]]] = {
            1: [
                {"productID": 1, "amountInStock": Decimal("10"), "amountReserved": Decimal("3")},
                {"productID": 2, "amountInStock": 4, "amountReserved": 0},
            ],
            2: [{"productID": 1, "amountInStock": Decimal("2.5"), "amountReserved": 0}],
        }

    def answer(self, request: str, sent: dict[str, str]) -> dict[str, Any]:
        if request == "getProductStock":
            assert sent["getAmountReserved"] == "1"
            return ok(self.stock[int(sent["warehouseID"])])
        return super().answer(request, sent)


def states(db: Session) -> dict[tuple[int, int], StockState]:
    products = {p.id: p.external_id for p in db.scalars(select(Product))}
    warehouses = {w.id: w.external_id for w in db.scalars(select(Warehouse))}
    return {
        (products[s.product_id], warehouses[s.warehouse_id]): s
        for s in db.scalars(select(StockState))
    }


def run_stock(factory: sessionmaker[Session], erply: StockErply) -> int:
    return engine.run(factory, client(erply), "stock", "full", stock.sync_stock)


@pytest.fixture
def erply(factory: sessionmaker[Session]) -> StockErply:
    fake = StockErply()
    engine.run(factory, client(fake), "catalog", "full", catalog.sync_catalog)
    return fake


def test_stock_with_reserve_and_restored_zeros(
    engine: Engine, factory: sessionmaker[Session], erply: StockErply
) -> None:
    run_stock(factory, erply)
    with Session(engine) as db:
        found = states(db)
    one = found[(1, 1)]
    assert (one.physical, one.reserved, one.available) == (Decimal(10), Decimal(3), Decimal(7))
    assert not one.reconstructed_zero
    assert found[(1, 2)].physical == Decimal("2.5")
    # E01: a catalogue product Erply leaves out is zero, marked restored, and does not vanish.
    zero = found[(3, 1)]
    assert (zero.physical, zero.reserved, zero.reconstructed_zero) == (Decimal(0), Decimal(0), True)
    assert len(found) == 6 * 2  # every product in every warehouse


def test_a_run_without_changes_adds_no_history_but_counts_as_success(
    engine: Engine, factory: sessionmaker[Session], erply: StockErply
) -> None:
    run_stock(factory, erply)
    with Session(engine) as db:
        rows_before = len(db.scalars(select(StockHistory)).all())
        first_success = db.get(DatasetFreshness, "stock")
        assert first_success is not None
        checked_before = states(db)[(1, 1)].checked_at
        first_at = first_success.last_success_at
    run_stock(factory, erply)
    with Session(engine) as db:
        assert len(db.scalars(select(StockHistory)).all()) == rows_before  # E11
        fresh = db.get(DatasetFreshness, "stock")
        assert fresh is not None and fresh.last_status == "succeeded"
        assert first_at is not None and fresh.last_success_at is not None
        assert fresh.last_success_at > first_at
        assert states(db)[(1, 1)].checked_at > checked_before


def test_a_change_closes_the_history_period_and_opens_a_new_one(
    engine: Engine, factory: sessionmaker[Session], erply: StockErply
) -> None:
    run_stock(factory, erply)
    erply.stock[1][0]["amountInStock"] = Decimal("8")
    erply.stock[1].append({"productID": 3, "amountInStock": 1, "amountReserved": 0})
    run_stock(factory, erply)
    with Session(engine) as db:
        found = states(db)
        assert found[(1, 1)].available == Decimal(5)
        assert not found[(3, 1)].reconstructed_zero
        product_one = found[(1, 1)].product_id
        periods = db.scalars(
            select(StockHistory)
            .where(
                StockHistory.product_id == product_one,
                StockHistory.warehouse_id == found[(1, 1)].warehouse_id,
            )
            .order_by(StockHistory.valid_from)
        ).all()
    assert [p.physical for p in periods] == [Decimal(10), Decimal(8)]
    assert periods[0].valid_to == periods[1].valid_from and periods[1].valid_to is None


def test_a_failed_warehouse_substitutes_no_zeros_and_keeps_the_last_state(
    engine: Engine, factory: sessionmaker[Session], erply: StockErply
) -> None:
    run_stock(factory, erply)
    erply.stock[2] = []  # would read as "everything zero" if the request had succeeded
    erply.fail, erply.fail_times = "getProductStock", 8
    with pytest.raises(AppError) as failed:
        run_stock(factory, erply)
    assert failed.value.code == ErplyError.UNREACHABLE
    with Session(engine) as db:
        assert states(db)[(1, 2)].physical == Decimal("2.5")
        fresh = db.get(DatasetFreshness, "stock")
        assert fresh is not None and fresh.last_status == "failed"


def test_a_product_unknown_to_the_catalogue_is_a_record_error(
    engine: Engine, factory: sessionmaker[Session], erply: StockErply
) -> None:
    erply.stock[1].append({"productID": 777, "amountInStock": 5, "amountReserved": 0})
    run_id = run_stock(factory, erply)
    with Session(engine) as db:
        errors = db.scalars(select(SyncError).where(SyncError.sync_run_id == run_id)).all()
    assert [(e.record_key, e.code) for e in errors] == [("777", "unknown_product")]
