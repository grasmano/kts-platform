"""Data quality screen (CAT-06, WP5, D-69): what the calculation will lack, before it runs.

- Products of the module's manufacturers without usable parameters. Zero or a negative value is
  "no data", as discovery counted zero as filled (ARCHITECTURE §10.2).
- A product claimed by two manufacturers of the module (by brand or supplier).
- Warehouses without a planning role, sales document types without a class.
- Reserve rows that do not sum to Erply's reserve (E12, D-18).

The purchase price is checked only for presence; its value is never shown here.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Final

from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.integrations.erply import read as erply_read
from app.modules.supply_planner.services import reference

# Issues that will stop a recommendation from being approved (D-49, D-61) and those shown for
# information (the price is not critical, D-49 p. 4; packages wait for Q-27).
CRITICAL: Final = ("no_weight", "no_dimensions", "no_reorder_multiple", "two_manufacturers")
INFO: Final = ("no_price", "no_packages", "missing_in_erply")


@dataclass(frozen=True)
class ProductIssues:
    product: catalog_read.ProductFacts
    manufacturers: tuple[str, ...]
    issues: tuple[str, ...]

    @property
    def critical(self) -> bool:
        return any(issue in CRITICAL for issue in self.issues)


@dataclass(frozen=True)
class Report:
    products_checked: int
    products: list[ProductIssues]
    warehouses_without_role: list[catalog_read.WarehouseFacts]
    unclassified_types: list[tuple[str, int]]
    reserve_mismatches: list[tuple[int, int, Decimal, Decimal]]
    module_manufacturers: list[str] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        found: dict[str, int] = {issue: 0 for issue in (*CRITICAL, *INFO)}
        for item in self.products:
            for issue in item.issues:
                found[issue] += 1
        return found


def positive(value: Decimal | None) -> bool:
    return value is not None and value > 0


def product_issues(product: catalog_read.ProductFacts, owners: Iterable[str]) -> tuple[str, ...]:
    issues: list[str] = []
    if not (positive(product.gross_weight) or positive(product.net_weight)):
        issues.append("no_weight")
    dimensions = all(positive(v) for v in (product.length, product.width, product.height))
    if not (positive(product.volume) or dimensions):
        issues.append("no_dimensions")
    if not positive(product.reorder_multiple):
        issues.append("no_reorder_multiple")
    if len(tuple(owners)) > 1:
        issues.append("two_manufacturers")
    if not product.has_purchase_price:
        issues.append("no_price")
    if not product.has_packages:
        issues.append("no_packages")
    if product.missing:
        issues.append("missing_in_erply")
    return tuple(issues)


def report(db: Session) -> Report:
    manufacturers = [m for m in reference.current_manufacturers(db) if m.in_module]
    brands = {b for m in manufacturers for b in m.brand_external_ids}
    suppliers = {s for m in manufacturers for s in m.supplier_external_ids}
    products = []
    for product in catalog_read.products_of(db, brands, suppliers):
        owners = tuple(
            m.name
            for m in manufacturers
            if product.brand_external_id in m.brand_external_ids
            or product.supplier_external_id in m.supplier_external_ids
        )
        issues = product_issues(product, owners)
        products.append(ProductIssues(product, owners, issues))
    classes = catalog_read.document_classes(db)
    unclassified = [
        (doc_type, lines)
        for doc_type, lines, _ in erply_read.sales_document_types(db)
        if doc_type not in classes
    ]
    module_products = {item.product.external_id for item in products}
    return Report(
        products_checked=len(products),
        products=[item for item in products if item.issues],
        warehouses_without_role=[
            w for w in catalog_read.warehouses(db) if w.role is None and not w.missing
        ],
        unclassified_types=unclassified,
        reserve_mismatches=[
            row for row in erply_read.reserve_mismatches(db) if row[0] in module_products
        ],
        module_manufacturers=[m.name for m in manufacturers],
    )
