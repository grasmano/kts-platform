"""Sales and purchase documents with their rows (ERP-04, ERP-05, D-18, D-19, D-28).

- **Sales** (``getSalesDocuments``, rows with ``getRowsForAllInvoices=1``): a full run loads month
  by month (``dateFrom``/``dateTo``), 24 months back by default (D-28) or ``window_days`` for the
  nightly reconciliation; an incremental run asks for ``changedSince``. Every row is kept by
  ``(document, stableRowID)``; a row that left its document is marked ``removed_at``, as are the
  rows of documents Erply reports deleted (``getUserOperationsLog``). The customer is kept only
  as an id (D-19). Reservation fields and the links to other documents are kept for D-18: which
  types reserve and how a reservation turns into a shipment is Q-04 — nothing is decided here.
- **Purchases** (``getPurchaseDocuments``): orders and the documents that receive, invoice or
  return them, by type, the same way. The open quantity of an order is Q-05 and is computed
  later; here are the rows as Erply gives them, with the row's delivery date (ETA, Q-06).
"""

from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import BigInteger, cast, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.db import session_scope
from app.core.types import utc_now
from app.integrations.erply import allowlist as a
from app.integrations.erply.models import PendingChange, PurchaseLine, SalesLine
from app.integrations.erply.sync.engine import RunState, complete_records, handle, page_dicts

PAGE: Final = 100
DEFAULT_MONTHS: Final = 24
PURCHASE_TYPES: Final = ("PRCORDER", "PRCWAYBILL", "PRCINVOICE", "PRCINVOICEONLY", "PRCRETURN")


def _date(record: Mapping[str, Any], field: str) -> date | None:
    value = record.get(field)
    if value in (None, "", "0000-00-00"):
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        raise a.BadValue(field) from None


def _ids(value: Any) -> list[int]:
    return a.link_ids(value)


def months(today: date, count: int) -> list[tuple[date, date]]:
    """Calendar months from ``count`` months back to the current one, oldest first."""
    first = today.replace(day=1)
    ranges: list[tuple[date, date]] = []
    for back in range(count, -1, -1):
        year, month = divmod(first.year * 12 + first.month - 1 - back, 12)
        start = date(year, month + 1, 1)
        end = (date(year + (month + 1) // 12, (month + 1) % 12 + 1, 1)) - timedelta(days=1)
        ranges.append((start, min(end, today)))
    return ranges


def _store_document(
    state: RunState,
    db: Session,
    model: Any,
    dataset: str,
    document: Mapping[str, Any],
    values: Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]],
) -> None:
    document_id = a.integer(document, "id", required=True)
    assert document_id is not None
    seen: list[int] = []
    for row in document.get("rows") or []:
        if not isinstance(row, Mapping):
            continue
        stable = a.integer(row, "stableRowID", required=True)
        assert stable is not None
        line = {
            "source_system": "erply",
            "document_id": document_id,
            "stable_row_id": stable,
            "synced_at": utc_now(),
            "removed_at": None,
            **values(document, row),
        }
        statement = pg_insert(model).values(**line)
        db.execute(
            statement.on_conflict_do_update(
                index_elements=[model.source_system, model.document_id, model.stable_row_id],
                set_={
                    k: statement.excluded[k]
                    for k in line
                    if k not in {"source_system", "document_id", "stable_row_id"}
                },
            )
        )
        seen.append(stable)
        state.count("rows")
    # Rows edited away from the document: concluded only when the run succeeds, from the
    # document's latest reading in the run (review WP4). Only if there are such rows at all.
    left = db.scalar(
        select(model.id)
        .where(
            model.source_system == "erply",
            model.document_id == document_id,
            model.stable_row_id.not_in(seen),
            model.removed_at.is_(None),
        )
        .limit(1)
    )
    # A document read again in the same run: its latest reading must replace an earlier one
    # (a row may come back), so it is recorded whenever an earlier one is pending.
    earlier = db.scalar(
        select(PendingChange.id)
        .where(
            PendingChange.sync_run_id == state.run_id,
            PendingChange.kind == "document_rows",
            cast(PendingChange.ids[0].astext, BigInteger) == document_id,
        )
        .limit(1)
    )
    if left is not None or earlier is not None:
        state.defer(db, "document_rows", _target(model), [document_id, *seen])
    state.keep_raw(db, dataset, str(document_id), document)
    state.count("documents")


