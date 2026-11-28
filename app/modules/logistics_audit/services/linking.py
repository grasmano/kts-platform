"""Linking invoice shipments to the customer's orders and products (R056, R057i, R101, R018, R020).

The hierarchy is deterministic: first the order, by the customer reference within a window of
days; then the article, from the order or else from ``Remarks1``; then the product in the master
copy that came with the order's file, or with the order file nearest in date. Nothing is chosen
by guess: when the data admit two answers, the link says so.
"""

import re
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.models import (
    ACTIVE_IMPORT_STATUSES,
    ImportFile,
    OrderRow,
    Product,
    RowKind,
    Shipment,
    SourceType,
)
from app.modules.logistics_audit.services.orders import orders_for_audit

ACTIVE = [status.value for status in ACTIVE_IMPORT_STATUSES]
NOT_ALPHANUMERIC = re.compile(r"[^0-9A-Z]")
PREFIX_SEPARATOR = "-"

# Copies of one order in several files are compared on these fields (R018). The article and
# the parcel's measures are what the order is for: if they differ, the order is ambiguous. Any
# other difference is reported per field and leaves the rest of the order usable.
IDENTITY_FIELDS = frozenset({"sku", "parcel_weight", "length_cm", "width_cm", "height_cm"})
COMPARED_FIELDS = (
    "sku",
    "parcel_weight",
    "length_cm",
    "width_cm",
    "height_cm",
    "ean",
    "destination_country",
    "postal_code",
    "service_kind",
    "dpd_guarantee",
)


class OrderMatch(StrEnum):
    FOUND = "found"
    # Remarks1 carries no customer reference.
    NO_REFERENCE = "no_reference"
    NOT_FOUND = "not_found"
    # The same reference in several files with different contents (R018).
    AMBIGUOUS = "ambiguous"


class ProductMatch(StrEnum):
    EXACT = "exact"
    # Found only without separators or the article's prefix, with a single candidate (R101).
    NORMALIZED = "normalized"
    # Neither the order nor Remarks1 names an article (R064i).
    NO_ARTICLE = "no_article"
    NOT_FOUND = "not_found"
    # Normalizing leaves several candidates.
    AMBIGUOUS = "ambiguous"
    # The order and the invoice name different products.
    CONFLICT = "conflict"
    # No order file is loaded, so there is no product master at all.
    NO_MASTER = "no_master"


@dataclass(frozen=True)
class ShipmentLink:
    shipment: Shipment
    order_match: OrderMatch
    order: OrderRow | None
    product_match: ProductMatch
    product: Product | None
    # The article as written where it was taken from.
    article: str | None
    # Order fields whose copies in different files disagree (R018). Whoever uses such a field
    # must treat it as unknown; the weight fields never appear here, they make the order
    # ambiguous instead.
    order_conflicts: frozenset[str] = frozenset()


@dataclass
class _Master:
    """One copy of the product master, indexed for exact and normalized lookup."""

    exact: dict[str, Product] = field(default_factory=dict)
    keys: dict[str, list[Product]] = field(default_factory=lambda: defaultdict(list))

    def add(self, item: Product) -> None:
        self.exact[item.article_number] = item
        for key in _article_keys(item.article_number):
            self.keys[key].append(item)

    def find(self, article: str) -> tuple[ProductMatch, Product | None]:
        if article in self.exact:
            return ProductMatch.EXACT, self.exact[article]
        key = _normalize(article)
        candidates = {item.id: item for item in self.keys.get(key, [])} if key else {}
        if len(candidates) == 1:
            return ProductMatch.NORMALIZED, next(iter(candidates.values()))
        if candidates:
            return ProductMatch.AMBIGUOUS, None
        return ProductMatch.NOT_FOUND, None


def link_shipments(
    session: Session,
    settings: Settings,
    invoice_nos: Collection[str] | None = None,
    file_ids: Collection[int] | None = None,
) -> list[ShipmentLink]:
    """Links for every shipment of the active invoices, or of those numbered; pickup requests
    are left out (R015).

    With ``file_ids`` exactly those files take part (R108): the shipments of the chosen invoice
    files, whatever their status, and orders only from the chosen order files.
    """
    query = (
        select(Shipment)
        .join(ImportFile, Shipment.import_file_id == ImportFile.id)
        .where(ImportFile.source_type == SourceType.DPD_INVOICE.value)
        .where(Shipment.row_kind == RowKind.SHIPMENT.value)
        .order_by(Shipment.id)
    )
    order_query = (
        select(ImportFile.id, ImportFile.file_date)
        .where(ImportFile.source_type == SourceType.COMPANY_ORDERS.value)
        .where(ImportFile.file_date.is_not(None))
    )
    if file_ids is not None:
        query = query.where(ImportFile.id.in_(file_ids))
        order_query = order_query.where(ImportFile.id.in_(file_ids))
    else:
        query = query.where(ImportFile.status.in_(ACTIVE))
        order_query = order_query.where(ImportFile.status.in_(ACTIVE))
    if invoice_nos is not None:
        query = query.where(Shipment.invoice_no.in_(invoice_nos))
    shipments = session.scalars(query).all()
    order_files = session.execute(order_query).all()
    file_days: dict[int, date] = {file_id: day for file_id, day in order_files}
    masters = _masters(session, list(file_days))
    orders_by_carrier: dict[str, dict[str, list[OrderRow]]] = {}
    links = []
    for shipment in shipments:
        if shipment.carrier not in orders_by_carrier:
            grouped: dict[str, list[OrderRow]] = defaultdict(list)
            for row in orders_for_audit(session, shipment.carrier):
                if row.customer_ref is not None:
                    grouped[row.customer_ref].append(row)
            orders_by_carrier[shipment.carrier] = grouped
        links.append(
            _link(shipment, orders_by_carrier[shipment.carrier], file_days, masters, settings)
        )
    return links


