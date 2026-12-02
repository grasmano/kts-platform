"""Factories, factory calendars, ports and routes (SUP-03, D-62, D-65, D-68): versions with origin
class (D-61), journal, and the recalculation of what a change touches queued (D-47, D-62).

- A **factory** belongs to a manufacturer and carries its defaults of MOQ and order multiple
  (a product's own value wins, SUP-02).
- Its **calendar**: working weekdays and closures, one-time or repeating every year; a version
  holds the whole calendar.
- A **route** — factory → port of loading → port of discharge → warehouse — carries the days of
  each stage. A factory x warehouse pair may have several routes; at most one current, active
  route of a pair is the default (D-68). Making a route the default takes the mark off the
  pair's previous default in the same transaction, journalled as its own new version.
"""

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.modules.supply_planner.domain.calendar import Closure, FactoryCalendar, LeadTime
from app.modules.supply_planner.models import (
    Factory,
    FactoryCalendarVersion,
    FactoryVersion,
    ManufacturerVersion,
    Port,
    PortVersion,
    Route,
    RouteVersion,
)
from app.modules.supply_planner.services import recalc
from app.modules.supply_planner.services.versioning import Outcome, save_version

STAGES: Final = (
    "preparation_days",
    "production_days",
    "to_port_days",
    "sea_days",
    "port_customs_days",
    "to_warehouse_days",
    "receiving_days",
)
MAX_STAGE_DAYS: Final = 365
MAX_CLOSURES: Final = 200

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.factory_saved": (
        "name",
        "manufacturer_id",
        "default_moq",
        "default_multiple",
        "active",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.factory_calendar_saved": (
        "weekdays",
        "closures",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.port_saved": ("name", "code", "active", "origin", "reason", "created"),
    "supply_planner.route_saved": (
        "name",
        "factory_id",
        "port_from_id",
        "port_to_id",
        "warehouse_id",
        "is_default",
        "active",
        *STAGES,
        "origin",
        "reason",
        "created",
    ),
}


class InvalidValue(ValueError):
    """A value the reference refuses; the argument names it for the message."""


@dataclass(frozen=True)
class FactoryValues:
    manufacturer_id: int
    name: str
    default_moq: Decimal | None
    default_multiple: Decimal | None
    active: bool


@dataclass(frozen=True)
class ClosureValues:
    start: date
    end: date
    yearly: bool
    note: str | None


@dataclass(frozen=True)
class PortValues:
    name: str
    code: str | None
    active: bool


@dataclass(frozen=True)
class RouteValues:
    factory_id: int
    port_from_id: int
    port_to_id: int
    warehouse_id: int
    name: str
    is_default: bool
    active: bool
    stages: tuple[int | None, ...]  # in the order of STAGES; None — no data


def _current(db: Session, model: type, link: str) -> list:  # type: ignore[type-arg]
    return list(
        db.scalars(
            select(model)
            .where(model.valid_to.is_(None))  # type: ignore[attr-defined]
            .order_by(model.name, getattr(model, link))  # type: ignore[attr-defined]
        ).all()
    )


def current_factories(db: Session) -> list[FactoryVersion]:
    return _current(db, FactoryVersion, "factory_id")


def current_ports(db: Session) -> list[PortVersion]:
    return _current(db, PortVersion, "port_id")


def current_routes(db: Session) -> list[RouteVersion]:
    return _current(db, RouteVersion, "route_id")


def current_calendars(db: Session) -> dict[int, FactoryCalendarVersion]:
    return {
        row.factory_id: row
        for row in db.scalars(
            select(FactoryCalendarVersion).where(FactoryCalendarVersion.valid_to.is_(None))
        )
    }


def history(db: Session, model: type, limit: int = 50) -> list:  # type: ignore[type-arg]
    return list(
        db.scalars(
            select(model)
            .order_by(model.valid_from.desc(), model.id.desc())  # type: ignore[attr-defined]
            .limit(limit)
        ).all()
    )


def calendar_of(row: FactoryCalendarVersion | None) -> FactoryCalendar | None:
    """The domain calendar of a stored version; None — no calendar set (no data, D-61)."""
    if row is None:
        return None
    return FactoryCalendar(
        frozenset(row.weekdays),
        tuple(
            Closure(date.fromisoformat(c["start"]), date.fromisoformat(c["end"]), c["yearly"])
            for c in row.closures
        ),
    )


def lead_time_of(row: RouteVersion) -> LeadTime:
    days = [getattr(row, name) for name in STAGES]
    return LeadTime(*days)


