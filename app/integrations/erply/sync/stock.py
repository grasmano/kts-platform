"""Stock and reservations by warehouse (ERP-03, D-53, D-16, ARCHITECTURE §5.1, §6).

For every warehouse of the catalogue (not missing): ``getProductStock`` with
``getAmountReserved=1``. The answer is not paged. ``amountInStock`` includes the reserved
quantity; available = physical - reserved (D-16 decides which one planning uses).

- **Zero stock** (ERP-03): Erply leaves products with zero stock out of the answer. Every product
  of the catalogue that the answer of a warehouse does not name gets zero there, marked
  ``reconstructed_zero``. Only after that warehouse's request succeeded: a failed request
  substitutes nothing, the run fails and the previous state stays (shown as stale).
- **History by change** (D-53): a new ``stock_history`` row only when a value changed; a run
  without changes moves ``checked_at`` and still counts as a successful run.
- A product the catalogue does not know is a record error (``unknown_product``); the catalogue
  run brings it.
"""

from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.catalog.models import Product, Warehouse
from app.core.db import session_scope
from app.core.errors import AppError
from app.core.types import utc_now
from app.integrations.erply import allowlist as a
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import DatasetFreshness, StockHistory, StockState
from app.integrations.erply.sync.engine import RunState

ZERO = Decimal(0)


def _warehouses(state: RunState) -> list[tuple[int, int]]:
    with state.factory() as db:
        return [
            (row.id, row.external_id)
            for row in db.scalars(
                select(Warehouse)
                .where(Warehouse.missing_since.is_(None))
                .order_by(Warehouse.external_id)
            )
        ]


def _products(db: Session) -> dict[int, int]:
    """External product id -> internal id, for products Erply still has."""
    return {
        external: internal
        for internal, external in db.execute(
            select(Product.id, Product.external_id).where(Product.missing_since.is_(None))
        )
    }


def _read_answer(
    state: RunState, db: Session, records: list[dict[str, Any]], known: dict[int, int]
) -> tuple[dict[int, tuple[Decimal, Decimal]], set[int]]:
    """Product id -> (physical, reserved) from one warehouse's answer, and the products named
    with a bad value: those keep their previous state, never a restored zero (review WP4)."""
    found: dict[int, tuple[Decimal, Decimal]] = {}
    bad: set[int] = set()
    for record in records:
        key = str(record.get("productID"))
        try:
            external = a.integer(record, "productID", required=True)
        except a.BadValue as exc:
            state.record_error(db, key, f"bad:{exc.field}")
            continue
        assert external is not None
        product_id = known.get(external)
        if product_id is None:
            state.record_error(db, key, "unknown_product")
            continue
        try:
            # A named product must carry its quantity: a missing one is a bad row that keeps the
            # previous state, never a zero (review WP4). An absent reserve is no reserve.
            physical = a.decimal(record, "amountInStock")
            if physical is None:
                raise a.BadValue("amountInStock")
            reserved = a.decimal(record, "amountReserved") or ZERO
        except a.BadValue as exc:
            state.record_error(db, key, f"bad:{exc.field}")
            bad.add(product_id)
            continue
        found[product_id] = (physical, reserved)
    return found, bad


def _records(answer: dict[str, Any]) -> list[dict[str, Any]]:
    """The records of a complete answer, or E3013. Zeros may be restored only from a complete
    answer: a list of records (an empty list is an empty warehouse; a missing or other value is
    not), every element a record, no file link instead of records and, when Erply states a
    total, exactly that many (review WP4, ERP-03)."""
    records = answer.get("records")
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise AppError(ErplyError.INCOMPLETE_ANSWER)
    if any("reportLink" in record for record in records):
        raise AppError(ErplyError.INCOMPLETE_ANSWER)
    total = answer["status"].get("recordsTotal")
    if total is not None:
        try:
            stated = int(str(total))
        except ValueError:
            raise AppError(ErplyError.INCOMPLETE_ANSWER) from None
        if stated != len(records):
            raise AppError(ErplyError.INCOMPLETE_ANSWER)
    return records


