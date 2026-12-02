"""Reconciliation with Erply (E06, Gate 2): ``python -m app.cli erply-sample-check``.

Reads from Erply, with the working credentials and their rights mark (D-59) and through the shared
throttle, the same data the synchronisation keeps, and compares it with the database:

- **stock and reserve** of every known product x warehouse (``getProductStock`` with
  ``getAmountReserved=1``, one request per warehouse; a product Erply leaves out has zero, and
  the database must hold that zero: a missing state is a difference, not a match — E01);
- **open purchase order rows** (``getPurchaseDocuments``, orders in an open status): product,
  warehouse, quantity, ETA, status, by ``(document, stableRowID)``.

The sample of E06 is the whole set: the requests are the same. Only counts are printed — no
quantity, code, name, number or credential (AGENTS.md: owner's data stays on the machine). Run
it right after a successful stock and purchases run: what changed in Erply since then differs by
nature; order rows of a document Erply changed after the last successful purchases run are
counted apart — only when both times are known and the change is the later one. A row whose time
of change is unknown stays a difference: an unknown time proves nothing (AGENTS.md). Nothing is
written to the database or to Erply.
"""

import argparse
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Product, Warehouse
from app.core.errors import AppError
from app.core.types import utc_now
from app.integrations.erply import allowlist as a
from app.integrations.erply.client import ErplyClient
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import DatasetFreshness, PurchaseLine, StockState
from app.integrations.erply.sync.documents import OPEN_ORDER_STATUSES, purchase_values
from app.integrations.erply.sync.engine import check_page, complete_records

ZERO: Final = Decimal(0)
PAGE: Final = 100
MAX_PAGES: Final = 10_000
ORDER_FIELDS: Final = (
    "product_external_id",
    "warehouse_external_id",
    "amount",
    "delivery_date",
    "status",
)


@dataclass
class Report:
    warehouses: int = 0
    stock_pairs: int = 0
    stock_equal: int = 0
    physical_differs: int = 0
    reserved_differs: int = 0
    # Erply names a known product in a warehouse where the database has no state for it.
    stock_missing_here: int = 0
    # Erply leaves a known product out (zero) and the database has no state, not the zero (E01).
    stock_zero_missing_here: int = 0
    # Erply names a product the catalogue does not know (the catalogue run brings it).
    stock_unknown_product: int = 0
    stock_unreadable: int = 0
    order_rows: int = 0
    order_equal: int = 0
    order_differs: Counter[str] = field(default_factory=Counter)
    order_rows_differing: int = 0
    order_only_erply: int = 0
    order_only_here: int = 0
    # Differences in documents Erply changed after the last successful purchases run.
    order_changed_after_sync: int = 0
    # Differences whose time of change in Erply, or the time of the last run, is unknown.
    order_change_time_unknown: int = 0
    order_unreadable: int = 0
    stock_synced_at: datetime | None = None
    purchases_synced_at: datetime | None = None

    @property
    def stock_matches(self) -> bool:
        return (
            self.physical_differs
            == self.reserved_differs
            == self.stock_missing_here
            == self.stock_zero_missing_here
            == self.stock_unknown_product
            == self.stock_unreadable
            == 0
        )

    @property
    def orders_match(self) -> bool:
        unexplained = (
            self.order_rows_differing + self.order_only_erply - self.order_changed_after_sync
        )
        return unexplained == 0 and self.order_only_here == 0 and self.order_unreadable == 0


def check(factory: sessionmaker[Session], client: ErplyClient) -> Report:
    report = Report()
    with factory() as db:
        report.stock_synced_at = _success(db, "stock")
        report.purchases_synced_at = _success(db, "purchases")
        purchases_since = _since(db, "purchases")
    _check_stock(factory, client, report)
    _check_orders(factory, client, report, purchases_since)
    return report


def _success(db: Session, dataset: str) -> datetime | None:
    row = db.get(DatasetFreshness, dataset)
    return row.last_success_at if row is not None else None


def _since(db: Session, dataset: str) -> int | None:
    row = db.get(DatasetFreshness, dataset)
    return row.erply_since if row is not None else None


def _check_stock(factory: sessionmaker[Session], client: ErplyClient, report: Report) -> None:
    with factory() as db:
        warehouses = list(
            db.execute(
                select(Warehouse.id, Warehouse.external_id)
                .where(Warehouse.missing_since.is_(None), Warehouse.source_system == "erply")
                .order_by(Warehouse.external_id)
            )
        )
        known = {
            external: internal
            for internal, external in db.execute(
                select(Product.id, Product.external_id).where(
                    Product.missing_since.is_(None), Product.source_system == "erply"
                )
            )
        }
    for warehouse_id, external in warehouses:
        answer = client.read("getProductStock", warehouseID=external, getAmountReserved=1)
        erply: dict[int, tuple[Decimal, Decimal]] = {}
        for record in complete_records(answer):
            try:
                product = a.integer(record, "productID", required=True)
                physical = a.decimal(record, "amountInStock")
                reserved = a.decimal(record, "amountReserved") or ZERO
            except a.BadValue:
                report.stock_unreadable += 1
                continue
            if product is None or physical is None:
                report.stock_unreadable += 1
                continue
            if product not in known:
                report.stock_unknown_product += 1
                continue
            erply[known[product]] = (physical, reserved)
        with factory() as db:
            here = {
                row.product_id: (row.physical, row.reserved)
                for row in db.scalars(
                    select(StockState).where(
                        StockState.warehouse_id == warehouse_id,
                        StockState.product_id.in_(list(known.values())),
                    )
                )
            }
        report.warehouses += 1
        # Every known product of the warehouse: a product Erply leaves out must have its zero.
        for product in known.values():
            if product in here:
                continue
            if product in erply:
                report.stock_missing_here += 1
            else:
                report.stock_zero_missing_here += 1
            report.stock_pairs += 1
        for product, (physical, reserved) in here.items():
            expected = erply.get(product, (ZERO, ZERO))
            report.stock_pairs += 1
            physical_ok = physical == expected[0]
            reserved_ok = reserved == expected[1]
            report.physical_differs += not physical_ok
            report.reserved_differs += not reserved_ok
            report.stock_equal += physical_ok and reserved_ok