def _common(document: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    confirmed = document.get("confirmed")
    return {
        "doc_type": a.text(document, "type", 32) or "?",
        "doc_number": a.text(document, "number", 64),
        "doc_date": _date(document, "date"),
        "warehouse_external_id": a.integer(document, "warehouseID"),
        "product_external_id": a.integer(row, "productID"),
        "amount": a.decimal(row, "amount") or Decimal(0),
        "confirmed": None if confirmed is None else str(confirmed) in {"1", "True", "true"},
        "base_documents": _ids(document.get("baseDocuments")),
        "erply_changed_at": a.integer(document, "lastModified"),
    }


def _sales_values(document: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    reserve = document.get("reserveGoods")
    return {
        **_common(document, row),
        "shipping_date": _date(document, "shippingDate"),
        "client_external_id": a.integer(document, "clientID"),
        "invoice_state": a.text(document, "invoiceState", 32),
        "reserve_goods": str(reserve) in {"1", "True", "true"},
        "reserve_until": _date(document, "reserveGoodsUntilDate"),
        "follow_up_documents": _ids(document.get("followUpDocuments")),
    }


def _purchase_values(document: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    values = _common(document, row)
    values["base_documents"] = sorted(
        set(_ids(document.get("baseDocuments")) + _ids(document.get("baseToDocuments")))
    )
    return {
        **values,
        "status": a.text(document, "status", 32),
        "supplier_external_id": a.integer(document, "supplierID"),
        "delivery_date": _date(row, "deliveryDate") or _date(document, "deliveryDate"),
        "unit_cost": a.decimal(row, "price"),
    }


def _windows(state: RunState, key: str) -> list[dict[str, Any]]:
    """Request parameters of each window of the run, fixed when the run first computes them: a
    resumed run continues the same windows, whatever the date is now (review WP4)."""
    kept = state.cursor.get(f"{key}:windows")
    if isinstance(kept, list):
        return [dict(item) for item in kept]
    windows: list[dict[str, Any]]
    if state.mode == "incremental" and state.since is not None:
        windows = [{"changedSince": state.since}]
    else:
        # One reference day for every window of the run, fixed when the first window is
        # computed: a document type started only after a resume gets the same windows as the
        # others (review WP4).
        today = date.fromisoformat(
            str(state.cursor.setdefault("run:today", utc_now().date().isoformat()))
        )
        days = state.options.get("window_days")
        if isinstance(days, int) and days > 0:
            windows = [
                {
                    "dateFrom": (today - timedelta(days=days)).isoformat(),
                    "dateTo": today.isoformat(),
                }
            ]
            # The deletion log of the reconciliation starts where its window starts, also for a
            # run resumed on a later day (review WP4).
            state.cursor.setdefault("reconcile:from", windows[0]["dateFrom"])
        else:
            count = state.options.get("months", DEFAULT_MONTHS)
            windows = [
                {"dateFrom": start.isoformat(), "dateTo": end.isoformat()}
                for start, end in months(today, count if isinstance(count, int) else DEFAULT_MONTHS)
            ]
    state.cursor[f"{key}:windows"] = windows
    # Kept in the database before the first request of a window: a resumed run reads the same
    # windows from the same reference day even if nothing was stored yet (review WP4).
    with session_scope(state.factory) as db:
        state.save(db)
    return windows


def _store_page(
    state: RunState,
    model: Any,
    dataset: str,
    records: list[dict[str, Any]],
    values: Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]],
) -> None:
    """One page of documents in one transaction."""
    with session_scope(state.factory) as db:
        for document in records:

            def apply(document: dict[str, Any] = document) -> None:
                _store_document(state, db, model, dataset, document, values)

            handle(state, db, str(document.get("id")), apply)
        state.save(db)


def _target(model: Any) -> str:
    return "sales" if model is SalesLine else "purchases"


def _safe_id(record: Mapping[str, Any]) -> int | None:
    """The document id, or None when it cannot be read (that record is journalled by
    ``handle``; the rest of the page goes on, ERP-09)."""
    try:
        return a.integer(record, "id", required=True)
    except a.BadValue:
        return None


def _sync(
    state: RunState,
    request: str,
    dataset: str,
    model: Any,
    base: Mapping[str, Any],
    values: Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]],
    doc_type: str | None = None,
    units: tuple[str, ...] = (),
) -> None:
    """Read the windows of the run and store what they return. A window never concludes that a
    document it did not return was deleted: deletions come from Erply's deletion log
    (``_removed``), as the API documents it (review WP4)."""
    key = f"{request}:{doc_type or 'all'}"
    windows = _windows(state, key)
    start = int(state.cursor.get(f"{key}:window", 0))
    for index in range(start, len(windows)):
        window = windows[index]
        state.set_step(f"{request}:{doc_type or 'all'}:{index}")
        # A conclusion drawn here (rows that left a document) names the window and the item.
        state.units = (*units, f"window:{key}:{index}")
        for records in state.pages(request, {**base, **window}, PAGE, "id"):
            _store_page(state, model, dataset, records, values)
        state.cursor[f"{key}:window"] = index + 1
        with session_scope(state.factory) as db:
            state.save(db)
    # The windows and their progress stay in the cursor until the run succeeds (a successful
    # run clears its cursor): a resumed run reads exactly these windows again where needed.


