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
    UniqueConstraint,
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
    # The run that took the request (review WP6): a change made while that run is going makes a
    # new request instead of joining one the run will close.
    run_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.planning_run.id", ondelete="SET NULL"), nullable=True
    )


class Sku(_Entity, Base):
    """A product of the catalogue as planned (SUP-02): one per product."""

    __tablename__ = "sku"
    __table_args__ = ({"schema": SCHEMA},)

    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT"), unique=True
    )


class SkuVersion(_Version, Base):
    """Planning parameters of a product (SUP-02, Q-24, Q-27); ``None`` — no data, nothing is
    substituted. The price is financial: shown and changed only with ``financials``."""

    __tablename__ = "sku_version"
    __table_args__ = (_current_index("sku_version", "sku_id"), {"schema": SCHEMA})

    sku_id: Mapped[int] = mapped_column(BigInteger, ForeignKey(f"{SCHEMA}.sku.id"), index=True)
    factory_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.factory.id"), nullable=True
    )
    purchase_price: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    moq: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    order_multiple: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    pack_volume_m3: Mapped[Decimal | None] = mapped_column(StrictNumeric(12, 6), nullable=True)
    pack_weight_kg: Mapped[Decimal | None] = mapped_column(StrictNumeric(12, 3), nullable=True)
    analog_product_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT"), nullable=True
    )
    analog_coefficient: Mapped[Decimal | None] = mapped_column(StrictNumeric(8, 4), nullable=True)
    lifecycle: Mapped[str] = mapped_column(String(16))


class SkuWarehouse(_Entity, Base):
    """A product in a planning warehouse: the key of the parameters of that pair."""

    __tablename__ = "sku_warehouse"
    __table_args__ = (
        UniqueConstraint("product_id", "warehouse_id"),
        {"schema": SCHEMA},
    )

    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )


class SkuWarehouseVersion(_Version, Base):
    """Parameters of a product in a warehouse (SUP-02, SUP-07, SUP-11, D-13, D-14): sales start,
    minimum reserve in units or weeks of cover, growth in % a year, manual monthly seasonality
    (12 coefficients as text, January first) and a manual weight ``w``; ``None`` — not set."""

    __tablename__ = "sku_warehouse_version"
    __table_args__ = (
        _current_index("sku_warehouse_version", "sku_warehouse_id"),
        {"schema": SCHEMA},
    )

    sku_warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.sku_warehouse.id"), index=True
    )
    sales_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    reserve_kind: Mapped[str | None] = mapped_column(String(8), nullable=True)
    reserve_value: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    growth_pct: Mapped[Decimal | None] = mapped_column(StrictNumeric(8, 3), nullable=True)
    seasonality: Mapped[list[str] | None] = mapped_column(JSONB, nullable=True)
    blend_weight: Mapped[Decimal | None] = mapped_column(StrictNumeric(5, 4), nullable=True)


class FreightRate(_Entity, Base):
    __tablename__ = "freight_rate"
    __table_args__ = ({"schema": SCHEMA},)


class FreightRateVersion(_Version, Base):
    """A freight rate of a route x container type over a period, both ends included, an open end
    until further notice (SUP-17, D-68, Q-34). Financial: shown and changed only with
    ``financials``; the journal never holds the amount. Current active periods of one route and
    container type never overlap."""

    __tablename__ = "freight_rate_version"
    __table_args__ = (_current_index("freight_rate_version", "freight_rate_id"), {"schema": SCHEMA})

    freight_rate_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.freight_rate.id"), index=True
    )
    route_id: Mapped[int] = mapped_column(BigInteger, ForeignKey(f"{SCHEMA}.route.id"))
    container_type_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.container_type.id")
    )
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    amount: Mapped[Decimal] = mapped_column(StrictNumeric(18, 2))
    currency: Mapped[str] = mapped_column(String(3))
    includes: Mapped[str | None] = mapped_column(String(256), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean)


class HoldingRate(_Entity, Base):
    """The one holding (capital) rate of the module: the database keeps it one (review WP6)."""

    __tablename__ = "holding_rate"
    __table_args__ = (
        Index("uq_holding_rate_one", text("(true)"), unique=True),
        {"schema": SCHEMA},
    )


class HoldingRateVersion(_Version, Base):
    """Holding cost in % a year of the stock value, for comparing variants (SUP-18, Q-36)."""

    __tablename__ = "holding_rate_version"
    __table_args__ = (_current_index("holding_rate_version", "holding_rate_id"), {"schema": SCHEMA})

    holding_rate_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.holding_rate.id"), index=True
    )
    percent_a_year: Mapped[Decimal] = mapped_column(StrictNumeric(7, 3))


