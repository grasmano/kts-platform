"""Planning parameters of products (WP6 slice 2; SUP-02, SUP-07, SUP-11, D-13, D-14, D-62).

- **Product** (``sku_version``): factory, MOQ and order multiple (the factory's defaults when the
  product has none, Q-24), package volume and weight (Q-27), analog with a coefficient (B13),
  lifecycle (SUP-01: a phased-out product gets no new recommendation). The purchase price and its
  currency are financial (SECURITY_BASELINE §5): saved by their own call, which the screen offers
  only with ``supply_planner.financials``; the journal records that the price changed, never the
  value. Saving the other parameters keeps the price.
- **Product in a warehouse** (``sku_warehouse_version``): sales start, minimum reserve in units or
  weeks of cover (D-14), growth in % a year, manual monthly seasonality, manual weight ``w``.
- **Product binding to factories** from a workbook (D-62): every row checked first; one bad row and
  nothing is saved.

``None`` is "no data" everywhere: nothing is substituted (SUP-02, D-11). Every change is a version
with origin class, reason and author (D-61) and queues the recalculation it touches (D-62).
"""

import io
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.files import check_xlsx_upload
from app.core.origin import Origin
from app.core.types import utc_now
from app.modules.supply_planner.models import (
    FactoryVersion,
    Sku,
    SkuVersion,
    SkuWarehouse,
    SkuWarehouseVersion,
)
from app.modules.supply_planner.services import recalc, reference
from app.modules.supply_planner.services.versioning import (
    Outcome,
    current_version,
    save_version,
)

LIFECYCLES: Final = ("active", "new", "phase_out")
RESERVE_KINDS: Final = ("units", "weeks")
MAX_IMPORT_ROWS: Final = 5000
CURRENCY_LENGTH: Final = 3

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.sku_saved": (
        "product_id",
        "factory_id",
        "moq",
        "order_multiple",
        "pack_volume_m3",
        "pack_weight_kg",
        "analog_product_id",
        "analog_coefficient",
        "lifecycle",
        "price_changed",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.sku_warehouse_saved": (
        "product_id",
        "warehouse_id",
        "sales_start",
        "reserve_kind",
        "reserve_value",
        "growth_pct",
        "seasonality",
        "blend_weight",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.sku_factories_imported": ("rows", "saved", "unchanged", "reason"),
}


class InvalidValue(ValueError):
    """A refused value; the argument names it for the message."""


@dataclass(frozen=True)
class SkuValues:
    factory_id: int | None
    moq: Decimal | None
    order_multiple: Decimal | None
    pack_volume_m3: Decimal | None
    pack_weight_kg: Decimal | None
    analog_product_id: int | None
    analog_coefficient: Decimal | None
    lifecycle: str


@dataclass(frozen=True)
class WarehouseValues:
    sales_start: date | None
    reserve_kind: str | None
    reserve_value: Decimal | None
    growth_pct: Decimal | None
    seasonality: tuple[Decimal, ...] | None  # 12 coefficients, January first
    blend_weight: Decimal | None


EMPTY = SkuValues(None, None, None, None, None, None, None, "active")


@dataclass(frozen=True)
class EffectiveOrderRule:
    """MOQ and multiple as the calculation uses them, with where each comes from."""

    moq: Decimal | None
    moq_source: str  # "product", "factory" or "none"
    multiple: Decimal | None
    multiple_source: str


def module_products(db: Session) -> list[catalog_read.ProductFacts]:
    """Products of the manufacturers in the module (SUP-01, D-65)."""
    manufacturers = [m for m in reference.current_manufacturers(db) if m.in_module]
    brands = {b for m in manufacturers for b in m.brand_external_ids}
    suppliers = {s for m in manufacturers for s in m.supplier_external_ids}
    return catalog_read.products_of(db, brands, suppliers)


def planning_warehouses(db: Session) -> list[catalog_read.WarehouseFacts]:
    """Warehouses with the role "planning" that still exist (CAT-03)."""
    return [w for w in catalog_read.warehouses(db) if w.role == "planning" and not w.missing]