def _removed(state: RunState, target: str, table: str, since: int) -> None:
    state.set_step(f"getUserOperationsLog:{table}")
    for records in state.pages(
        "getUserOperationsLog", {"tableName": table, "addedFrom": since}, PAGE, "logID"
    ):
        ids = [i for r in records if (i := _log_item(r)) is not None]
        with session_scope(state.factory) as db:
            if ids:
                # Applied only when the run succeeds (review WP4).
                state.defer(db, "remove_documents", target, ids)
            state.save(db)


def _log_item(record: Mapping[str, Any]) -> int | None:
    try:
        return a.integer(record, "itemID")
    except a.BadValue:
        return None


def _removed_for_run(state: RunState, target: str, table: str) -> None:
    """Deletions of the run's period from Erply's log: since the last mark for an incremental
    run, from the window's start for a reconciliation. A full first load needs none. The lower
    bound is fixed when the run first computes it, so a resumed run reads the same period; the
    step is always read in the run that succeeds, as its conclusions are not carried over."""
    key = f"removed:{target}:from"
    # The log is read in every run (never skipped on resume): it names no resumable progress.
    state.units = ()
    since = state.cursor.get(key)
    if not isinstance(since, int):
        since = None
        if state.mode == "incremental" and state.since is not None:
            since = state.since
        days = state.options.get("window_days")
        if isinstance(days, int) and days > 0:
            start = state.cursor.get("reconcile:from")
            since = (
                int(datetime.fromisoformat(str(start)).replace(tzinfo=UTC).timestamp())
                if start
                else int((utc_now() - timedelta(days=days)).timestamp())
            )
        if since is None:
            return
        with session_scope(state.factory) as db:
            state.cursor[key] = since
            state.save(db)
    _removed(state, target, table, since)


def _open_reserving_documents(db: Session) -> list[int]:
    today = utc_now().date()
    return sorted(
        int(i)
        for i in db.scalars(
            select(SalesLine.document_id)
            .where(
                SalesLine.reserve_goods.is_(True),
                SalesLine.removed_at.is_(None),
                or_(SalesLine.invoice_state.is_(None), SalesLine.invoice_state != "CANCELLED"),
                or_(SalesLine.reserve_until.is_(None), SalesLine.reserve_until >= today),
            )
            .distinct()
        )
    )


