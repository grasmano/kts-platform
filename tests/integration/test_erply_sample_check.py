"""Reconciliation with Erply (E06) on a synthetic account. Expected counts are read off the fake
by hand: products 1-5 and 9 of the catalogue x warehouses 1 and 2, one open order row."""

from decimal import Decimal

import pytest
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Product, Warehouse
from app.integrations.erply import sample_check
from app.integrations.erply.models import StockState
from app.integrations.erply.sync import catalog, documents, stock
from app.integrations.erply.sync import engine as sync_engine
from tests.integration.test_erply_sync_catalog import client
from tests.integration.test_erply_sync_documents import DocErply, erply_account, factory

pytestmark = pytest.mark.db

__all__ = ["erply_account", "factory"]  # fixtures shared with the document tests

SYNCED_AT = 1_800_000_000  # requestUnixTime of every fake answer: the purchases mark


@pytest.fixture
def synced(factory: sessionmaker[Session]) -> DocErply:
    erply = DocErply()
    for dataset, work in (
        ("catalog", catalog.sync_catalog),
        ("stock", stock.sync_stock),
        ("purchases", documents.sync_purchases),
    ):
        sync_engine.run(factory, client(erply), dataset, "full", work)
    return erply


def test_freshly_synchronised_data_matches_erply(
    factory: sessionmaker[Session], synced: DocErply
) -> None:
    report = sample_check.check(factory, client(synced))
    assert (report.warehouses, report.stock_pairs, report.stock_equal) == (2, 12, 12)
    assert (report.order_rows, report.order_equal) == (1, 1)
    assert report.stock_matches and report.orders_match


def test_stock_and_reserve_differences_are_counted_apart(
    factory: sessionmaker[Session], synced: DocErply
) -> None:
    synced.stock[1][0]["amountInStock"] = Decimal("11")  # product 1 in warehouse 1: was 10
    synced.stock[2].append({"productID": 2, "amountInStock": 0, "amountReserved": 1})
    report = sample_check.check(factory, client(synced))
    assert (report.stock_pairs, report.stock_equal) == (12, 10)
    assert (report.physical_differs, report.reserved_differs) == (1, 1)
    assert not report.stock_matches and report.orders_match


def test_a_product_unknown_to_the_catalogue_is_a_difference(
    factory: sessionmaker[Session], synced: DocErply
) -> None:
    synced.stock[1].append({"productID": 77, "amountInStock": 5, "amountReserved": 0})
    report = sample_check.check(factory, client(synced))
    assert report.stock_unknown_product == 1 and not report.stock_matches


def test_an_order_row_changed_before_the_last_run_is_a_difference(
    factory: sessionmaker[Session], synced: DocErply
) -> None:
    order = synced.purchases["PRCORDER"][0]
    order["rows"][0]["amount"] = 50  # was 40
    order["lastModified"] = SYNCED_AT - 100  # Erply says: changed before our last run
    report = sample_check.check(factory, client(synced))
    assert report.order_rows_differing == 1 and report.order_differs == {"amount": 1}
    assert report.order_changed_after_sync == 0
    assert not report.orders_match


def test_an_order_row_changed_after_the_last_run_is_explained(
    factory: sessionmaker[Session], synced: DocErply
) -> None:
    order = synced.purchases["PRCORDER"][0]
    order["rows"][0]["deliveryDate"] = "2027-02-15"
    order["lastModified"] = SYNCED_AT + 100
    report = sample_check.check(factory, client(synced))
    assert report.order_differs == {"delivery_date": 1}
    assert report.order_changed_after_sync == 1
    assert report.orders_match


def test_an_order_row_without_a_time_of_change_stays_a_difference(
    factory: sessionmaker[Session], synced: DocErply
) -> None:
    """Review WP6 data: the amount differs (50 against 40) and Erply gives no lastModified. An
    unknown time proves no later change: the row stays an unexplained difference."""
    order = synced.purchases["PRCORDER"][0]
    order["rows"][0]["amount"] = 50
    order.pop("lastModified", None)
    report = sample_check.check(factory, client(synced))
    assert report.order_rows_differing == 1
    assert (report.order_changed_after_sync, report.order_change_time_unknown) == (0, 1)
    assert not report.orders_match


def test_a_zero_missing_in_the_database_is_a_difference(
    engine: Engine, factory: sessionmaker[Session], synced: DocErply
) -> None:
    """Review WP6 data: Erply leaves product 1 out of warehouse 1 (so it has zero there) and the
    database has no state for the pair instead of that zero (E01): one difference, 12 pairs still
    checked — it was a match, the pair was in no count."""
    synced.stock[1] = [r for r in synced.stock[1] if r["productID"] != 1]
    with Session(engine) as db:
        product = db.scalars(select(Product.id).where(Product.external_id == 1)).one()
        warehouse = db.scalars(select(Warehouse.id).where(Warehouse.external_id == 1)).one()
        db.execute(
            delete(StockState).where(
                StockState.product_id == product, StockState.warehouse_id == warehouse
            )
        )
        db.commit()
    report = sample_check.check(factory, client(synced))
    assert (report.stock_pairs, report.stock_zero_missing_here) == (12, 1)
    assert not report.stock_matches


def test_an_open_order_erply_no_longer_lists_is_a_difference(
    factory: sessionmaker[Session], synced: DocErply
) -> None:
    synced.purchases["PRCORDER"] = []
    report = sample_check.check(factory, client(synced))
    assert (report.order_rows, report.order_only_here) == (1, 1)
    assert not report.orders_match


def test_the_command_prints_counts_only_and_fails_on_differences(
    engine: Engine, factory: sessionmaker[Session], synced: DocErply
) -> None:
    synced.stock[1][0]["amountInStock"] = Decimal("11")
    printed: list[str] = []
    code = sample_check.main(
        [], lambda: sample_check.check(factory, client(synced)), printed.append
    )
    assert code == 1
    text = "\n".join(printed)
    assert "physical differs 1" in text and "E06 stock: DIFFERENCES" in text
    # No code, name, number or quantity of the account's data.
    for value in ("SKU-", "Heater", "Main", "Poland", "40", "10.5", "123456"):
        assert value not in text