def current(db: Session, product_id: int) -> SkuVersion | None:
    sku = db.scalars(select(Sku).where(Sku.product_id == product_id)).first()
    return None if sku is None else current_version(db, SkuVersion, "sku_id", sku.id)


def current_all(db: Session) -> dict[int, SkuVersion]:
    """Product id -> current parameters."""
    rows = db.execute(
        select(Sku.product_id, SkuVersion)
        .join(SkuVersion, SkuVersion.sku_id == Sku.id)
        .where(SkuVersion.valid_to.is_(None))
    ).all()
    return {product_id: version for product_id, version in rows}


def current_in_warehouses(db: Session, product_id: int) -> dict[int, SkuWarehouseVersion]:
    """Warehouse id -> current parameters of the product there."""
    rows = db.execute(
        select(SkuWarehouse.warehouse_id, SkuWarehouseVersion)
        .join(SkuWarehouseVersion, SkuWarehouseVersion.sku_warehouse_id == SkuWarehouse.id)
        .where(SkuWarehouse.product_id == product_id, SkuWarehouseVersion.valid_to.is_(None))
    ).all()
    return {warehouse_id: version for warehouse_id, version in rows}


def history(db: Session, product_id: int, limit: int = 50) -> list[SkuVersion]:
    return list(
        db.scalars(
            select(SkuVersion)
            .join(Sku, SkuVersion.sku_id == Sku.id)
            .where(Sku.product_id == product_id)
            .order_by(SkuVersion.valid_from.desc(), SkuVersion.id.desc())
            .limit(limit)
        ).all()
    )


def order_rule(row: SkuVersion | None, factory: FactoryVersion | None) -> EffectiveOrderRule:
    """The product's own MOQ and multiple win; otherwise the factory's defaults (D-62, Q-24)."""

    def pick(own: Decimal | None, default: Decimal | None) -> tuple[Decimal | None, str]:
        if own is not None:
            return own, "product"
        if default is not None:
            return default, "factory"
        return None, "none"

    moq, moq_source = pick(
        row.moq if row else None, factory.default_moq if factory is not None else None
    )
    multiple, multiple_source = pick(
        row.order_multiple if row else None,
        factory.default_multiple if factory is not None else None,
    )
    return EffectiveOrderRule(moq, moq_source, multiple, multiple_source)


def values_of(row: SkuVersion | None) -> SkuValues:
    if row is None:
        return EMPTY
    return SkuValues(
        row.factory_id,
        row.moq,
        row.order_multiple,
        row.pack_volume_m3,
        row.pack_weight_kg,
        row.analog_product_id,
        row.analog_coefficient,
        row.lifecycle,
    )


def _positive(value: Decimal | None, name: str) -> None:
    if value is not None and value <= 0:
        raise InvalidValue(name)


def _lock_sku(db: Session, product_id: int) -> int:
    """The product's SKU entity, created if needed and locked for the transaction: every save
    of its parameters, the price or the rest, reads the current version under this one lock,
    so neither undoes the other (D-70)."""
    db.execute(
        insert(Sku)
        .values(product_id=product_id, created_at=utc_now())
        .on_conflict_do_nothing(index_elements=["product_id"])
    )
    found: int = db.scalars(
        select(Sku.id).where(Sku.product_id == product_id).with_for_update()
    ).one()
    return found


def manufacturers_of(db: Session, product_id: int) -> set[int]:
    """The module's manufacturers a product belongs to, by brand or supplier (D-65)."""
    return owners_of(db).get(product_id, set())


def owners_of(db: Session) -> dict[int, set[int]]:
    """Product id -> the module's manufacturers it belongs to: read once for a whole import."""
    manufacturers = [m for m in reference.current_manufacturers(db) if m.in_module]
    return {
        product.id: {
            m.manufacturer_id
            for m in manufacturers
            if product.brand_external_id in m.brand_external_ids
            or product.supplier_external_id in m.supplier_external_ids
        }
        for product in module_products(db)
    }


