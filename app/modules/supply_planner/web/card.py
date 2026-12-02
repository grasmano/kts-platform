"""The card of a product in a warehouse (WP6 slice 13; SUP-14, SUP-08, SUP-08a, SUP-05, SUP-09,
D-41, SP01): ``supply_planner.view`` to look, ``supply_planner.edit`` to change.

The card shows the pair's current result — the weekly projection, the components P, H, w, S, G,
receipts, the unavoidable deficit apart from the recommendation, the explanation steps — and the
inputs planners change: forecast overrides, confirmed needs and their links to Erply lines,
one-off sales, past outages, manual inbounds of a warehouse without Erply. Every change is saved
as a version, journalled, and recalculates the pair in the same response (D-41); money only with
``financials``.
"""

from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Form, Path, Request
from fastapi.responses import Response
from pydantic import Field, StringConstraints
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import (
    SUPPLY_PLANNER_EDIT,
    SUPPLY_PLANNER_FINANCIALS,
    SUPPLY_PLANNER_VIEW,
)
from app.core.origin import ORIGINS, Origin
from app.integrations.erply import read as erply_read
from app.modules.supply_planner.domain.demand import week_of
from app.modules.supply_planner.services import demand, forecast, needs, sku, supply
from app.modules.supply_planner.services import run as planning_run
from app.modules.supply_planner.web.planning import navigation
from app.modules.supply_planner.web.reference import (
    _OriginFields,
    business_today,
    notice_of,
    origin_of,
    render,
)

router = APIRouter(prefix="/supply-planner/sku")

Viewer = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_VIEW))]
Planner = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_EDIT))]
Id = Annotated[int, Path(ge=1, le=2**63 - 1)]
Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
Amount = Annotated[str, Field(max_length=24, pattern=r"^-?\d{1,12}([.,]\d{1,6})?$")]
Erply = Annotated[int, Field(ge=1, le=2**63 - 1)]
LAST_HISTORY_WEEKS: Final = 26


class OverrideForm(_OriginFields):
    first_day: Day
    last_day: Day
    kind: Annotated[str, Field(pattern=r"^(value|units|percent)$")]
    amount: Amount


class OverrideOffForm(_OriginFields):
    override_id: Erply


class NeedForm(_OriginFields):
    day: Day
    quantity: Amount
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=128)]


class LinkForm(_OriginFields):
    need_id: Erply
    document_id: Erply
    stable_row_id: Erply
    quantity: Amount


class OutageForm(_OriginFields):
    start: Day
    end: Day


class OneOffForm(_OriginFields):
    document_id: Erply
    stable_row_id: Erply
    one_off: bool = False


class InboundForm(_OriginFields):
    day: Day
    quantity: Amount


def _pair(
    db: Session, product_id: int, warehouse_id: int
) -> tuple[catalog_read.ProductFacts, catalog_read.WarehouseFacts] | None:
    product = next((p for p in sku.module_products(db) if p.id == product_id), None)
    warehouse = next((w for w in sku.planning_warehouses(db) if w.id == warehouse_id), None)
    return None if product is None or warehouse is None else (product, warehouse)


def card(
    request: Request,
    db: Session,
    auth: AuthContext,
    product_id: int,
    warehouse_id: int,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
) -> Response:
    pair = _pair(db, product_id, warehouse_id)
    if pair is None:
        return render(request, "sp_card_missing.html", 404, nav=navigation(auth))
    product, warehouse = pair
    current = next(
        (
            r
            for r in planning_run.current_results(db)
            if (r.product_id, r.warehouse_id) == (product_id, warehouse_id)
        ),
        None,
    )
    history: list[Any] = []
    if current is not None and current.inputs:
        history = list(current.inputs["forecast"]["history"])[-LAST_HISTORY_WEEKS:]
    found_needs = needs.current_needs(db, product_id, warehouse_id)
    return render(
        request,
        "sp_card.html",
        status_code,
        product=product,
        warehouse=warehouse,
        current=current,
        r=current.result if current is not None else None,
        history=history,
        overrides=forecast.current_overrides(db, product_id, warehouse_id),
        needs=found_needs,
        links=needs.current_links(db, [n.confirmed_need_id for n in found_needs]),
        outages=demand.current_outages(db, product_id, warehouse_id),
        inbounds=supply.current_inbounds(db, product_id, warehouse_id),
        manual_warehouse=warehouse.source_system != "erply",
        financials=auth.has(SUPPLY_PLANNER_FINANCIALS),
        can_edit=auth.has(SUPPLY_PLANNER_EDIT),
        origins=ORIGINS,
        today=business_today().isoformat(),
        nav=navigation(auth),
        error=error,
        notice=notice,
    )


@router.get("/{product_id}/{warehouse_id}")
def card_page(request: Request, db: DB, auth: Viewer, product_id: Id, warehouse_id: Id) -> Response:
    return card(request, db, auth, product_id, warehouse_id)


def number(text: str) -> Decimal:
    try:
        return Decimal(text.replace(",", "."))
    except InvalidOperation:
        raise ValueError("number") from None