def _reread(
    state: RunState,
    request: str,
    model: Any,
    dataset: str,
    values: Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]],
    key: str,
    wanted: Callable[[Session], list[int]],
    extra: Mapping[str, Any],
) -> None:
    """Read known documents again by id, in batches, to bring them up to date. Nothing is
    concluded from a document Erply does not return: deletions come only from Erply's deletion
    log (review WP4). The step is read again as a whole if the run is resumed."""
    if state.cursor.get(f"{key}:done"):
        return
    state.units = (f"flag:{key}:done",)
    with state.factory() as db:
        ids = wanted(db)
    for offset in range(0, len(ids), PAGE):
        batch = [int(i) for i in ids[offset : offset + PAGE]]
        answer = state.client.read(
            request, ids=",".join(str(i) for i in batch), recordsOnPage=PAGE, **dict(extra)
        )
        state.note_request_time(answer)
        _store_page(state, model, dataset, page_dicts(answer), values)
        # Stored first (bad records journalled), then judged: a contradicting answer fails the
        # run with E3013, so the step is not taken as done (review WP4).
        complete_records(answer)
    with session_scope(state.factory) as db:
        state.cursor[f"{key}:done"] = True
        state.save(db)


def _refresh_open_reserves(state: RunState) -> None:
    """Every run reads the open reserving documents again by id, whatever their date: an
    unchanged reservation older than the windows is checked too (ARCHITECTURE §6, D-18)."""
    state.set_step("getSalesDocuments:open_reserves")
    _reread(
        state,
        "getSalesDocuments",
        SalesLine,
        "sales_documents",
        _sales_values,
        "reserves",
        _open_reserving_documents,
        {"getRowsForAllInvoices": 1},
    )


def _unfulfilled(state: RunState) -> None:
    """A full run also reads every unfulfilled document, whatever its date: an open
    reservation older than the first load is found too (review WP4). Which documents reserve
    is Q-04; unfulfilled documents are the documented filter that covers open orders."""
    if state.mode != "full" or state.cursor.get("unfulfilled:done"):
        return
    state.set_step("getSalesDocuments:unfulfilled")
    state.units = ("flag:unfulfilled:done",)
    for records in state.pages(
        "getSalesDocuments",
        {"getUnfulfilledDocuments": 1, "getRowsForAllInvoices": 1},
        PAGE,
        "id",
    ):
        _store_page(state, SalesLine, "sales_documents", records, _sales_values)
    state.cursor["unfulfilled:done"] = True


def sync_sales(state: RunState) -> None:
    # Open reservations first: a document whose date moved out of the window is updated before
    # the window looks for documents Erply no longer returns in it.
    _unfulfilled(state)
    _refresh_open_reserves(state)
    _sync(
        state,
        "getSalesDocuments",
        "sales_documents",
        SalesLine,
        {"getRowsForAllInvoices": 1},
        _sales_values,
    )
    _removed_for_run(state, "sales", "salesDocuments")
    with session_scope(state.factory) as db:
        for key in ("reserves:done", "unfulfilled:done", "removed:sales:from"):
            state.cursor.pop(key, None)
        state.save(db)


OPEN_ORDER_STATUSES: Final = "PENDING,PARTIALLY_RECEIVED,READY"


def _open_orders(db: Session) -> list[int]:
    return sorted(
        int(i)
        for i in db.scalars(
            select(PurchaseLine.document_id)
            .where(
                PurchaseLine.doc_type == "PRCORDER",
                PurchaseLine.status.in_(OPEN_ORDER_STATUSES.split(",")),
                PurchaseLine.removed_at.is_(None),
            )
            .distinct()
        )
    )


