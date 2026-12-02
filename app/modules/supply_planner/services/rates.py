"""Freight rates, the holding rate and exchange rates to EUR (WP6 slice 3; SUP-17, SUP-18, D-51,
D-68, Q-34, Q-36): versions with origin class, reason and author (D-61, D-62).

All three are financial (SECURITY_BASELINE §5): the screen needs ``supply_planner.financials``,
and the journal records what changed, never an amount or a percentage. Periods of current active
rates of one route x container type never overlap: the overlap is refused, not resolved.
"""

import hashlib
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.core.types import utc_now
from app.modules.supply_planner.domain.freight import Rate, overlaps
from app.modules.supply_planner.models import (
    ContainerTypeVersion,
    ExchangeRate,
    ExchangeRateVersion,
    FreightRate,
    FreightRateVersion,
    HoldingRate,
    HoldingRateVersion,
    RouteVersion,
)
from app.modules.supply_planner.services import recalc
from app.modules.supply_planner.services.versioning import Outcome, current_version, save_version

MAX_AMOUNT: Final = Decimal("10000000")

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.freight_rate_saved": (
        "route_id",
        "container_type_id",
        "period_start",
        "period_end",
        "currency",
        "active",
        "amount_changed",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.holding_rate_saved": ("origin", "reason", "created"),
    "supply_planner.exchange_rate_saved": ("currency", "origin", "reason", "created"),
}


class InvalidValue(ValueError):
    """A refused value; the argument names it for the message."""


@dataclass(frozen=True)
class RateValues:
    route_id: int
    container_type_id: int
    period_start: date
    period_end: date | None
    amount: Decimal
    currency: str
    includes: str | None
    active: bool


def valid_currency(code: str) -> bool:
    return len(code) == 3 and code.isascii() and code.isalpha() and code.isupper()


def current_rates(db: Session) -> list[FreightRateVersion]:
    return list(
        db.scalars(
            select(FreightRateVersion)
            .where(FreightRateVersion.valid_to.is_(None))
            .order_by(
                FreightRateVersion.route_id,
                FreightRateVersion.container_type_id,
                FreightRateVersion.period_start,
            )
        ).all()
    )


def domain_rates(db: Session) -> list[Rate]:
    """Current active rates as the calculation reads them."""
    return domain_rates_of([r for r in current_rates(db) if r.active])


def domain_rates_of(rows: list[FreightRateVersion]) -> list[Rate]:
    """The calculation's rates from versions already read: the snapshot names those versions."""
    return [
        Rate(r.route_id, r.container_type_id, r.period_start, r.period_end, r.amount, r.currency)
        for r in rows
    ]


def holding_rate(db: Session) -> HoldingRateVersion | None:
    entity = db.scalars(select(HoldingRate.id).order_by(HoldingRate.id)).first()
    return (
        None
        if entity is None
        else current_version(db, HoldingRateVersion, "holding_rate_id", entity)
    )


def exchange_rates(db: Session) -> dict[str, ExchangeRateVersion]:
    rows = db.execute(
        select(ExchangeRate.currency, ExchangeRateVersion)
        .join(ExchangeRateVersion, ExchangeRateVersion.exchange_rate_id == ExchangeRate.id)
        .where(ExchangeRateVersion.valid_to.is_(None))
        .order_by(ExchangeRate.currency)
    ).all()
    return {currency: version for currency, version in rows}


def _lock(db: Session, route_id: int, container_type_id: int) -> None:
    """Saves of rates of one route and container type go one after the other: the overlap check
    and the save see the same periods."""
    digest = hashlib.sha256(f"sp.freight_rate:{route_id}:{container_type_id}".encode()).digest()
    db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": int.from_bytes(digest[:8], "big", signed=True)},
    )