def _change(
    request: Request,
    db: Session,
    auth: AuthContext,
    product_id: int,
    warehouse_id: int,
    data: _OriginFields,
    save: "Any",
) -> Response:
    """Save a change, then recalculate the pair in the same response (D-41)."""
    pair = _pair(db, product_id, warehouse_id)
    if pair is None:
        return render(request, "sp_card_missing.html", 404, nav=navigation(auth))
    origin: Origin | None = origin_of(data)
    if origin is None:
        return card(
            request,
            db,
            auth,
            product_id,
            warehouse_id,
            422,
            error="supply_planner.ui.source_required",
        )
    try:
        outcome = save(origin)
    except ValueError as exc:
        name = str(exc.args[0]) if exc.args else "form"
        return card(
            request,
            db,
            auth,
            product_id,
            warehouse_id,
            422,
            error=f"supply_planner.ui.invalid.card_{name}",
        )
    if outcome == "missing":
        return card(
            request, db, auth, product_id, warehouse_id, 404, error="supply_planner.ui.not_found"
        )
    if outcome == "saved":
        planning_run.recalculate_pair(db, *pair)
    return card(request, db, auth, product_id, warehouse_id, notice=notice_of(outcome))


@router.post("/{product_id}/{warehouse_id}/overrides")
def add_override(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[OverrideForm, Form()],
) -> Response:
    def save(origin: Origin) -> str:
        return forecast.save_override(
            db,
            auth.actor(request),
            None,
            product_id,
            warehouse_id,
            week_of(date.fromisoformat(data.first_day)),
            week_of(date.fromisoformat(data.last_day)),
            data.kind,
            number(data.amount),
            True,
            origin,
            data.reason,
        )

    return _change(request, db, auth, product_id, warehouse_id, data, save)


@router.post("/{product_id}/{warehouse_id}/overrides/off")
def take_override_off(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[OverrideOffForm, Form()],
) -> Response:
    def save(origin: Origin) -> str:
        found = next(
            (
                o
                for o in forecast.current_overrides(db, product_id, warehouse_id)
                if o.override_id == data.override_id
            ),
            None,
        )
        if found is None:
            return "missing"
        return forecast.save_override(
            db,
            auth.actor(request),
            found.override_id,
            product_id,
            warehouse_id,
            found.first_week,
            found.last_week,
            found.kind,
            found.amount,
            False,
            origin,
            data.reason,
        )

    return _change(request, db, auth, product_id, warehouse_id, data, save)


@router.post("/{product_id}/{warehouse_id}/needs")
def add_need(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[NeedForm, Form()],
) -> Response:
    def save(origin: Origin) -> str:
        return needs.save_need(
            db,
            auth.actor(request),
            None,
            product_id,
            warehouse_id,
            week_of(date.fromisoformat(data.day)),
            number(data.quantity),
            data.source,
            True,
            origin,
            data.reason,
        )

    return _change(request, db, auth, product_id, warehouse_id, data, save)


@router.post("/{product_id}/{warehouse_id}/links")
def link_line(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[LinkForm, Form()],
) -> Response:
    def save(origin: Origin) -> str:
        mine = {n.confirmed_need_id for n in needs.current_needs(db, product_id, warehouse_id)}
        if data.need_id not in mine:
            return "missing"
        return needs.save_link(
            db,
            auth.actor(request),
            None,
            data.need_id,
            data.document_id,
            data.stable_row_id,
            number(data.quantity),
            True,
            origin,
            data.reason,
        )

    return _change(request, db, auth, product_id, warehouse_id, data, save)


@router.post("/{product_id}/{warehouse_id}/outages")
def add_outage(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[OutageForm, Form()],
) -> Response:
    def save(origin: Origin) -> str:
        return demand.save_outage(
            db,
            auth.actor(request),
            None,
            product_id,
            warehouse_id,
            date.fromisoformat(data.start),
            date.fromisoformat(data.end),
            True,
            origin,
            data.reason,
            business_today(),
        )

    return _change(request, db, auth, product_id, warehouse_id, data, save)


@router.post("/{product_id}/{warehouse_id}/one-off")
def mark_one_off(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[OneOffForm, Form()],
) -> Response:
    def save(origin: Origin) -> str:
        # Only a line of this product in this warehouse can be marked from its card.
        pair = _pair(db, product_id, warehouse_id)
        line = erply_read.sales_row(db, data.document_id, data.stable_row_id)
        if (
            pair is None
            or line is None
            or line.product_external_id != pair[0].external_id
            or pair[1].source_system != "erply"
            or line.warehouse_external_id != pair[1].external_id
        ):
            return "missing"
        return demand.mark_line(
            db,
            auth.actor(request),
            data.document_id,
            data.stable_row_id,
            data.one_off,
            origin,
            data.reason,
        )

    return _change(request, db, auth, product_id, warehouse_id, data, save)


@router.post("/{product_id}/{warehouse_id}/inbounds")
def add_inbound(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[InboundForm, Form()],
) -> Response:
    def save(origin: Origin) -> str:
        return supply.save_inbound(
            db,
            auth.actor(request),
            None,
            product_id,
            warehouse_id,
            date.fromisoformat(data.day),
            number(data.quantity),
            True,
            origin,
            data.reason,
        )

    return _change(request, db, auth, product_id, warehouse_id, data, save)
