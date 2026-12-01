"""Catalogue data sets: warehouses, brands, product groups and categories, suppliers, products
(ERP-02, CAT-02, D-65).

Each record is kept in the raw layer (allowed fields only) and upserted into the catalogue by
``(source_system, external_id)``. A full run marks what Erply no longer returns with
``missing_since`` (rows are never deleted); a record seen again loses the mark. Products also
come incrementally (``changedSince``) with deletions from ``getUserOperationsLog``; archived
products are read separately (``active=0``), as the API returns them only on request.
"""

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.catalog.models import (
    ERPLY,
    Brand,
    Product,
    ProductCategory,
    ProductGroup,
    Supplier,
    Warehouse,
)
from app.core.db import session_scope
from app.core.types import utc_now
from app.integrations.erply import allowlist as a
from app.integrations.erply.sync.engine import RunState, handle

PRODUCT_PAGE = 1000  # getProducts: at most 1000 a page (200 only with getStockInfo)
DOCUMENT_PAGE = 100  # other paged requests: at most 100
LOG_PAGE = 100


def _upsert(db: Session, model: Any, values: Mapping[str, Any]) -> None:
    statement = pg_insert(model).values(**values)
    db.execute(
        statement.on_conflict_do_update(
            index_elements=[model.source_system, model.external_id],
            set_={
                k: statement.excluded[k]
                for k in values
                if k not in {"source_system", "external_id"}
            }
            | {"missing_since": None},
        )
    )


def _missing(state: RunState, db: Session, dataset: str, model: Any, seen: Iterable[int]) -> int:
    """Conclude that what Erply no longer returns is missing - when the run succeeds, and only
    if no record of the reading had an unreadable id: it may be any of the stored ones
    (review WP4). Returns 0: the count comes when the conclusion is applied."""
    if state.cursor.pop(f"{dataset}:unknown", False) or state.ids_unknown:
        state.count("missing_not_concluded")
        return 0
    state.defer(db, "catalog_missing", dataset, sorted(set(seen)))
    return 0


def _mark_missing(db: Session, model: Any, seen: Iterable[int], now: datetime) -> int:
    result = db.execute(
        update(model)
        .where(
            model.source_system == ERPLY,
            model.external_id.not_in(list(seen)),
            model.missing_since.is_(None),
        )
        .values(missing_since=now)
    )
    return int(getattr(result, "rowcount", 0) or 0)


def _simple(
    state: RunState,
    dataset: str,
    model: Any,
    records: list[dict[str, Any]],
    key: str,
    values: Any,
) -> list[int]:
    """Upsert a page of reference records; the external ids present in the answer. A record
    with a bad field is still present: it keeps its previous state and is never marked missing
    (review WP4)."""
    seen: list[int] = []
    with session_scope(state.factory) as db:
        for record in records:
            raw_key = str(record.get(key))
            try:
                present = a.integer(record, key, required=True)
            except a.BadValue:
                present = None
            if present is not None:
                seen.append(present)
            else:
                # Its product may be any stored one: no "missing" is concluded (review WP4).
                state.cursor[f"{dataset}:unknown"] = True

            def apply(record: dict[str, Any] = record) -> None:
                external = a.integer(record, key, required=True)
                assert external is not None
                state.keep_raw(db, dataset, str(external), record)
                _upsert(
                    db,
                    model,
                    {
                        "source_system": ERPLY,
                        "external_id": external,
                        "synced_at": utc_now(),
                        **values(record),
                    },
                )
                state.count("records")

            handle(state, db, raw_key, apply)
        state.save(db)
    return seen


def sync_warehouses(state: RunState) -> None:
    state.set_step("getWarehouses")
    answer = state.client.read("getWarehouses")
    state.note_request_time(answer)
    records = [r for r in answer.get("records") or [] if isinstance(r, dict)]
    seen = _simple(
        state,
        "warehouses",
        Warehouse,
        records,
        "warehouseID",
        lambda r: {"name": a.text(r, "name", 256) or "?", "code": a.text(r, "code", 64)},
    )
    with session_scope(state.factory) as db:
        state.count("missing", _missing(state, db, "warehouses", Warehouse, seen))
        state.save(db)


def _paged_reference(
    state: RunState,
    request: str,
    dataset: str,
    model: Any,
    key: str,
    values: Any,
    parameters: Mapping[str, Any] | None = None,
    keep: Any = None,
) -> None:
    state.set_step(request)
    # The ids present are collected anew by every reading of the step (it reads from page 1);
    # nothing of a failed reading counts (review WP4).
    seen: list[int] = []
    state.cursor.pop(f"{dataset}:unknown", None)
    for records in state.pages(request, parameters or {}, DOCUMENT_PAGE, key):
        chosen = [r for r in records if keep is None or keep(r)]
        state.count("skipped", len(records) - len(chosen))
        seen.extend(_simple(state, dataset, model, chosen, key, values))
    with session_scope(state.factory) as db:
        state.count("missing", _missing(state, db, dataset, model, seen))
        state.save(db)


def sync_brands(state: RunState) -> None:
    _paged_reference(
        state,
        "getBrands",
        "brands",
        Brand,
        "brandID",
        lambda r: {"name": a.text(r, "name", 256) or "?"},
    )


def _flatten_groups(records: Iterable[Any], parent: int | None = None) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        item = dict(record)
        if parent is not None and not item.get("parentGroupID"):
            item["parentGroupID"] = parent
        flat.append(item)
        children = record.get("subGroups")
        if isinstance(children, list):
            flat.extend(_flatten_groups(children, a.integer(record, "productGroupID")))
    return flat