def sync_purchases(state: RunState) -> None:
    done: list[str] = list(state.cursor.get("purchases:types", []))
    for kind in PURCHASE_TYPES:
        if kind in done:
            continue
        _sync(
            state,
            "getPurchaseDocuments",
            "purchase_documents",
            PurchaseLine,
            {"type": kind, "getRowsForAllInvoices": 1},
            _purchase_values,
            doc_type=kind,
            units=(f"list:purchases:types:{kind}",),
        )
        done.append(kind)
        state.cursor["purchases:types"] = done
    if state.mode == "full" and not state.cursor.get("purchases:open_done"):
        # The nightly run checks every open order, whatever its date (ARCHITECTURE §6).
        state.set_step("getPurchaseDocuments:open_orders")
        state.units = ("flag:purchases:open_done", "flag:dropped:done")
        # The step reads from page 1: only the ids of this reading count (review WP4).
        state.cursor["open:seen"] = []
        for records in state.pages(
            "getPurchaseDocuments",
            {"type": "PRCORDER", "status": OPEN_ORDER_STATUSES, "getRowsForAllInvoices": 1},
            PAGE,
            "id",
        ):
            _store_page(state, PurchaseLine, "purchase_documents", records, _purchase_values)
            with session_scope(state.factory) as db:
                seen = set(state.cursor.get("open:seen", []))
                seen.update(i for r in records if (i := _safe_id(r)) is not None)
                state.cursor["open:seen"] = sorted(seen)
                state.save(db)
        state.cursor["purchases:open_done"] = True
    if state.mode == "full":
        # Orders still open here but not in Erply's open selection changed status there (for
        # example, received): their current state is read by id (review WP4, E06).
        seen = {int(i) for i in state.cursor.get("open:seen", [])}

        def dropped(db: Session) -> list[int]:
            return sorted(i for i in _open_orders(db) if i not in seen)

        state.set_step("getPurchaseDocuments:dropped_orders")
        _reread(
            state,
            "getPurchaseDocuments",
            PurchaseLine,
            "purchase_documents",
            _purchase_values,
            "dropped",
            dropped,
            {"getRowsForAllInvoices": 1},
        )
    _removed_for_run(state, "purchases", "purchaseDocuments")
    with session_scope(state.factory) as db:
        for key in (
            "purchases:types",
            "purchases:open_done",
            "open:seen",
            "dropped:done",
            "removed:purchases:from",
        ):
            state.cursor.pop(key, None)
        state.save(db)


def reserve_mismatches(db: Session) -> list[tuple[int, int, Any, Any]]:
    """E12, D-18: per product x warehouse, the sum of open reserving sales rows against the
    reserve in the stock answer. A row counts while its document reserves goods
    (``reserveGoods``), is not cancelled, the reservation has not expired and the row is not
    removed. Which document types truly reserve is Q-04: the rule is an assumption (D-49).
    Returns (product external id, warehouse external id, rows sum, stock reserve)."""
    from sqlalchemy import func, or_

    from app.catalog.models import Product, Warehouse
    from app.integrations.erply.models import StockState

    today = utc_now().date()
    rows = (
        select(
            SalesLine.product_external_id.label("product"),
            SalesLine.warehouse_external_id.label("warehouse"),
            func.sum(SalesLine.amount).label("reserved"),
        )
        .where(
            SalesLine.reserve_goods.is_(True),
            SalesLine.removed_at.is_(None),
            or_(SalesLine.invoice_state.is_(None), SalesLine.invoice_state != "CANCELLED"),
            or_(SalesLine.reserve_until.is_(None), SalesLine.reserve_until >= today),
        )
        .group_by(SalesLine.product_external_id, SalesLine.warehouse_external_id)
        .subquery()
    )
    stock = (
        select(
            Product.external_id.label("product"),
            Warehouse.external_id.label("warehouse"),
            StockState.reserved.label("reserved"),
        )
        .join(Product, Product.id == StockState.product_id)
        .join(Warehouse, Warehouse.id == StockState.warehouse_id)
        .subquery()
    )
    joined = select(
        func.coalesce(rows.c.product, stock.c.product),
        func.coalesce(rows.c.warehouse, stock.c.warehouse),
        func.coalesce(rows.c.reserved, 0),
        func.coalesce(stock.c.reserved, 0),
    ).select_from(
        rows.join(
            stock,
            (rows.c.product == stock.c.product) & (rows.c.warehouse == stock.c.warehouse),
            full=True,
        )
    )
    return [
        (int(p), int(w), r, s)
        for p, w, r, s in db.execute(joined)
        if p is not None and w is not None and r != s
    ]


def reserve_problems(db: Session) -> list[list[str]]:
    """E12 on the Integrations page: product, warehouse (Erply ids), rows sum, stock reserve."""
    return [
        [str(product), str(warehouse), str(rows), str(stock)]
        for product, warehouse, rows, stock in sorted(reserve_mismatches(db))
    ]