def save_rate(
    db: Session,
    actor: Actor,
    rate_id: int | None,
    values: RateValues,
    origin: Origin,
    reason: str,
) -> Outcome:
    if not Decimal(0) < values.amount < MAX_AMOUNT:
        raise InvalidValue("amount")
    if not valid_currency(values.currency):
        raise InvalidValue("currency")
    if values.period_end is not None and values.period_end < values.period_start:
        raise InvalidValue("period")
    route = current_version(db, RouteVersion, "route_id", values.route_id)
    if route is None:
        raise InvalidValue("route")
    if (
        current_version(db, ContainerTypeVersion, "container_type_id", values.container_type_id)
        is None
    ):
        raise InvalidValue("container_type")
    _lock(db, values.route_id, values.container_type_id)
    if values.active:
        mine = Rate(
            values.route_id,
            values.container_type_id,
            values.period_start,
            values.period_end,
            values.amount,
            values.currency,
        )
        for other in current_rates(db):
            if other.freight_rate_id == rate_id or not other.active:
                continue
            theirs = Rate(
                other.route_id,
                other.container_type_id,
                other.period_start,
                other.period_end,
                other.amount,
                other.currency,
            )
            if overlaps(mine, theirs):
                raise InvalidValue("overlap")
    previous = (
        current_version(db, FreightRateVersion, "freight_rate_id", rate_id)
        if rate_id is not None
        else None
    )
    outcome, _entity, _previous = save_version(
        db,
        actor,
        entity_model=FreightRate,
        version_model=FreightRateVersion,
        link="freight_rate_id",
        entity_id=rate_id,
        values={
            "route_id": values.route_id,
            "container_type_id": values.container_type_id,
            "period_start": values.period_start,
            "period_end": values.period_end,
            "amount": values.amount,
            "currency": values.currency,
            "includes": values.includes or None,
            "active": values.active,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.freight_rate_saved",
        object_type="freight_rate",
        details={
            "route_id": values.route_id,
            "container_type_id": values.container_type_id,
            "period_start": values.period_start.isoformat(),
            "period_end": values.period_end.isoformat() if values.period_end else None,
            "currency": values.currency,
            "active": values.active,
            # The amount is financial: only that it changed (SECURITY_BASELINE §5).
            "amount_changed": previous is None or previous.amount != values.amount,
        },
    )
    if outcome == "saved":
        pairs = {(route.factory_id, route.warehouse_id)}
        if previous is not None and previous.route_id != values.route_id:
            before = current_version(db, RouteVersion, "route_id", previous.route_id)
            if before is not None:
                pairs.add((before.factory_id, before.warehouse_id))
        recalc.request(db, actor, recalc.Scope.of_pairs(pairs), "freight_rate")
    return outcome


def save_holding_rate(
    db: Session, actor: Actor, percent: Decimal, origin: Origin, reason: str
) -> Outcome:
    if not Decimal(0) <= percent <= Decimal(100):
        raise InvalidValue("percent")
    # The one row of the module, made atomically: two first saves at once find the same row (the
    # database keeps it one, uq_holding_rate_one), and the entity lock orders their versions.
    db.execute(insert(HoldingRate).values(created_at=utc_now()).on_conflict_do_nothing())
    entity = db.scalars(select(HoldingRate.id)).one()
    outcome, _entity, _previous = save_version(
        db,
        actor,
        entity_model=HoldingRate,
        version_model=HoldingRateVersion,
        link="holding_rate_id",
        entity_id=entity,
        values={"percent_a_year": percent},
        origin=origin,
        reason=reason,
        action="supply_planner.holding_rate_saved",
        object_type="holding_rate",
        details={},
    )
    if outcome == "saved":
        recalc.request(db, actor, recalc.Scope.all(), "holding_rate")
    return outcome


def save_exchange_rate(
    db: Session, actor: Actor, currency: str, eur_per_unit: Decimal, origin: Origin, reason: str
) -> Outcome:
    if not valid_currency(currency) or currency == "EUR":
        raise InvalidValue("currency")
    if not Decimal(0) < eur_per_unit < MAX_AMOUNT:
        raise InvalidValue("eur_per_unit")
    entity = db.scalars(select(ExchangeRate).where(ExchangeRate.currency == currency)).first()
    if entity is None:
        entity = ExchangeRate(currency=currency)
        db.add(entity)
        db.flush()
    outcome, _entity, _previous = save_version(
        db,
        actor,
        entity_model=ExchangeRate,
        version_model=ExchangeRateVersion,
        link="exchange_rate_id",
        entity_id=entity.id,
        values={"eur_per_unit": eur_per_unit},
        origin=origin,
        reason=reason,
        action="supply_planner.exchange_rate_saved",
        object_type="exchange_rate",
        details={"currency": currency},
    )
    if outcome == "saved":
        recalc.request(db, actor, recalc.Scope.all(), "exchange_rate")
    return outcome