def sync_product_groups(state: RunState) -> None:
    state.set_step("getProductGroups")
    answer = state.client.read("getProductGroups")
    state.note_request_time(answer)
    records = _flatten_groups(answer.get("records") or [])
    seen = _simple(
        state,
        "product_groups",
        ProductGroup,
        records,
        "productGroupID",
        lambda r: {
            "name": a.text(r, "name", 256) or "?",
            "parent_external_id": a.integer(r, "parentGroupID"),
        },
    )
    with session_scope(state.factory) as db:
        state.count("missing", _missing(state, db, "product_groups", ProductGroup, seen))
        state.save(db)


def sync_product_categories(state: RunState) -> None:
    _paged_reference(
        state,
        "getProductCategories",
        "product_categories",
        ProductCategory,
        "productCategoryID",
        lambda r: {
            "name": a.text(r, "productCategoryName", 256) or "?",
            "parent_external_id": a.integer(r, "parentCategoryID"),
        },
    )


def sync_suppliers(state: RunState) -> None:
    """Companies only: a supplier of type PERSON is a private individual (D-19)."""
    _paged_reference(
        state,
        "getSuppliers",
        "suppliers",
        Supplier,
        "supplierID",
        lambda r: {"name": a.text(r, "companyName", 256) or a.text(r, "fullName", 256) or "?"},
        parameters={"mode": "SUPPLIERS"},
        keep=lambda r: r.get("supplierType") == "COMPANY",
    )


def _product_values(record: Mapping[str, Any]) -> dict[str, Any]:
    active = record.get("active")
    packages = a.pick("products", {"productPackages": record.get("productPackages") or []})
    return {
        "name": a.text(record, "name", 256) or "?",
        "code": a.text(record, "code", 128),
        "code2": a.text(record, "code2", 128),
        "code3": a.text(record, "code3", 128),
        "brand_external_id": a.integer(record, "brandID"),
        "group_external_id": a.integer(record, "groupID"),
        "category_external_id": a.integer(record, "categoryID"),
        "supplier_external_id": a.integer(record, "supplierID"),
        "manufacturer_name": a.text(record, "manufacturerName", 256),
        "status": a.text(record, "status", 32),
        "active": str(active) not in {"0", "False", "false"},
        "product_type": a.text(record, "type", 32),
        "unit_name": a.text(record, "unitName", 32),
        "net_weight": a.decimal(record, "netWeight"),
        "gross_weight": a.decimal(record, "grossWeight"),
        "length": a.decimal(record, "length"),
        "width": a.decimal(record, "width"),
        "height": a.decimal(record, "height"),
        "volume": a.decimal(record, "volume"),
        "purchase_price": a.decimal(record, "purchasePrice"),
        "reorder_multiple": a.decimal(record, "reorderMultiple"),
        "packages": packages.get("productPackages") or None,
        "erply_changed_at": a.integer(record, "lastModified"),
    }


def sync_products(state: RunState) -> None:
    # Both passes are read in full by every reading of the step: the ids present come from this
    # reading only (review WP4).
    seen: list[int] = []
    state.cursor.pop("products:unknown", None)
    since = state.since if state.mode == "incremental" else None
    # Two passes: the default set, then archived products (only with active=0).
    for label, extra in (("current", {}), ("archived", {"active": 0})):
        state.set_step(f"getProducts:{label}")
        parameters: dict[str, Any] = {"getPackageInfo": 1, **extra}
        if since is not None:
            parameters["changedSince"] = since
        for records in state.pages("getProducts", parameters, PRODUCT_PAGE, "productID"):
            seen.extend(_simple(state, "products", Product, records, "productID", _product_values))
    with session_scope(state.factory) as db:
        if state.mode == "full":
            state.count("missing", _missing(state, db, "products", Product, seen))
        state.save(db)
    if since is not None:
        mark_deleted(state, "products", Product, since)


def mark_deleted(state: RunState, table: str, model: Any, since: int) -> None:
    """Items Erply reports deleted since the last run get ``missing_since`` (data-syncing)."""
    state.set_step(f"getUserOperationsLog:{table}")
    for records in state.pages(
        "getUserOperationsLog", {"tableName": table, "addedFrom": since}, LOG_PAGE, "logID"
    ):
        ids: list[int] = []
        for r in records:
            try:
                item = a.integer(r, "itemID")
            except a.BadValue:
                continue
            if item is not None:
                ids.append(item)
        with session_scope(state.factory) as db:
            if ids:
                # Applied only when the run succeeds (review WP4).
                state.defer(db, "catalog_deleted", table, ids)
            state.save(db)


def sync_catalog(state: RunState) -> None:
    """The whole catalogue in one run, reference data first (products refer to it)."""
    for name, step in (
        ("warehouses", sync_warehouses),
        ("brands", sync_brands),
        ("product_groups", sync_product_groups),
        ("product_categories", sync_product_categories),
        ("suppliers", sync_suppliers),
        ("products", sync_products),
    ):
        if state.cursor.get(f"done:{name}"):
            continue
        # A conclusion of the step names it: if it is dropped with a failed run, the resumed
        # run reads the step again (review WP4).
        state.units = (f"flag:done:{name}",)
        step(state)
        state.cursor[f"done:{name}"] = True
        with session_scope(state.factory) as db:
            state.save(db)