class ExchangeRate(_Entity, Base):
    """A currency whose cost is also shown in EUR (D-51)."""

    __tablename__ = "exchange_rate"
    __table_args__ = (UniqueConstraint("currency"), {"schema": SCHEMA})

    currency: Mapped[str] = mapped_column(String(3))


class ExchangeRateVersion(_Version, Base):
    """EUR for one unit of the currency, as set by the administrator (D-51)."""

    __tablename__ = "exchange_rate_version"
    __table_args__ = (
        _current_index("exchange_rate_version", "exchange_rate_id"),
        {"schema": SCHEMA},
    )

    exchange_rate_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.exchange_rate.id"), index=True
    )
    eur_per_unit: Mapped[Decimal] = mapped_column(StrictNumeric(18, 8))


class SalesLineMark(_Entity, Base):
    """A sales line of Erply marked by hand (SUP-05): keyed by document and ``stableRowID``."""

    __tablename__ = "sales_line_mark"
    __table_args__ = (UniqueConstraint("document_id", "stable_row_id"), {"schema": SCHEMA})

    document_id: Mapped[int] = mapped_column(BigInteger)
    stable_row_id: Mapped[int] = mapped_column(BigInteger)


class SalesLineMarkVersion(_Version, Base):
    """Whether the line is a one-off sale: it spends stock in history, not in ``H`` (B05)."""

    __tablename__ = "sales_line_mark_version"
    __table_args__ = (
        _current_index("sales_line_mark_version", "sales_line_mark_id"),
        {"schema": SCHEMA},
    )

    sales_line_mark_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.sales_line_mark.id"), index=True
    )
    one_off: Mapped[bool] = mapped_column(Boolean)


class Outage(_Entity, Base):
    """A past period when a product was not in a warehouse, marked by hand (SUP-05, D-50)."""

    __tablename__ = "outage"
    __table_args__ = ({"schema": SCHEMA},)


class OutageVersion(_Version, Base):
    __tablename__ = "outage_version"
    __table_args__ = (_current_index("outage_version", "outage_id"), {"schema": SCHEMA})

    outage_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.outage.id"), index=True
    )
    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )
    period_start: Mapped[date] = mapped_column(Date)
    period_end: Mapped[date] = mapped_column(Date)
    active: Mapped[bool] = mapped_column(Boolean)


class ManualPlan(_Entity, Base):
    """The manual plan ``P`` of a product in a warehouse (SUP-06, D-13)."""

    __tablename__ = "manual_plan"
    __table_args__ = (UniqueConstraint("product_id", "warehouse_id"), {"schema": SCHEMA})

    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )


class ManualPlanVersion(_Version, Base):
    """A version of the plan: ``weeks`` maps the Monday of an ISO week (ISO text) to a quantity
    (text), zero weeks left out; ``tool`` names how the version was made."""

    __tablename__ = "manual_plan_version"
    __table_args__ = (
        _current_index("manual_plan_version", "manual_plan_id"),
        {"schema": SCHEMA},
    )

    manual_plan_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.manual_plan.id"), index=True
    )
    weeks: Mapped[dict[str, str]] = mapped_column(JSONB)
    tool: Mapped[str] = mapped_column(String(16))


class ForecastOverride(_Entity, Base):
    __tablename__ = "override"
    __table_args__ = ({"schema": SCHEMA},)


class ForecastOverrideVersion(_Version, Base):
    """A correction of the forecast for a period (SUP-08, D-41): a value, +/- units or +/- %,
    from the first to the last week (Mondays, both included)."""

    __tablename__ = "override_version"
    __table_args__ = (_current_index("override_version", "override_id"), {"schema": SCHEMA})

    override_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.override.id"), index=True
    )
    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )
    first_week: Mapped[date] = mapped_column(Date)
    last_week: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(8))
    amount: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    active: Mapped[bool] = mapped_column(Boolean)


class ConfirmedNeed(_Entity, Base):
    __tablename__ = "confirmed_need"
    __table_args__ = ({"schema": SCHEMA},)


class ConfirmedNeedVersion(_Version, Base):
    """A confirmed large need ``E`` (SUP-08a, D-18): product, warehouse, week, quantity, source."""

    __tablename__ = "confirmed_need_version"
    __table_args__ = (
        _current_index("confirmed_need_version", "confirmed_need_id"),
        {"schema": SCHEMA},
    )

    confirmed_need_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.confirmed_need.id"), index=True
    )
    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )
    week: Mapped[date] = mapped_column(Date)
    quantity: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    source: Mapped[str] = mapped_column(String(128))
    active: Mapped[bool] = mapped_column(Boolean)


class NeedLink(_Entity, Base):
    __tablename__ = "need_link"
    __table_args__ = ({"schema": SCHEMA},)