def _known_product(db: Session, product_id: int) -> bool:
    return product_id in {p.id for p in module_products(db)}


def _check(db: Session, product_id: int, values: SkuValues) -> None:
    if values.lifecycle not in LIFECYCLES:
        raise InvalidValue("lifecycle")
    for name in ("moq", "order_multiple", "pack_volume_m3", "pack_weight_kg", "analog_coefficient"):
        _positive(getattr(values, name), name)
    if values.factory_id is not None:
        factory = current_version(db, FactoryVersion, "factory_id", values.factory_id)
        if factory is None:
            raise InvalidValue("factory")
        # The chain manufacturer -> factories -> products (D-65): a product takes only a
        # factory of a manufacturer it belongs to.
        if factory.manufacturer_id not in manufacturers_of(db, product_id):
            raise InvalidValue("foreign_factory")
    if values.analog_product_id is not None:
        if values.analog_product_id == product_id:
            raise InvalidValue("analog_self")
        # Any product of the module may be an analog (B13).
        if values.analog_product_id not in {p.id for p in module_products(db)}:
            raise InvalidValue("analog")
    if (values.analog_product_id is None) != (values.analog_coefficient is None):
        raise InvalidValue("analog_pair")


Merge = Callable[[SkuVersion | None], tuple["SkuValues", tuple[Decimal | None, str | None], bool]]


