"""Fields kept from Erply answers, per data set (ERP-06, D-19, SECURITY_BASELINE §11.2).

Only these fields reach the raw layer and the catalogue; everything else in an answer is dropped
on arrival. Left out on purpose: contact data of customers (``clientEmail``, addresses,
``contactName``, ``notes``, ``internalNotes``), names of Erply users and employees
(``addedByUsername``, ``lastModifiedByUsername``, ``employeeName``), private suppliers.
Field names are those observed in discovery (docs/discovery/ERPLY_DISCOVERY.md) and in the API
documentation.
"""

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from app.core.types import significant_fraction_digits

FIELDS: Final[dict[str, frozenset[str]]] = {
    "warehouses": frozenset({"warehouseID", "name", "code"}),
    "brands": frozenset({"brandID", "name"}),
    "product_groups": frozenset({"productGroupID", "name", "parentGroupID"}),
    "product_categories": frozenset(
        {"productCategoryID", "productCategoryName", "parentCategoryID"}
    ),
    "suppliers": frozenset({"supplierID", "supplierType", "companyName", "fullName"}),
    # Document headers only; the rows go to the normalised layer. No customer contact data, no
    # notes, no employee names (D-19).
    "sales_documents": frozenset(
        {
            "id",
            "type",
            "number",
            "date",
            "shippingDate",
            "warehouseID",
            "clientID",
            "invoiceState",
            "confirmed",
            "reserveGoods",
            "reserveGoodsUntilDate",
            "baseDocuments",
            "followUpDocuments",
            "lastModified",
        }
    ),
    "purchase_documents": frozenset(
        {
            "id",
            "type",
            "number",
            "date",
            "status",
            "warehouseID",
            "supplierID",
            "confirmed",
            "deliveryDate",
            "baseDocuments",
            "baseToDocuments",
            "lastModified",
        }
    ),
    "products": frozenset(
        {
            "productID",
            "code",
            "code2",
            "code3",
            "name",
            "brandID",
            "groupID",
            "categoryID",
            "supplierID",
            "manufacturerName",
            "status",
            "active",
            "type",
            "unitName",
            "netWeight",
            "grossWeight",
            "length",
            "width",
            "height",
            "volume",
            "purchasePrice",
            "reorderMultiple",
            "productPackages",
            "lastModified",
        }
    ),
}

# Fields kept inside each package of a product (getPackageInfo).
PACKAGE_FIELDS: Final = frozenset(
    {
        "packageID",
        "packageType",
        "packageTypeID",
        "packageAmount",
        "packageLength",
        "packageWidth",
        "packageHeight",
        "packageNetWeight",
        "packageGrossWeight",
        "packageVolume",
    }
)


# Fields that hold links to other documents; only the ids of the linked documents are kept.
LINK_FIELDS: Final = frozenset({"baseDocuments", "followUpDocuments", "baseToDocuments"})


def link_ids(value: Any) -> list[int]:
    """Ids of linked documents: Erply gives a list of objects with ``id`` or of numbers."""
    found: list[int] = []
    for item in value if isinstance(value, list) else []:
        raw = item.get("id") if isinstance(item, Mapping) else item
        try:
            number = int(str(raw))
        except ValueError:
            continue
        if number > 0:
            found.append(number)
    return found


# Numbers are stored as NUMERIC(18, 6): a value that does not fit is a bad value of its record,
# found before anything is written (review WP4).
SCALE: Final = 6
INTEGER_DIGITS: Final = 12


class BadValue(ValueError):
    """A field of a record cannot be read; the record is skipped and counted (ERP-09)."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


def pick(dataset: str, record: Mapping[str, Any]) -> dict[str, Any]:
    """The allowed fields of a record, values made JSON-safe (decimals as text)."""
    allowed = FIELDS[dataset]
    kept: dict[str, Any] = {}
    for key, value in record.items():
        if key not in allowed:
            continue
        if key in LINK_FIELDS:
            # Links to other documents: only their ids, never the nested object (D-19).
            value = link_ids(value)
        elif key == "productPackages":
            value = [
                {k: _plain(v) for k, v in item.items() if k in PACKAGE_FIELDS}
                for item in (value if isinstance(value, list) else [])
                if isinstance(item, Mapping)
            ]
        kept[key] = _plain(value)
    return kept


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, list):
        return [_plain(item) for item in value]
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    return value


def integer(record: Mapping[str, Any], field: str, *, required: bool = False) -> int | None:
    value = record.get(field)
    if value in (None, "", 0, "0") and not required:
        return None
    if isinstance(value, bool):
        raise BadValue(field)
    try:
        number = int(str(value))
    except ValueError:
        raise BadValue(field) from None
    # Ids and counts are stored as BIGINT: a number beyond it is a bad value of its record.
    if not -(2**63) <= number < 2**63:
        raise BadValue(field)
    if required and number <= 0:
        raise BadValue(field)
    return number


def decimal(record: Mapping[str, Any], field: str) -> Decimal | None:
    """A number as ``Decimal``; empty is None. Erply sends numbers as JSON numbers or text."""
    value = record.get(field)
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise BadValue(field)
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        raise BadValue(field) from None
    if not number.is_finite():
        raise BadValue(field)
    # The same count as the column type uses when writing (StrictNumeric): 0.0000001 has
    # seven fractional digits although its coefficient has one (review WP4).
    if significant_fraction_digits(number) > SCALE or abs(number) >= Decimal(10) ** INTEGER_DIGITS:
        raise BadValue(field)
    return number


def text(record: Mapping[str, Any], field: str, limit: int) -> str | None:
    value = record.get(field)
    if value is None:
        return None
    result = str(value).strip()
    return result[:limit] or None