def _pages(client: ErplyClient, parameters: Mapping[str, Any]) -> Iterator[list[dict[str, Any]]]:
    """Every page of a paged reading; a page that is not a list of records is E3013."""
    for page in range(1, MAX_PAGES + 1):
        answer = client.read(
            "getPurchaseDocuments", recordsOnPage=PAGE, pageNo=page, **dict(parameters)
        )
        records = check_page(answer)
        if records:
            yield records
        if len(records) < PAGE:
            return
    raise AppError(ErplyError.INCOMPLETE_ANSWER)


def _check_orders(
    factory: sessionmaker[Session],
    client: ErplyClient,
    report: Report,
    purchases_since: int | None,
) -> None:
    erply: dict[tuple[int, int], dict[str, Any]] = {}
    for records in _pages(
        client,
        {"type": "PRCORDER", "status": OPEN_ORDER_STATUSES, "getRowsForAllInvoices": 1},
    ):
        for document in records:
            try:
                document_id = a.integer(document, "id", required=True)
                rows = [r for r in document.get("rows") or [] if isinstance(r, Mapping)]
                for row in rows:
                    stable = a.integer(row, "stableRowID", required=True)
                    assert document_id is not None and stable is not None
                    erply[(document_id, stable)] = purchase_values(document, row)
            except a.BadValue:
                report.order_unreadable += 1
    with factory() as db:
        here = {
            (line.document_id, line.stable_row_id): line
            for line in db.scalars(
                select(PurchaseLine).where(
                    PurchaseLine.doc_type == "PRCORDER",
                    PurchaseLine.status.in_(OPEN_ORDER_STATUSES.split(",")),
                    PurchaseLine.removed_at.is_(None),
                )
            )
        }
    report.order_rows = len(erply.keys() | here.keys())
    report.order_only_here = sum(1 for key in here if key not in erply)
    for key, values in erply.items():
        changed = values.get("erply_changed_at")
        # Explained only by a change Erply made after the last run, with both times known.
        unknown = purchases_since is None or changed is None
        changed_after = (
            purchases_since is not None and changed is not None and changed > purchases_since
        )
        line = here.get(key)
        if line is None:
            report.order_only_erply += 1
        else:
            differing = [name for name in ORDER_FIELDS if getattr(line, name) != values.get(name)]
            if not differing:
                report.order_equal += 1
                continue
            report.order_rows_differing += 1
            report.order_differs.update(differing)
        report.order_changed_after_sync += changed_after
        report.order_change_time_unknown += unknown


def _minutes_since(moment: datetime | None) -> str:
    if moment is None:
        return "never"
    return str(int((utc_now() - moment).total_seconds() // 60))


def lines(report: Report) -> list[str]:
    """The printed report: counts only."""
    differs = ", ".join(f"{name} {count}" for name, count in sorted(report.order_differs.items()))
    return [
        f"Minutes since the last successful stock run: {_minutes_since(report.stock_synced_at)}; "
        f"purchases run: {_minutes_since(report.purchases_synced_at)}",
        f"Stock: warehouses {report.warehouses}; product x warehouse pairs {report.stock_pairs}; "
        f"equal {report.stock_equal}; physical differs {report.physical_differs}; "
        f"reserved differs {report.reserved_differs}; named by Erply but not here "
        f"{report.stock_missing_here}; zero (left out by Erply) but not here "
        f"{report.stock_zero_missing_here}; unknown products {report.stock_unknown_product}; "
        f"unreadable rows {report.stock_unreadable}",
        f"Open order rows: {report.order_rows}; equal {report.order_equal}; differing "
        f"{report.order_rows_differing} ({differs or 'no field'}); only in Erply "
        f"{report.order_only_erply}; only here {report.order_only_here}; of the differing and "
        f"Erply-only, changed in Erply after the last purchases run "
        f"{report.order_changed_after_sync}; time of change unknown "
        f"{report.order_change_time_unknown}; unreadable documents {report.order_unreadable}",
        f"E06 stock: {'match' if report.stock_matches else 'DIFFERENCES'}; "
        f"open orders: {'match' if report.orders_match else 'DIFFERENCES'}",
    ]


def main(
    rest: list[str],
    run: Callable[[], Report],
    out: Callable[[str], None] = print,
) -> int:
    argparse.ArgumentParser(
        prog="python -m app.cli erply-sample-check",
        description="Compare stock, reserve and open order rows with Erply; prints counts only.",
    ).parse_args(rest)
    report = run()
    for line in lines(report):
        out(line)
    return 0 if report.stock_matches and report.orders_match else 1