def _save(
    db: Session,
    actor: Actor,
    product_id: int,
    merge: Merge,
    origin: Origin,
    reason: str,
) -> Outcome:
    """``merge`` makes what to save from the version current under the lock: (values, price,
    whether the price changed)."""
    entity_id = _lock_sku(db, product_id)
    previous = current_version(db, SkuVersion, "sku_id", entity_id)
    values, price, price_changed = merge(previous)
    outcome, _entity, _previous = save_version(
        db,
        actor,
        entity_model=Sku,
        version_model=SkuVersion,
        link="sku_id",
        entity_id=entity_id,
        values={
            "factory_id": values.factory_id,
            "purchase_price": price[0],
            "currency": price[1],
            "moq": values.moq,
            "order_multiple": values.order_multiple,
            "pack_volume_m3": values.pack_volume_m3,
            "pack_weight_kg": values.pack_weight_kg,
            "analog_product_id": values.analog_product_id,
            "analog_coefficient": values.analog_coefficient,
            "lifecycle": values.lifecycle,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.sku_saved",
        object_type="product",
        details={
            "product_id": product_id,
            "factory_id": values.factory_id,
            "moq": _text(values.moq),
            "order_multiple": _text(values.order_multiple),
            "pack_volume_m3": _text(values.pack_volume_m3),
            "pack_weight_kg": _text(values.pack_weight_kg),
            "analog_product_id": values.analog_product_id,
            "analog_coefficient": _text(values.analog_coefficient),
            "lifecycle": values.lifecycle,
            # Financial values never reach the journal (SECURITY_BASELINE §5).
            "price_changed": price_changed,
        },
    )
    if outcome == "saved":
        before = previous.factory_id if previous is not None else None
        factories = {f for f in (values.factory_id, before) if f is not None}
        scope = recalc.Scope.of_factories(factories) if factories else recalc.Scope.all()
        recalc.request(db, actor, scope, "sku")
    return outcome


def _canonical(value: Decimal) -> str:
    return "0" if value == 0 else format(value.normalize(), "f")


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def save(
    db: Session, actor: Actor, product_id: int, values: SkuValues, origin: Origin, reason: str
) -> Outcome:
    """Every parameter but the price, which stays as it is."""
    if not _known_product(db, product_id):
        return "missing"
    _check(db, product_id, values)

    def merge(row: SkuVersion | None) -> tuple[SkuValues, tuple[Decimal | None, str | None], bool]:
        return values, ((row.purchase_price, row.currency) if row else (None, None)), False

    return _save(db, actor, product_id, merge, origin, reason)


def save_price(
    db: Session,
    actor: Actor,
    product_id: int,
    price: Decimal | None,
    currency: str | None,
    origin: Origin,
    reason: str,
) -> Outcome:
    """The purchase price and its currency; the caller checks ``financials`` (D-51)."""
    if not _known_product(db, product_id):
        return "missing"
    if (price is None) != (currency is None):
        raise InvalidValue("price_pair")
    _positive(price, "price")
    if currency is not None and not (
        len(currency) == CURRENCY_LENGTH and currency.isascii() and currency.isupper()
    ):
        raise InvalidValue("currency")

    def merge(row: SkuVersion | None) -> tuple[SkuValues, tuple[Decimal | None, str | None], bool]:
        changed = row is None or (row.purchase_price, row.currency) != (price, currency)
        return values_of(row), (price, currency), changed

    return _save(db, actor, product_id, merge, origin, reason)


def save_in_warehouse(
    db: Session,
    actor: Actor,
    product_id: int,
    warehouse_id: int,
    values: WarehouseValues,
    origin: Origin,
    reason: str,
) -> Outcome:
    if not _known_product(db, product_id) or warehouse_id not in {
        w.id for w in planning_warehouses(db)
    }:
        return "missing"
    if (values.reserve_kind is None) != (values.reserve_value is None):
        raise InvalidValue("reserve_pair")
    if values.reserve_kind is not None and values.reserve_kind not in RESERVE_KINDS:
        raise InvalidValue("reserve_kind")
    if values.reserve_value is not None and values.reserve_value < 0:
        raise InvalidValue("reserve_value")
    if values.growth_pct is not None and not Decimal(-100) < values.growth_pct <= Decimal(1000):
        raise InvalidValue("growth_pct")
    if values.blend_weight is not None and not Decimal(0) <= values.blend_weight <= Decimal(1):
        raise InvalidValue("blend_weight")
    if values.seasonality is not None and (
        len(values.seasonality) != 12 or any(c < 0 or c > 10 for c in values.seasonality)
    ):
        raise InvalidValue("seasonality")
    entity = db.scalars(
        select(SkuWarehouse).where(
            SkuWarehouse.product_id == product_id, SkuWarehouse.warehouse_id == warehouse_id
        )
    ).first()
    if entity is None:
        entity = SkuWarehouse(product_id=product_id, warehouse_id=warehouse_id)
        db.add(entity)
        db.flush()
    # One text for one number (1 and 1.00 alike): saving the same coefficients again adds no
    # version (D-70).
    seasonality = (
        None if values.seasonality is None else [_canonical(c) for c in values.seasonality]
    )
    # A version stored before the canonical form ("1.00") holds the same coefficients: kept as
    # stored, so the same values add no version (review WP6 verify).
    before = current_in_warehouses(db, product_id).get(warehouse_id)
    if (
        seasonality is not None
        and before is not None
        and before.seasonality is not None
        and len(before.seasonality) == len(seasonality)
        and all(
            Decimal(a) == Decimal(b) for a, b in zip(before.seasonality, seasonality, strict=True)
        )
    ):
        seasonality = list(before.seasonality)
    outcome, _entity, _previous = save_version(
        db,
        actor,
        entity_model=SkuWarehouse,
        version_model=SkuWarehouseVersion,
        link="sku_warehouse_id",
        entity_id=entity.id,
        values={
            "sales_start": values.sales_start,
            "reserve_kind": values.reserve_kind,
            "reserve_value": values.reserve_value,
            "growth_pct": values.growth_pct,
            "seasonality": seasonality,
            "blend_weight": values.blend_weight,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.sku_warehouse_saved",
        object_type="product",
        details={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "sales_start": values.sales_start.isoformat() if values.sales_start else None,
            "reserve_kind": values.reserve_kind,
            "reserve_value": _text(values.reserve_value),
            "growth_pct": _text(values.growth_pct),
            "seasonality": seasonality,
            "blend_weight": _text(values.blend_weight),
        },
    )
    if outcome == "saved":
        row = current(db, product_id)
        if row is not None and row.factory_id is not None:
            scope = recalc.Scope.of_pairs([(row.factory_id, warehouse_id)])
        else:
            scope = recalc.Scope.all()
        recalc.request(db, actor, scope, "sku_warehouse")
    return outcome


# --- binding to factories from a workbook -----------------------------------------------------


@dataclass(frozen=True)
class ImportResult:
    rows: int
    saved: int
    unchanged: int
    errors: tuple[tuple[int, str], ...]  # (row number in the sheet, reason key)


def read_bindings(name: str, data: bytes) -> list[tuple[int, str, str]]:
    """(row number, product code, factory name) from the first sheet: the first row is a header,
    columns A and B. Checked by the platform before openpyxl reads it (WP2, D-55)."""
    check_xlsx_upload(name, data)
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        sheet = book.worksheets[0]
        found: list[tuple[int, str, str]] = []
        for number, row in enumerate(sheet.iter_rows(min_row=2, max_col=2, values_only=True), 2):
            code, factory = (_cell(v) for v in (*row, None, None)[:2])
            if not code and not factory:
                continue
            found.append((number, code, factory))
            if len(found) > MAX_IMPORT_ROWS:
                raise InvalidValue("too_many_rows")
        return found
    finally:
        book.close()


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def import_bindings(
    db: Session,
    actor: Actor,
    rows: Sequence[tuple[int, str, str]],
    origin: Origin,
    reason: str,
) -> ImportResult:
    """Bind products to factories by product code and factory name. Every row is checked before
    anything is saved; a code or name that is not unique is refused, not guessed."""
    products: dict[str, list[int]] = {}
    for p in module_products(db):
        if p.code:
            products.setdefault(p.code.strip(), []).append(p.id)
    owners = owners_of(db)
    factories: dict[str, list[int]] = {}
    owner_of: dict[int, int] = {}
    for f in db.scalars(select(FactoryVersion).where(FactoryVersion.valid_to.is_(None))):
        factories.setdefault(f.name.strip().casefold(), []).append(f.factory_id)
        owner_of[f.factory_id] = f.manufacturer_id
    errors: list[tuple[int, str]] = []
    wanted: dict[int, int] = {}
    for number, code, factory in rows:
        product_ids = products.get(code, [])
        factory_ids = factories.get(factory.casefold(), [])
        if not product_ids:
            errors.append((number, "unknown_product"))
        elif len(product_ids) > 1:
            errors.append((number, "ambiguous_product"))
        elif not factory_ids:
            errors.append((number, "unknown_factory"))
        elif len(factory_ids) > 1:
            errors.append((number, "ambiguous_factory"))
        elif product_ids[0] in wanted and wanted[product_ids[0]] != factory_ids[0]:
            errors.append((number, "conflicting_rows"))
        elif owner_of.get(factory_ids[0]) not in owners.get(product_ids[0], set()):
            # The rule of a single save (D-65): the factory's manufacturer owns the product.
            errors.append((number, "foreign_factory"))
        else:
            wanted[product_ids[0]] = factory_ids[0]
    if not rows:
        errors.append((0, "empty"))
    if errors:
        return ImportResult(len(rows), 0, 0, tuple(errors))
    saved = unchanged = 0
    for product_id, factory_id in wanted.items():

        def merge(
            row: SkuVersion | None, factory_id: int = factory_id
        ) -> tuple[SkuValues, tuple[Decimal | None, str | None], bool]:
            values = replace(values_of(row), factory_id=factory_id)
            return values, ((row.purchase_price, row.currency) if row else (None, None)), False

        outcome = _save(db, actor, product_id, merge, origin, reason)
        saved += outcome == "saved"
        unchanged += outcome == "unchanged"
    journal.write(
        db,
        actor,
        module="supply_planner",
        action="supply_planner.sku_factories_imported",
        object_type="product",
        object_id=None,
        details={"rows": len(rows), "saved": saved, "unchanged": unchanged, "reason": reason},
    )
    return ImportResult(len(rows), saved, unchanged, ())


def parse_decimal(text: str) -> Decimal | None:
    """A number typed with a point or a comma; empty — None."""
    if not text.strip():
        return None
    try:
        value = Decimal(text.strip().replace(",", "."))
    except InvalidOperation:
        raise InvalidValue("number") from None
    if not value.is_finite():
        raise InvalidValue("number")
    return value


# --- settings of the calculation (D-16, D-13, D-52) --------------------------------------------

SETTING_PREFIX: Final = "supply_planner."


def container_type_options(db: Session) -> list[tuple[str, str]]:
    """The active container types, (number, name): the choice of the default one."""
    return [
        (str(c.container_type_id), c.name)
        for c in reference.current_container_types(db)
        if c.active
    ]


def setting_definitions() -> list[Any]:
    """Module settings; each change makes results out of date (``recalculates``, D-62). The
    defaults of ``N`` and of the order window are assumptions until the forecast quality report
    (D-50) and KTS (D-70); the stock basis is "available" until Q-07 is answered (D-16)."""
    from app.core.settings_store import SettingDefinition

    common: dict[str, Any] = {"section": "supply_planner", "recalculates": True}
    return [
        SettingDefinition(
            key=SETTING_PREFIX + "stock_basis",
            title_key="supply_planner.ui.setting.stock_basis",
            default="available",
            choices=("available", "physical"),
            **common,
        ),
        SettingDefinition(
            key=SETTING_PREFIX + "history_weeks",
            title_key="supply_planner.ui.setting.history_weeks",
            default=52,
            integer=True,
            minimum=4,
            maximum=156,
            **common,
        ),
        SettingDefinition(
            key=SETTING_PREFIX + "blend_weeks",
            title_key="supply_planner.ui.setting.blend_weeks",
            default=26,
            integer=True,
            minimum=1,
            maximum=104,
            **common,
        ),
        SettingDefinition(
            # Freight per unit is read for this container type (D-68); 0 — not set, no data.
            # Chosen from the active container types by name (owner, UAT of Gate 5).
            key=SETTING_PREFIX + "default_container_type",
            title_key="supply_planner.ui.setting.default_container_type",
            default=0,
            integer=True,
            minimum=0,
            maximum=1_000_000_000,
            options=container_type_options,
            **common,
        ),
        SettingDefinition(
            # D-18 p. 5: an unlinked reserving line within this % of a need is "similar".
            key=SETTING_PREFIX + "similar_reserve_pct",
            title_key="supply_planner.ui.setting.similar_reserve_pct",
            default=20,
            integer=True,
            minimum=0,
            maximum=100,
            **common,
        ),
        SettingDefinition(
            key=SETTING_PREFIX + "order_window_weeks",
            title_key="supply_planner.ui.setting.order_window_weeks",
            default=4,
            integer=True,
            minimum=1,
            maximum=26,
            **common,
        ),
    ]


def apply_to_group(
    db: Session,
    actor: Actor,
    group_external_id: int,
    warehouse_id: int,
    growth_pct: Decimal | None,
    seasonality: tuple[Decimal, ...] | None,
    origin: Origin,
    reason: str,
) -> tuple[int, int]:
    """Growth and seasonality of a product group in a warehouse (D-13: "per SKU x warehouse or
    group"): written to every product of the group as its own version, other parameters kept.
    (saved, unchanged)."""
    saved = unchanged = 0
    for product in module_products(db):
        if product.group_external_id != group_external_id:
            continue
        current_row = current_in_warehouses(db, product.id).get(warehouse_id)
        values = WarehouseValues(
            current_row.sales_start if current_row else None,
            current_row.reserve_kind if current_row else None,
            current_row.reserve_value if current_row else None,
            growth_pct,
            seasonality,
            current_row.blend_weight if current_row else None,
        )
        outcome = save_in_warehouse(db, actor, product.id, warehouse_id, values, origin, reason)
        saved += outcome == "saved"
        unchanged += outcome == "unchanged"
    return saved, unchanged