def sync_stock(state: RunState) -> None:
    done: list[int] = list(state.cursor.get("stock:done", []))
    warehouses = _warehouses(state)
    with state.factory() as db:
        catalog = db.get(DatasetFreshness, "catalog")
        has_products = db.scalar(select(Product.id).where(Product.missing_since.is_(None)).limit(1))
    # Stock is read against a catalogue loaded in full at least once: a partly written first
    # catalogue would make a stock run look complete (review WP4).
    if catalog is None or catalog.last_success_at is None or not warehouses or has_products is None:
        # Nothing to check against: a run now would look successful without reading anything.
        raise AppError(ErplyError.CATALOG_NOT_READY)
    for warehouse_id, external in warehouses:
        if warehouse_id in done:
            continue
        state.set_step(f"getProductStock:{external}")
        answer = state.client.read("getProductStock", warehouseID=external, getAmountReserved=1)
        state.note_request_time(answer)
        records = _records(answer)
        with session_scope(state.factory) as db:
            known = _products(db)
            found, bad = _read_answer(state, db, records, known)
            # Every known product: what Erply said, or a restored zero; a bad row keeps its state.
            wanted = {
                product_id: (*found[product_id], False)
                if product_id in found
                else (ZERO, ZERO, True)
                for product_id in known.values()
                if product_id not in bad
            }
            _apply(state, db, warehouse_id, wanted)
            done.append(warehouse_id)
            state.cursor["stock:done"] = done
            state.save(db)
    with session_scope(state.factory) as db:
        state.cursor.pop("stock:done", None)
        state.save(db)


def _apply(
    state: RunState,
    db: Session,
    warehouse_id: int,
    wanted: dict[int, tuple[Decimal, Decimal, bool]],
) -> None:
    now = utc_now()
    current = {
        row.product_id: row
        for row in db.scalars(select(StockState).where(StockState.warehouse_id == warehouse_id))
    }
    changed: list[int] = []
    for product_id, (physical, reserved, restored) in wanted.items():
        row = current.get(product_id)
        if row is not None and (row.physical, row.reserved, row.reconstructed_zero) == (
            physical,
            reserved,
            restored,
        ):
            continue
        changed.append(product_id)
        if row is None:
            db.add(
                StockState(
                    product_id=product_id,
                    warehouse_id=warehouse_id,
                    physical=physical,
                    reserved=reserved,
                    available=physical - reserved,
                    reconstructed_zero=restored,
                    changed_at=now,
                    checked_at=now,
                )
            )
        else:
            row.physical, row.reserved = physical, reserved
            row.available = physical - reserved
            row.reconstructed_zero = restored
            row.changed_at = now
        db.add(
            StockHistory(
                product_id=product_id,
                warehouse_id=warehouse_id,
                physical=physical,
                reserved=reserved,
                reconstructed_zero=restored,
                valid_from=now,
            )
        )
    if changed:
        db.execute(
            update(StockHistory)
            .where(
                StockHistory.warehouse_id == warehouse_id,
                StockHistory.product_id.in_(changed),
                StockHistory.valid_to.is_(None),
                StockHistory.valid_from < now,
            )
            .values(valid_to=now)
        )
    db.flush()
    db.execute(
        update(StockState)
        .where(
            StockState.warehouse_id == warehouse_id,
            StockState.product_id.in_(list(wanted)),
        )
        .values(checked_at=now)
    )
    state.count("changed", len(changed))
    state.count("checked", len(wanted))
    state.count("restored_zero", sum(1 for v in wanted.values() if v[2]))


def warehouse_freshness(db: Session) -> dict[int, Any]:
    """Warehouse external id -> when its stock was last read in full (review WP4).

    Each warehouse is written in one transaction after its whole answer was read, so every
    warehouse holds a consistent snapshot of its own. A failed run leaves some warehouses newer
    than others; readers judge freshness per warehouse and block only the affected lines (D-61),
    not the whole data set."""
    from sqlalchemy import func

    return {
        external: checked
        for external, checked in db.execute(
            select(Warehouse.external_id, func.min(StockState.checked_at))
            .join(Warehouse, Warehouse.id == StockState.warehouse_id)
            .join(Product, Product.id == StockState.product_id)
            .where(Product.missing_since.is_(None))
            .group_by(Warehouse.external_id)
        )
    }
