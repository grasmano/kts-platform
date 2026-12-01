"""Supply Planner reference data (WP5, D-65, D-68, D-69): manufacturers and container types.

Each is a stable entity with versions: a change closes the current version (``valid_to``) and adds
a new one with its author, reason and origin class (D-61). Nothing is listed in code: no
manufacturer, brand or container is a constant (D-62, D-65).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import BigInteger, Boolean, Date, ForeignKey, Identity, Index, String, text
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