def _check_amount(value: Decimal | None, name: str) -> None:
    if value is not None and value <= 0:
        raise InvalidValue(name)


def save_factory(
    db: Session,
    actor: Actor,
    factory_id: int | None,
    values: FactoryValues,
    origin: Origin,
    reason: str,
) -> tuple[Outcome, int | None]:
    _check_amount(values.default_moq, "default_moq")
    _check_amount(values.default_multiple, "default_multiple")
    manufacturer = db.scalars(
        select(ManufacturerVersion).where(
            ManufacturerVersion.manufacturer_id == values.manufacturer_id,
            ManufacturerVersion.valid_to.is_(None),
        )
    ).first()
    if manufacturer is None:
        raise InvalidValue("manufacturer")
    outcome, entity_id, _previous = save_version(
        db,
        actor,
        entity_model=Factory,
        version_model=FactoryVersion,
        link="factory_id",
        entity_id=factory_id,
        values={
            "manufacturer_id": values.manufacturer_id,
            "name": values.name,
            "default_moq": values.default_moq,
            "default_multiple": values.default_multiple,
            "active": values.active,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.factory_saved",
        object_type="factory",
        details={
            "name": values.name,
            "manufacturer_id": values.manufacturer_id,
            "default_moq": None if values.default_moq is None else str(values.default_moq),
            "default_multiple": None
            if values.default_multiple is None
            else str(values.default_multiple),
            "active": values.active,
        },
    )
    if outcome == "saved" and entity_id is not None:
        recalc.request(db, actor, recalc.Scope.of_factories([entity_id]), "factory")
    return outcome, entity_id


def _closure_rows(closures: Iterable[ClosureValues]) -> list[dict[str, object]]:
    rows = []
    for c in closures:
        if c.end < c.start:
            raise InvalidValue("closure_order")
        if (c.end - c.start).days > 366:
            raise InvalidValue("closure_length")
        rows.append(
            {
                "start": c.start.isoformat(),
                "end": c.end.isoformat(),
                "yearly": c.yearly,
                "note": c.note or None,
            }
        )
    rows.sort(key=lambda r: (str(r["start"]), str(r["end"]), bool(r["yearly"])))
    if len(rows) > MAX_CLOSURES:
        raise InvalidValue("closure_count")
    return rows


def save_calendar(
    db: Session,
    actor: Actor,
    factory_id: int,
    weekdays: Iterable[int],
    closures: Sequence[ClosureValues],
    origin: Origin,
    reason: str,
) -> Outcome:
    days = sorted(set(weekdays))
    if not days or not set(days) <= set(range(1, 8)):
        raise InvalidValue("weekdays")
    rows = _closure_rows(closures)
    if db.get(Factory, factory_id) is None:
        return "missing"
    outcome, _entity, _previous = save_version(
        db,
        actor,
        entity_model=Factory,
        version_model=FactoryCalendarVersion,
        link="factory_id",
        entity_id=factory_id,
        values={"weekdays": days, "closures": rows},
        origin=origin,
        reason=reason,
        action="supply_planner.factory_calendar_saved",
        object_type="factory",
        details={"weekdays": days, "closures": len(rows)},
    )
    if outcome == "saved":
        recalc.request(db, actor, recalc.Scope.of_factories([factory_id]), "factory_calendar")
    return outcome


def calendar_closures(row: FactoryCalendarVersion | None) -> list[ClosureValues]:
    if row is None:
        return []
    return [
        ClosureValues(
            date.fromisoformat(c["start"]), date.fromisoformat(c["end"]), c["yearly"], c["note"]
        )
        for c in row.closures
    ]


def save_port(
    db: Session,
    actor: Actor,
    port_id: int | None,
    values: PortValues,
    origin: Origin,
    reason: str,
) -> tuple[Outcome, int | None]:
    code = values.code or None
    outcome, entity_id, _previous = save_version(
        db,
        actor,
        entity_model=Port,
        version_model=PortVersion,
        link="port_id",
        entity_id=port_id,
        values={"name": values.name, "code": code, "active": values.active},
        origin=origin,
        reason=reason,
        action="supply_planner.port_saved",
        object_type="port",
        details={"name": values.name, "code": code, "active": values.active},
    )
    if outcome == "saved" and entity_id is not None and port_id is not None:
        # Every route through the port is touched: its lead time may now be read differently.
        routes = [r for r in current_routes(db) if port_id in (r.port_from_id, r.port_to_id)]
        if routes:
            recalc.request(
                db,
                actor,
                recalc.Scope.of_pairs((r.factory_id, r.warehouse_id) for r in routes),
                "port",
            )
    return outcome, entity_id


def _pair_lock(db: Session, factory_id: int, warehouse_id: int) -> None:
    """One default per pair: saves of routes of the same pair go one after the other."""
    digest = hashlib.sha256(f"sp.route_default:{factory_id}:{warehouse_id}".encode()).digest()
    db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": int.from_bytes(digest[:8], "big", signed=True)},
    )