def _link(
    shipment: Shipment,
    orders: dict[str, list[OrderRow]],
    file_days: dict[int, date],
    masters: dict[int, _Master],
    settings: Settings,
) -> ShipmentLink:
    day = shipment.sending_date or shipment.service_date
    order_match, order, conflicts = _order(shipment, day, orders, file_days, settings)
    if order is not None:
        master_file: int | None = order.import_file_id
    else:
        master_file = _nearest(list(file_days), day, file_days)
    if master_file is None:
        return ShipmentLink(
            shipment, order_match, order, ProductMatch.NO_MASTER, None, None, conflicts
        )
    product_match, product, article = _product(
        order.sku if order else None, shipment.sku_token, masters[master_file]
    )
    return ShipmentLink(shipment, order_match, order, product_match, product, article, conflicts)


def _order(
    shipment: Shipment,
    day: date | None,
    orders: dict[str, list[OrderRow]],
    file_days: dict[int, date],
    settings: Settings,
) -> tuple[OrderMatch, OrderRow | None, frozenset[str]]:
    none: frozenset[str] = frozenset()
    if shipment.customer_ref is None:
        return OrderMatch.NO_REFERENCE, None, none
    if day is None:
        # No date on the shipment: the window cannot be applied, so nothing is matched.
        return OrderMatch.NOT_FOUND, None, none
    window = settings.order_match_window_days
    candidates = [
        row
        for row in orders.get(shipment.customer_ref, [])
        if row.import_file_id in file_days
        and abs((day - file_days[row.import_file_id]).days) <= window
    ]
    if not candidates:
        return OrderMatch.NOT_FOUND, None, none
    differing = frozenset(
        name for name in COMPARED_FIELDS if len({getattr(row, name) for row in candidates}) > 1
    )
    if differing & IDENTITY_FIELDS:
        return OrderMatch.AMBIGUOUS, None, differing
    by_file = {row.import_file_id: row for row in candidates}
    nearest = _nearest(list(by_file), day, file_days)
    assert nearest is not None
    return OrderMatch.FOUND, by_file[nearest], differing


def _nearest(file_ids: list[int], day: date | None, file_days: dict[int, date]) -> int | None:
    """The file closest in days; a file from before the shipment wins a tie, then the later one.

    Orders are written before they ship (D25), so a file from the same distance before the
    shipment is the likelier source. Without a shipment date, the latest file is taken.
    """
    if not file_ids:
        return None
    if day is None:
        return max(file_ids, key=lambda item: (file_days[item], item))

    def distance(item: int) -> tuple[int, bool, int]:
        delta = (day - file_days[item]).days
        return abs(delta), delta < 0, -item

    return min(file_ids, key=distance)


def _product(
    order_article: str | None, invoice_article: str | None, master: _Master
) -> tuple[ProductMatch, Product | None, str | None]:
    """Resolve the article; the order's own article is preferred when both resolve alike."""
    written = [article for article in (order_article, invoice_article) if article]
    if not written:
        return ProductMatch.NO_ARTICLE, None, None
    found = [(article, *master.find(article)) for article in written]
    resolved = {product.id for _, _, product in found if product is not None}
    if len(resolved) > 1:
        return ProductMatch.CONFLICT, None, None
    for article, match, product in found:
        if product is not None:
            return match, product, article
    # Nothing resolved: report the first article's reason, ambiguity before absence.
    matches = [match for _, match, _ in found]
    reason = ProductMatch.AMBIGUOUS if ProductMatch.AMBIGUOUS in matches else matches[0]
    return reason, None, written[0]


def _masters(session: Session, file_ids: list[int]) -> dict[int, _Master]:
    masters: dict[int, _Master] = {file_id: _Master() for file_id in file_ids}
    if file_ids:
        for item in session.scalars(select(Product).where(Product.import_file_id.in_(file_ids))):
            masters[item.import_file_id].add(item)
    return masters


def _normalize(text: str) -> str:
    return NOT_ALPHANUMERIC.sub("", text.upper())


def _article_keys(article: str) -> set[str]:
    """The article without separators, and also without its prefix before the first hyphen."""
    keys = {_normalize(article)}
    if PREFIX_SEPARATOR in article:
        keys.add(_normalize(article.split(PREFIX_SEPARATOR, 1)[1]))
    return {key for key in keys if key}
