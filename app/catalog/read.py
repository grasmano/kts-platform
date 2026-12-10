"""What modules may read from the catalog (D-06): plain values, not models."""

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog import service
from app.catalog.models import ERPLY, Brand, Product, ProductGroup, Supplier


@dataclass(frozen=True)
class Named:
    external_id: int
    name: str
    missing: bool


def brands(db: Session) -> list[Named]:
    rows = db.scalars(
        select(Brand).where(Brand.source_system == ERPLY).order_by(Brand.name, Brand.external_id)
    ).all()
    return [Named(r.external_id, r.name, r.missing_since is not None) for r in rows]


def product_groups(db: Session) -> list[Named]:
    rows = db.scalars(
        select(ProductGroup)
        .where(ProductGroup.source_system == ERPLY)
        .order_by(ProductGroup.name, ProductGroup.external_id)
    ).all()
    return [Named(r.external_id, r.name, r.missing_since is not None) for r in rows]


def suppliers(db: Session) -> list[Named]:
    rows = db.scalars(
        select(Supplier)
        .where(Supplier.source_system == ERPLY)
        .order_by(Supplier.name, Supplier.external_id)
    ).all()
    return [Named(r.external_id, r.name, r.missing_since is not None) for r in rows]


@dataclass(frozen=True)
class ProductFacts:
    """What data quality and planning parameters need of a product (CAT-06, SUP-02). The purchase
    price only as present or not: its value stays behind ``*.financials`` (SECURITY_BASELINE §5)."""

    id: int
    external_id: int
    group_external_id: int | None
    code: str | None
    name: str
    brand_external_id: int | None
    supplier_external_id: int | None
    gross_weight: Decimal | None
    net_weight: Decimal | None
    length: Decimal | None
    width: Decimal | None
    height: Decimal | None
    volume: Decimal | None
    has_purchase_price: bool
    reorder_multiple: Decimal | None
    has_packages: bool
    missing: bool


def products_of(db: Session, brand_ids: set[int], supplier_ids: set[int]) -> list[ProductFacts]:
    """Erply products of the given brands or suppliers, ordered by code."""
    if not brand_ids and not supplier_ids:
        return []
    rows = db.scalars(
        select(Product)
        .where(
            Product.source_system == ERPLY,
            Product.brand_external_id.in_(sorted(brand_ids))
            | Product.supplier_external_id.in_(sorted(supplier_ids)),
        )
        .order_by(Product.code, Product.external_id)
    ).all()
    return [_facts(r) for r in rows]


def products_by_id(db: Session, ids: set[int]) -> dict[int, ProductFacts]:
    """Erply products by id: what one order or one card needs, without the whole catalogue."""
    if not ids:
        return {}
    rows = db.scalars(
        select(Product).where(Product.source_system == ERPLY, Product.id.in_(sorted(ids)))
    ).all()
    return {r.id: _facts(r) for r in rows}


def _facts(r: Product) -> ProductFacts:
    return ProductFacts(
        id=r.id,
        external_id=r.external_id,
        group_external_id=r.group_external_id,
        code=r.code,
        name=r.name,
        brand_external_id=r.brand_external_id,
        supplier_external_id=r.supplier_external_id,
        gross_weight=r.gross_weight,
        net_weight=r.net_weight,
        length=r.length,
        width=r.width,
        height=r.height,
        volume=r.volume,
        has_purchase_price=r.purchase_price is not None and r.purchase_price > 0,
        reorder_multiple=r.reorder_multiple,
        has_packages=bool(r.packages),
        missing=r.missing_since is not None,
    )


@dataclass(frozen=True)
class WarehouseFacts:
    id: int
    name: str
    source_system: str
    external_id: int
    role: str | None
    missing: bool


def warehouses(db: Session) -> list[WarehouseFacts]:
    return [
        WarehouseFacts(
            id=view.warehouse.id,
            name=view.warehouse.name,
            source_system=view.warehouse.source_system,
            external_id=view.warehouse.external_id,
            role=view.role.role if view.role is not None else None,
            missing=view.warehouse.missing_since is not None,
        )
        for view in service.warehouses(db)
    ]


def document_classes(db: Session) -> dict[str, str]:
    """Current class of each sales document type (CAT-05); a type not here has no data."""
    return {doc_type: row.doc_class for doc_type, row in service.current_classes(db).items()}


def purchase_price(db: Session, product_id: int) -> Decimal | None:
    """Erply's ``purchasePrice`` of a product: financial (SECURITY_BASELINE §5) — only for a
    calculation whose result is shown with ``*.financials``; zero or less is no price (D-51)."""
    value = db.scalar(select(Product.purchase_price).where(Product.id == product_id))
    return value if value is not None and value > 0 else None