def save_route(
    db: Session,
    actor: Actor,
    route_id: int | None,
    values: RouteValues,
    origin: Origin,
    reason: str,
) -> tuple[Outcome, int | None]:
    if len(values.stages) != len(STAGES):
        raise InvalidValue("stages")
    for days in values.stages:
        if days is not None and not 0 <= days <= MAX_STAGE_DAYS:
            raise InvalidValue("stage_days")
    if values.port_from_id == values.port_to_id:
        raise InvalidValue("same_port")
    for model, link, wanted in (
        (FactoryVersion, "factory_id", values.factory_id),
        (PortVersion, "port_id", values.port_from_id),
        (PortVersion, "port_id", values.port_to_id),
    ):
        found = db.scalars(
            select(model).where(getattr(model, link) == wanted, model.valid_to.is_(None))
        ).first()
        if found is None:
            raise InvalidValue(link.removesuffix("_id"))
    # The catalog through its interface (D-06).
    if values.warehouse_id not in {w.id for w in catalog_read.warehouses(db)}:
        raise InvalidValue("warehouse")
    _pair_lock(db, values.factory_id, values.warehouse_id)
    if route_id is not None and db.get(Route, route_id) is None:
        return "missing", None
    if values.is_default and values.active:
        # Before the new version: the index allows one current default per pair at any moment.
        _take_default_off(db, actor, route_id, values.factory_id, values.warehouse_id, values.name)
    stage_values = dict(zip(STAGES, values.stages, strict=True))
    outcome, entity_id, previous = save_version(
        db,
        actor,
        entity_model=Route,
        version_model=RouteVersion,
        link="route_id",
        entity_id=route_id,
        values={
            "factory_id": values.factory_id,
            "port_from_id": values.port_from_id,
            "port_to_id": values.port_to_id,
            "warehouse_id": values.warehouse_id,
            "name": values.name,
            "is_default": values.is_default and values.active,
            "active": values.active,
            **stage_values,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.route_saved",
        object_type="route",
        details={
            "name": values.name,
            "factory_id": values.factory_id,
            "port_from_id": values.port_from_id,
            "port_to_id": values.port_to_id,
            "warehouse_id": values.warehouse_id,
            "is_default": values.is_default and values.active,
            "active": values.active,
            **stage_values,
        },
    )
    if outcome != "saved" or entity_id is None:
        return outcome, entity_id
    pairs = {(values.factory_id, values.warehouse_id)}
    if previous is not None:
        pairs.add((previous.factory_id, previous.warehouse_id))
    recalc.request(db, actor, recalc.Scope.of_pairs(pairs), "route")
    return outcome, entity_id


def _take_default_off(
    db: Session,
    actor: Actor,
    keep_route_id: int | None,
    factory_id: int,
    warehouse_id: int,
    new_default: str,
) -> None:
    """Take the default mark off every other current route of the pair (D-68: one default)."""
    others = db.scalars(
        select(RouteVersion).where(
            RouteVersion.valid_to.is_(None),
            RouteVersion.factory_id == factory_id,
            RouteVersion.warehouse_id == warehouse_id,
            RouteVersion.is_default.is_(True),
        )
    ).all()
    for other in others:
        if other.route_id == keep_route_id:
            continue
        kept = Origin(other.origin, other.confirmed_by, other.confirmed_on)
        save_version(
            db,
            actor,
            entity_model=Route,
            version_model=RouteVersion,
            link="route_id",
            entity_id=other.route_id,
            values={
                "factory_id": other.factory_id,
                "port_from_id": other.port_from_id,
                "port_to_id": other.port_to_id,
                "warehouse_id": other.warehouse_id,
                "name": other.name,
                "is_default": False,
                "active": other.active,
                **{name: getattr(other, name) for name in STAGES},
            },
            origin=kept,
            reason=f"default moved to route {new_default}"[:256],
            action="supply_planner.route_saved",
            object_type="route",
            details={
                "name": other.name,
                "factory_id": other.factory_id,
                "port_from_id": other.port_from_id,
                "port_to_id": other.port_to_id,
                "warehouse_id": other.warehouse_id,
                "is_default": False,
                "active": other.active,
                **{name: getattr(other, name) for name in STAGES},
            },
        )
