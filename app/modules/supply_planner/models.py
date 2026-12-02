"""Supply Planner reference data (WP5, WP6; D-62, D-65, D-68, D-69): manufacturers, container
types, factories with their calendars, ports, routes; the recalculation queue.

Each is a stable entity with versions: a change closes the current version (``valid_to``) and adds
a new one with its author, reason and origin class (D-61). Nothing is listed in code: no
manufacturer, brand or container is a constant (D-62, D-65).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.types import StrictNumeric, UTCDateTime, utc_now

SCHEMA: Final = "supply_planner"


class _Entity:
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class _Version:
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    origin: Mapped[str] = mapped_column(String(16))
    # "Confirmed by KTS": who in KTS confirmed it and on what date (D-49, D-61).
    confirmed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    confirmed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    reason: Mapped[str] = mapped_column(String(256))
    valid_from: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    valid_to: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_by_login: Mapped[str] = mapped_column(String(64))


class Manufacturer(_Entity, Base):
    __tablename__ = "manufacturer"
    __table_args__ = ({"schema": SCHEMA},)


class ManufacturerVersion(_Version, Base):
    """A manufacturer as set at one time: its Erply brands and suppliers (D-65). A product
    belongs to it by brand or supplier; ``in_module`` puts it in the module's set."""

    __tablename__ = "manufacturer_version"
    __table_args__ = (
        Index(
            "uq_manufacturer_version_current",
            "manufacturer_id",
            unique=True,
            postgresql_where=text("valid_to IS NULL"),
        ),
        {"schema": SCHEMA},
    )

    manufacturer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.manufacturer.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(128))
    in_module: Mapped[bool] = mapped_column(Boolean)
    brand_external_ids: Mapped[list[int]] = mapped_column(JSONB, default=list)
    supplier_external_ids: Mapped[list[int]] = mapped_column(JSONB, default=list)


class ContainerType(_Entity, Base):
    __tablename__ = "container_type"
    __table_args__ = ({"schema": SCHEMA},)


class ContainerTypeVersion(_Version, Base):
    """A container type as set at one time (Q-27, D-36, D-68): usable volume and payload."""

    __tablename__ = "container_type_version"
    __table_args__ = (
        Index(
            "uq_container_type_version_current",
            "container_type_id",
            unique=True,
            postgresql_where=text("valid_to IS NULL"),
        ),
        {"schema": SCHEMA},
    )

    container_type_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.container_type.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(64))
    volume_m3: Mapped[Decimal] = mapped_column(StrictNumeric(10, 3))
    max_weight_kg: Mapped[Decimal] = mapped_column(StrictNumeric(10, 1))
    constraints: Mapped[str | None] = mapped_column(String(256), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean)


def _current_index(name: str, column: str) -> Index:
    return Index(
        f"uq_{name}_current", column, unique=True, postgresql_where=text("valid_to IS NULL")
    )


class Factory(_Entity, Base):
    __tablename__ = "factory"
    __table_args__ = ({"schema": SCHEMA},)


class FactoryVersion(_Version, Base):
    """A factory of a manufacturer (D-62, D-65) with its defaults of MOQ and order multiple; a
    product's own value wins (SUP-02, Q-24)."""

    __tablename__ = "factory_version"
    __table_args__ = (_current_index("factory_version", "factory_id"), {"schema": SCHEMA})

    factory_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.factory.id"), index=True
    )
    manufacturer_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.manufacturer.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(128))
    default_moq: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    default_multiple: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean)


class FactoryCalendarVersion(_Version, Base):
    """The whole calendar of a factory at one time (SUP-03, Q-26): working ISO weekdays and
    closures ``{"start", "end", "yearly", "note"}``, dates as ISO text, both ends included."""

    __tablename__ = "factory_calendar_version"
    __table_args__ = (_current_index("factory_calendar_version", "factory_id"), {"schema": SCHEMA})

    factory_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.factory.id"), index=True
    )
    weekdays: Mapped[list[int]] = mapped_column(JSONB)
    closures: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list)


class Port(_Entity, Base):
    __tablename__ = "port"
    __table_args__ = ({"schema": SCHEMA},)


class PortVersion(_Version, Base):
    """A port: only a point of a route (D-62; port calendars are outside V1)."""

    __tablename__ = "port_version"
    __table_args__ = (_current_index("port_version", "port_id"), {"schema": SCHEMA})

    port_id: Mapped[int] = mapped_column(BigInteger, ForeignKey(f"{SCHEMA}.port.id"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean)


class Route(_Entity, Base):
    __tablename__ = "route"
    __table_args__ = ({"schema": SCHEMA},)


class RouteVersion(_Version, Base):
    """Factory → port of loading → port of discharge → warehouse, with the days of each stage
    (SUP-03; ``None`` — no data). Several routes per factory x warehouse pair, at most one current
    active default (D-68)."""

    __tablename__ = "route_version"
    __table_args__ = (
        _current_index("route_version", "route_id"),
        Index(
            "uq_route_version_default",
            "factory_id",
            "warehouse_id",
            unique=True,
            postgresql_where=text("valid_to IS NULL AND is_default"),
        ),
        {"schema": SCHEMA},
    )

    route_id: Mapped[int] = mapped_column(BigInteger, ForeignKey(f"{SCHEMA}.route.id"), index=True)
    factory_id: Mapped[int] = mapped_column(BigInteger, ForeignKey(f"{SCHEMA}.factory.id"))
    port_from_id: Mapped[int] = mapped_column(BigInteger, ForeignKey(f"{SCHEMA}.port.id"))
    port_to_id: Mapped[int] = mapped_column(BigInteger, ForeignKey(f"{SCHEMA}.port.id"))
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )
    name: Mapped[str] = mapped_column(String(128))
    is_default: Mapped[bool] = mapped_column(Boolean)
    active: Mapped[bool] = mapped_column(Boolean)
    # Factory stages in the factory's working days; the rest in calendar days (Q-26, D-70).
    preparation_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    production_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_port_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sea_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    port_customs_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    to_warehouse_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    receiving_days: Mapped[int | None] = mapped_column(Integer, nullable=True)


class RecalcRequest(Base):
    """A queued recalculation (D-47, D-62): ``scope`` in the canonical form of ``recalc.Scope``;
    a pending request (``done_at`` empty) of the same scope is reused."""

    __tablename__ = "recalc_request"
    __table_args__ = (
        Index("ix_recalc_request_pending", "id", postgresql_where=text("done_at IS NULL")),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scope: Mapped[dict[str, Any]] = mapped_column(JSONB)
    cause: Mapped[str] = mapped_column(String(32))
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime())
    requested_by_login: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
