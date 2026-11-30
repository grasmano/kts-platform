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
from app.core.types import utc_now
from app.integrations.erply import allowlist as a
from app.integrations.erply.models import StockHistory, StockState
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
) -> dict[int, tuple[Decimal, Decimal]]:
    """Product id -> (physical, reserved) from one warehouse's answer; bad records journalled."""
    found: dict[int, tuple[Decimal, Decimal]] = {}
    for record in records:
        key = str(record.get("productID"))
        try:
            external = a.integer(record, "productID", required=True)
            physical = a.decimal(record, "amountInStock") or ZERO
            reserved = a.decimal(record, "amountReserved") or ZERO
        except a.BadValue as exc:
            state.record_error(db, key, f"bad:{exc.field}")
            continue
        assert external is not None
        product_id = known.get(external)
        if product_id is None:
            state.record_error(db, key, "unknown_product")
            continue
        found[product_id] = (physical, reserved)
    return found


def sync_stock(state: RunState) -> None:
    done: list[int] = list(state.cursor.get("stock:done", []))
    for warehouse_id, external in _warehouses(state):
        if warehouse_id in done:
            continue
        state.set_step(f"getProductStock:{external}")
        answer = state.client.read("getProductStock", warehouseID=external, getAmountReserved=1)
        state.note_request_time(answer)
        records = [r for r in answer.get("records") or [] if isinstance(r, dict)]
        with session_scope(state.factory) as db:
            known = _products(db)
            found = _read_answer(state, db, records, known)
            # Every known product: what Erply said, or a restored zero.
            wanted = {
                product_id: (*found[product_id], False)
                if product_id in found
                else (ZERO, ZERO, True)
                for product_id in known.values()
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
        update(StockState).where(StockState.warehouse_id == warehouse_id).values(checked_at=now)
    )
    state.count("changed", len(changed))
    state.count("checked", len(wanted))
    state.count("restored_zero", sum(1 for v in wanted.values() if v[2]))