class NeedLinkVersion(_Version, Base):
    """A link of a need to one Erply line (D-18): the line's document and ``stableRowID`` and the
    linked quantity; a line is linked to at most one need at a time."""

    __tablename__ = "need_link_version"
    __table_args__ = (
        _current_index("need_link_version", "need_link_id"),
        Index(
            "uq_need_link_version_line",
            "document_id",
            "stable_row_id",
            unique=True,
            postgresql_where=text("valid_to IS NULL AND active"),
        ),
        {"schema": SCHEMA},
    )

    need_link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.need_link.id"), index=True
    )
    confirmed_need_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.confirmed_need.id")
    )
    document_id: Mapped[int] = mapped_column(BigInteger)
    stable_row_id: Mapped[int] = mapped_column(BigInteger)
    quantity: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    is_sale: Mapped[bool] = mapped_column(Boolean)
    active: Mapped[bool] = mapped_column(Boolean)


class Allocation(_Entity, Base):
    """A shipping line of Erply allocated by hand among reserving lines (D-18)."""

    __tablename__ = "allocation"
    __table_args__ = (UniqueConstraint("document_id", "stable_row_id"), {"schema": SCHEMA})

    document_id: Mapped[int] = mapped_column(BigInteger)
    stable_row_id: Mapped[int] = mapped_column(BigInteger)


class AllocationVersion(_Version, Base):
    """``parts``: ``[{"document_id", "stable_row_id", "quantity"}]``; inactive — the draft again."""

    __tablename__ = "allocation_version"
    __table_args__ = (
        _current_index("allocation_version", "allocation_id"),
        {"schema": SCHEMA},
    )

    allocation_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.allocation.id"), index=True
    )
    parts: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    active: Mapped[bool] = mapped_column(Boolean)


class ManualInbound(_Entity, Base):
    __tablename__ = "manual_inbound"
    __table_args__ = ({"schema": SCHEMA},)


class ManualInboundVersion(_Version, Base):
    """Goods expected at a warehouse without Erply (SUP-09, CAT-03): product, day, quantity."""

    __tablename__ = "manual_inbound_version"
    __table_args__ = (
        _current_index("manual_inbound_version", "manual_inbound_id"),
        {"schema": SCHEMA},
    )

    manual_inbound_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.manual_inbound.id"), index=True
    )
    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )
    day: Mapped[date] = mapped_column(Date)
    quantity: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    active: Mapped[bool] = mapped_column(Boolean)


class ManualStock(_Entity, Base):
    """The stock of a product in a warehouse without Erply (D-69, CAT-03): one per pair."""

    __tablename__ = "manual_stock"
    __table_args__ = (UniqueConstraint("product_id", "warehouse_id"), {"schema": SCHEMA})

    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )


class ManualStockVersion(_Version, Base):
    """A count of the stock typed by a planner: physical and reserved, and the day counted."""

    __tablename__ = "manual_stock_version"
    __table_args__ = (
        _current_index("manual_stock_version", "manual_stock_id"),
        {"schema": SCHEMA},
    )

    manual_stock_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.manual_stock.id"), index=True
    )
    counted_on: Mapped[date] = mapped_column(Date)
    physical: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    reserved: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))


class FormSubmission(Base):
    """A form of the SKU card already handled (review WP6): the token of a form that creates a
    record, so that sending the same form again creates nothing more."""

    __tablename__ = "form_submission"
    __table_args__ = ({"schema": SCHEMA},)

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, index=True)


class BusinessRule(_Entity, Base):
    """A business rule of the registry (D-49, SUP-15), by its code."""

    __tablename__ = "business_rule"
    __table_args__ = (UniqueConstraint("code"), {"schema": SCHEMA})

    code: Mapped[str] = mapped_column(String(32))


class BusinessRuleVersion(_Version, Base):
    """The rule's value and status at one time: "assumption" until the administrator confirms it
    with who in KTS confirmed it and when (D-49, D-61)."""

    __tablename__ = "business_rule_version"
    __table_args__ = (
        _current_index("business_rule_version", "business_rule_id"),
        {"schema": SCHEMA},
    )

    business_rule_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.business_rule.id"), index=True
    )
    value: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16))


class PlanningRun(Base):
    """A run of the calculation (D-47, SUP-13): when, on what data, with which settings and rules,
    and the hash of all inputs and of all results (SP06)."""

    __tablename__ = "planning_run"
    __table_args__ = ({"schema": SCHEMA},)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    trigger: Mapped[str] = mapped_column(String(32))
    as_of: Mapped[date] = mapped_column(Date)
    first_week: Mapped[date] = mapped_column(Date)
    algorithm: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime())
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    data_time: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    stale: Mapped[bool] = mapped_column(Boolean)
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB)
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB)
    pairs: Mapped[int] = mapped_column(Integer)
    inputs_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    results_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error: Mapped[str | None] = mapped_column(String(64), nullable=True)


