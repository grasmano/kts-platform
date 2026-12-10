"""Data quality screen (CAT-06, WP5, D-69): what the calculation will lack, before it runs.

- Products of the module's manufacturers without the parameters the calculation and approval use,
  as they use them (``sku.effective``, owner 10.12.2026): the factory (own, else the default one),
  MOQ and the multiple (own, else the factory's), the package volume and weight (own, else Erply's
  dimensions and gross weight). Zero or a negative value is "no data", as discovery counted zero
  as filled (ARCHITECTURE §10.2).
- A package taken from Erply: the product's dimensions and gross weight stand in for the package.
  That is the rule "dimensions as package" (Q-27), an assumption (D-49) until KTS confirms it, and
  is shown as one; the product's own package removes it.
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
from app.modules.supply_planner.services import logistics, reference, sku

# No data in a critical parameter: approval of the product's lines will be blocked (D-49, D-61).
CRITICAL: Final = (
    "no_factory",
    "no_moq",
    "no_multiple",
    "no_weight",
    "no_dimensions",
    "two_manufacturers",
)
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


def product_issues(
    product: catalog_read.ProductFacts,
    owners: Iterable[str],
    found: sku.Effective,
    rule: sku.EffectiveOrderRule,
) -> tuple[str, ...]:
    issues: list[str] = []
    for name, present in (
        ("no_factory", found.factory_id is not None),
        ("no_moq", rule.moq is not None),
        ("no_multiple", rule.multiple is not None),
        ("no_weight", positive(found.weight)),
        ("no_dimensions", positive(found.volume)),
    ):
        if not present:
            issues.append(name)
    if len(tuple(owners)) > 1:
        issues.append("two_manufacturers")
    if found.package_assumed:
        # Erply's dimensions or weight stand in for the package (Q-27); where Erply has neither,
        # "no dimensions" or "no weight" already says so.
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
    effective = sku.effective_all(db)
    rows = sku.current_all(db)
    factories = {f.factory_id: f for f in logistics.current_factories(db)}
    products = []
    for product in catalog_read.products_of(db, brands, suppliers):
        owners = tuple(
            m.name
            for m in manufacturers
            if product.brand_external_id in m.brand_external_ids
            or product.supplier_external_id in m.supplier_external_ids
        )
        found = effective[product.id]
        rule = sku.order_rule(
            rows.get(product.id),
            factories.get(found.factory_id) if found.factory_id is not None else None,
        )
        products.append(
            ProductIssues(product, owners, product_issues(product, owners, found, rule))
        )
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
