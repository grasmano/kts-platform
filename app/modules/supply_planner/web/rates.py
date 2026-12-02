"""Rates screen (WP6 slice 3; SUP-17, SUP-18, D-51, D-68): freight rates, the holding rate and
exchange rates to EUR. Financial: the route's access rule is ``supply_planner.financials`` and the
module administrator's permission is checked as well (one access marker per route, S01); a
refusal is journalled like any other.
"""

from datetime import date
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import Field, StringConstraints
from sqlalchemy.orm import Session

from app.core.auth.deps import DB, AuthContext, Forbidden, Write, require
from app.core.auth.permissions import SUPPLY_PLANNER_ADMIN, SUPPLY_PLANNER_FINANCIALS
from app.core.origin import ORIGINS
from app.modules.supply_planner import RATES_PATH
from app.modules.supply_planner.services import logistics, rates, recalc
from app.modules.supply_planner.services import reference as reference_service
from app.modules.supply_planner.services.sku import parse_decimal
from app.modules.supply_planner.web.reference import (
    EntityId,
    _OriginFields,
    business_today,
    form_of,
    notice_of,
    origin_of,
    render,
)

router = APIRouter(prefix="/supply-planner/admin")

Financials = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_FINANCIALS))]


def financial_administrator(request: Request, auth: Financials) -> AuthContext:
    """The module administrator's permission on top of the route's access rule (financials).
    The routes read their form with ``form_of`` declared after this dependency: the body is
    parsed only once both permissions are checked, so a refusal never depends on the form,
    a malformed one included (review WP6)."""
    if not auth.has(SUPPLY_PLANNER_ADMIN):
        raise Forbidden(SUPPLY_PLANNER_ADMIN, auth.actor(request))
    return auth


FinancialAdmin = Annotated[AuthContext, Depends(financial_administrator)]
# No more places than the column keeps (SECURITY_BASELINE §8): a value is refused with 422 by the
# form, never cut or failed by the database.
FreightAmount = Annotated[str, Field(max_length=24, pattern=r"^\d{1,12}([.,]\d{1,2})?$")]  # 18,2
Percent = Annotated[str, Field(max_length=12, pattern=r"^\d{1,4}([.,]\d{1,3})?$")]  # 7,3
EurRate = Annotated[str, Field(max_length=24, pattern=r"^\d{1,10}([.,]\d{1,8})?$")]  # 18,8
Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
OptionalDay = Annotated[str, Field(pattern=r"^(|\d{4}-\d{2}-\d{2})$")]
Currency = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=3)]
PositiveId = Annotated[int, Field(ge=1, le=2**63 - 1)]
NOTICES: Final = {"rate_added": "supply_planner.ui.rate_added"}


class RateForm(_OriginFields):
    freight_rate_id: EntityId = 0
    route_id: PositiveId
    container_type_id: PositiveId
    period_start: Day
    period_end: OptionalDay = ""
    amount: FreightAmount
    currency: Currency
    includes: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] = ""
    active: bool = False


class HoldingForm(_OriginFields):
    percent_a_year: Percent


class ExchangeForm(_OriginFields):
    currency: Currency
    eur_per_unit: EurRate


def page(
    request: Request,
    db: Session,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
) -> Response:
    routes = logistics.current_routes(db)
    containers = reference_service.current_container_types(db)
    return render(
        request,
        "planner_rates.html",
        status_code,
        db=db,
        rates=rates.current_rates(db),
        routes=routes,
        route_names={r.route_id: r.name for r in routes},
        containers=containers,
        container_names={c.container_type_id: c.name for c in containers},
        holding=rates.holding_rate(db),
        exchange=rates.exchange_rates(db),
        pending=recalc.pending(db),
        origins=ORIGINS,
        today=business_today().isoformat(),
        error=error,
        notice=notice,
    )


@router.get("/rates")
def rates_page(
    request: Request, db: DB, auth: FinancialAdmin, notice: str | None = None
) -> Response:
    return page(request, db, notice=NOTICES.get(notice or ""))


@router.post("/rates/freight")
def save_freight_rate(
    request: Request,
    db: DB,
    auth: FinancialAdmin,
    _w: Write,
    data: Annotated[RateForm, Depends(form_of(RateForm))],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return page(request, db, 422, error="supply_planner.ui.source_required")
    try:
        value = parse_decimal(data.amount)
        assert value is not None  # the pattern requires a number
        outcome = rates.save_rate(
            db,
            auth.actor(request),
            data.freight_rate_id or None,
            rates.RateValues(
                data.route_id,
                data.container_type_id,
                date.fromisoformat(data.period_start),
                date.fromisoformat(data.period_end) if data.period_end else None,
                value,
                data.currency.upper(),
                data.includes or None,
                data.active,
            ),
            origin,
            data.reason,
        )
    except rates.InvalidValue as exc:
        return page(request, db, 422, error=f"supply_planner.ui.invalid.rate_{exc.args[0]}")
    except ValueError:
        return page(request, db, 422, error="supply_planner.ui.invalid.rate_period")
    if outcome == "missing":
        return page(request, db, 404, error="supply_planner.ui.not_found")
    if data.freight_rate_id == 0:
        return RedirectResponse(f"{RATES_PATH}?notice=rate_added", status_code=303)
    return page(request, db, notice=notice_of(outcome))


@router.post("/rates/holding")
def save_holding_rate(
    request: Request,
    db: DB,
    auth: FinancialAdmin,
    _w: Write,
    data: Annotated[HoldingForm, Depends(form_of(HoldingForm))],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return page(request, db, 422, error="supply_planner.ui.source_required")
    value = parse_decimal(data.percent_a_year)
    assert value is not None
    try:
        outcome = rates.save_holding_rate(db, auth.actor(request), value, origin, data.reason)
    except rates.InvalidValue:
        return page(request, db, 422, error="supply_planner.ui.invalid.rate_percent")
    return page(request, db, notice=notice_of(outcome))


@router.post("/rates/exchange")
def save_exchange_rate(
    request: Request,
    db: DB,
    auth: FinancialAdmin,
    _w: Write,
    data: Annotated[ExchangeForm, Depends(form_of(ExchangeForm))],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return page(request, db, 422, error="supply_planner.ui.source_required")
    value = parse_decimal(data.eur_per_unit)
    assert value is not None
    try:
        outcome = rates.save_exchange_rate(
            db, auth.actor(request), data.currency.upper(), value, origin, data.reason
        )
    except rates.InvalidValue as exc:
        return page(request, db, 422, error=f"supply_planner.ui.invalid.rate_{exc.args[0]}")
    return page(request, db, notice=notice_of(outcome))