class PlanningResult(Base):
    """One product in one warehouse in a run: the snapshot of its inputs and its result, each with
    its hash, and the comparison with the previous run (D-39)."""

    __tablename__ = "planning_result"
    __table_args__ = (
        UniqueConstraint("run_id", "product_id", "warehouse_id"),
        Index("ix_planning_result_pair", "product_id", "warehouse_id", "run_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.planning_run.id", ondelete="CASCADE")
    )
    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )
    inputs: Mapped[dict[str, Any]] = mapped_column(JSONB)
    inputs_hash: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    result_hash: Mapped[str] = mapped_column(String(64))
    risk_week: Mapped[date | None] = mapped_column(Date, nullable=True)
    deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
    quantity: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    flags: Mapped[list[str]] = mapped_column(JSONB)
    changes: Mapped[list[str]] = mapped_column(JSONB)


# --- Orders and Containers (WP7, Gate 4; ORD-01…ORD-09, ARCHITECTURE §10) ------------------------


class SupplyOrder(_Entity, Base):
    """An order of one factory for one destination warehouse in one order window (ORD-01): the
    stable row; its state lives in versions. Its number is derived from the id, so exporting it
    again gives the same number (ORD-07, D-46)."""

    __tablename__ = "supply_order"
    __table_args__ = (
        Index("ix_supply_order_group", "factory_id", "warehouse_id", "order_week"),
        {"schema": SCHEMA},
    )

    factory_id: Mapped[int] = mapped_column(BigInteger, ForeignKey(f"{SCHEMA}.factory.id"))
    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.warehouse.id", ondelete="RESTRICT")
    )
    order_week: Mapped[date] = mapped_column(Date)  # Monday of the week of the deadline

    @property
    def number(self) -> str:
        return order_number(self.id)


def order_number(order_id: int) -> str:
    """The order's number: an assumption until the export format is agreed (Q-20, D-71)."""
    return f"SP-{order_id:06d}"


class SupplyOrderVersion(_Version, Base):
    """An order as it was at one time (ORD-04…ORD-06): status, container type, route, ETA; its
    lines belong to this version. A version is never changed: every action adds a new one, so an
    approved order stays as it was approved (ORD-05) and the ETA keeps its history (ORD-06)."""

    __tablename__ = "supply_order_version"
    __table_args__ = (_current_index("supply_order_version", "order_id"), {"schema": SCHEMA})

    order_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.supply_order.id"), index=True
    )
    action: Mapped[str] = mapped_column(String(32))  # what made this version: create, edit, …
    status: Mapped[str] = mapped_column(String(16))
    container_type_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.container_type.id"), nullable=True
    )
    route_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.route.id"), nullable=True
    )
    eta: Mapped[date | None] = mapped_column(Date, nullable=True)
    container_count: Mapped[int | None] = mapped_column(Integer, nullable=True)


class SupplyOrderLine(Base):
    """A line of one version of an order: the product, the quantity ordered, what was recommended
    and the rounding to MOQ and the multiple (ORD-02), the unavoidable deficit for reference
    (D-52), the result it came from, and the line of the Erply purchase order once linked
    (ORD-06, D-17)."""

    __tablename__ = "supply_order_line"
    __table_args__ = (
        UniqueConstraint("version_id", "product_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.supply_order_version.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    product_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("catalog.product.id", ondelete="RESTRICT")
    )
    quantity: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    needed: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    recommended: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    unavoidable: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    result_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.planning_result.id", ondelete="SET NULL"), nullable=True
    )
    po_document_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    po_stable_row_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class SupplyOrderContainer(Base):
    """A container of one version of an approved order, frozen at approval (ORD-05): the volume
    and weight its parts took and its capacity then, and its own ETA (None — the order's)."""

    __tablename__ = "supply_order_container"
    __table_args__ = (UniqueConstraint("version_id", "position"), {"schema": SCHEMA})

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.supply_order_version.id", ondelete="CASCADE")
    )
    position: Mapped[int] = mapped_column(Integer)
    volume: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    weight: Mapped[Decimal] = mapped_column(StrictNumeric(18, 3))
    volume_cap: Mapped[Decimal] = mapped_column(StrictNumeric(18, 6))
    weight_cap: Mapped[Decimal] = mapped_column(StrictNumeric(18, 3))
    eta: Mapped[date | None] = mapped_column(Date, nullable=True)
    parts: Mapped[list[dict[str, str]]] = mapped_column(JSONB)  # [{product_id, quantity}]
