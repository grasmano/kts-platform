"""The export of an approved order to XLSX for creating the PO in Erply by hand (WP7 slice 7;
ORD-07, D-46, D-68, O08). Nothing is written to Erply (D-05).

One row per line: the order number, the product's Erply id and code, its name, the quantity, the
warehouse, the ETA, and the assumptions the line rests on — the rules its current calculation
uses that nobody confirmed or chose (D-49, D-61). With ``financials``: the price, its currency,
the estimated cost and the line's freight; a last row carries the order's freight total. No
value is substituted: an unknown one is left empty and named ("no data"). Every text cell that
starts like a formula is neutralised (``core.files.safe_cell``). The format is an assumption
until KTS answers Q-20; exporting again gives the same number — it is the order's.
"""

from dataclasses import dataclass
from typing import Any, Final

from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.config import Language
from app.core.files import xlsx_bytes
from app.core.i18n import translate
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.services import order_cost, order_origin, orders, rules, sku
from app.modules.supply_planner.services import run as planning_run

EXPORTABLE: Final = frozenset({domain.APPROVED, domain.ORDERED, domain.SHIPPED, domain.RECEIVED})
HEADER: Final = (
    "number",
    "erply_id",
    "code",
    "name",
    "quantity",
    "warehouse",
    "eta",
    "assumptions",
    "origin",
)
MONEY: Final = ("price", "currency", "cost", "freight", "freight_currency")


@dataclass(frozen=True)
class Export:
    filename: str
    content: bytes


class NotExportable(ValueError):
    """Only an approved order (or one that went further) is exported."""


def _text(key: str, language: Language) -> str:
    return translate(f"supply_planner.ui.export.{key}", language)


def export(db: Session, order: orders.Order, financials: bool, language: Language) -> Export:
    if order.state.status not in EXPORTABLE:
        raise NotExportable(order.state.status)
    products = {p.id: p for p in sku.module_products(db)}
    warehouse = next((w for w in catalog_read.warehouses(db) if w.id == order.warehouse_id), None)
    states = rules.current(db)
    cost = order_cost.cost(db, order) if financials else None
    no_data = translate("supply_planner.ui.no_data", language)
    header = [_text(h, language) for h in HEADER] + (
        [_text(h, language) for h in MONEY] if financials else []
    )
    rows: list[list[Any]] = []
    classes = order_origin.origins(db, order)

    def klass(value: str) -> str:
        return translate(f"supply_planner.ui.order.class.{value}", language)

    for line in order.state.lines:
        product = products.get(line.product)
        origin = classes[line.product]
        result = planning_run.current_result(db, line.product, order.warehouse_id)
        used = list((result.result or {}).get("rules_used", [])) if result is not None else []
        assumed = rules.assumptions(states, used)
        row: list[Any] = [
            order.number,
            product.external_id if product else None,
            (product.code if product else None) or "",
            product.name if product else "",
            line.quantity,
            warehouse.name if warehouse else "",
            order.state.eta.isoformat() if order.state.eta else no_data,
            "; ".join(f"{code} ({states[code].definition.question})" for code in assumed),
            f"MOQ: {klass(origin.moq)}; {_text('multiple', language)}: {klass(origin.multiple)}; "
            f"{_text('lead_time', language)}: {klass(origin.lead_time)}; "
            f"{_text('package', language)}: {klass(origin.package)}",
        ]
        if cost is not None:
            found = next((c for c in cost.lines if c.product == line.product), None)
            price = (
                found.goods / line.quantity
                if found is not None and found.goods is not None and line.quantity
                else None
            )
            row += [
                price if price is not None else no_data,
                (found.currency if found else None) or "",
                found.goods if found is not None and found.goods is not None else no_data,
                found.freight if found is not None and found.freight is not None else no_data,
                cost.freight.currency or "",
            ]
        rows.append(row)
    if cost is not None:
        total: list[Any] = [order.number, None, "", _text("freight_total", language)] + [""] * 5
        total += [
            "",
            "",
            "",
            cost.freight.total if cost.freight.total is not None else no_data,
            cost.freight.currency or "",
        ]
        rows.append(total)
    return Export(f"{order.number}.xlsx", xlsx_bytes(header, rows, order.number))
