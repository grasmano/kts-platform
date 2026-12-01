"""Data quality screen (CAT-06, WP5, D-69): what the calculation will lack, before it runs.

- Products of the module's manufacturers without usable parameters. Zero or a negative value is
  "no data", as discovery counted zero as filled (ARCHITECTURE §10.2).
- Package parameters: Erply has no package data, so the product's own weight and dimensions stand
  in for the package. That is the rule "dimensions as package" (Q-27), an assumption (D-49) until
  KTS confirms it, and is shown as one.
- A product claimed by two manufacturers of the module (by brand or supplier).
- Warehouses without a planning role, sales document types without a class, documents Erply gave
  without a type.
- Every reserve mismatch of the synchronisation (E12, D-18), whatever the manufacturers.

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

# No data in a critical parameter: approval of the product's lines will be blocked (D-49, D-61).
CRITICAL: Final = ("no_weight", "no_dimensions", "no_reorder_multiple", "two_manufacturers")
# An assumption in a critical rule: also blocks approval until confirmed or set by hand (D-61).
ASSUMPTION: Final = ("package_from_product",)
# For information: the price is not critical (D-49 p. 4).
INFO: Final = ("no_price", "missing_in_erply")
# The import stores a document without a type under this mark.
NO_TYPE: Final = "?"


@dataclass(frozen=True)
class ProductIssues:
    product: catalog_read.ProductFacts
    manufacturers: tuple[str, ...]
    issues: tuple[str, ...]


@dataclass(frozen=True)
class Report:
    products_checked: int
    products: list[ProductIssues]
    warehouses_without_role: list[catalog_read.WarehouseFacts]
    unclassified_types: list[tuple[str, int]]
    untyped_lines: int
    reserve_mismatches: list[tuple[int, int, Decimal, Decimal]]
    module_manufacturers: list[str] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        found: dict[str, int] = {issue: 0 for issue in (*CRITICAL, *ASSUMPTION, *INFO)}
        for item in self.products:
            for issue in item.issues:
                found[issue] += 1
        return found


def positive(value: Decimal | None) -> bool:
    return value is not None and value > 0


def product_issues(product: catalog_read.ProductFacts, owners: Iterable[str]) -> tuple[str, ...]:
    issues: list[str] = []
    weight = positive(product.gross_weight) or positive(product.net_weight)
    dimensions = positive(product.volume) or all(
        positive(v) for v in (product.length, product.width, product.height)
    )
    if not weight:
        issues.append("no_weight")
    if not dimensions:
        issues.append("no_dimensions")
    if not positive(product.reorder_multiple):
        issues.append("no_reorder_multiple")
    if len(tuple(owners)) > 1:
        issues.append("two_manufacturers")
    if not product.has_packages and dimensions:
        # The product's own dimensions would stand in for the package (Q-27); with no dimensions
        # there is nothing to stand in, and "no dimensions" already says so.
        issues.append("package_from_product")
    if not product.has_purchase_price:
        issues.append("no_price")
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
        products.append(ProductIssues(product, owners, product_issues(product, owners)))
    classes = catalog_read.document_classes(db)
    seen = erply_read.sales_document_types(db)
    return Report(
        products_checked=len(products),
        products=[item for item in products if item.issues],
        warehouses_without_role=[
            w for w in catalog_read.warehouses(db) if w.role is None and not w.missing
        ],
        unclassified_types=[
            (doc_type, lines)
            for doc_type, lines, _ in seen
            if doc_type != NO_TYPE and doc_type not in classes
        ],
        untyped_lines=sum(lines for doc_type, lines, _ in seen if doc_type == NO_TYPE),
        # E12 shows every mismatch, also before manufacturers are set up.
        reserve_mismatches=erply_read.reserve_mismatches(db),
        module_manufacturers=[m.name for m in manufacturers],
    )
