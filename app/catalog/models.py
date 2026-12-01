"""Shared catalogue, normalised from Erply (ERP-02, CAT-02, ARCHITECTURE §5).

Every row has an immutable internal ``id`` and the unique pair ``(source_system,
external_id)``; nothing is matched by name. The integration writes these tables; modules only
read them (D-06). A row missing from Erply is never deleted: ``missing_since`` marks it, so plans,
orders and history that refer to it stay valid.

Suppliers are stored only when Erply marks them a company: a supplier of type ``PERSON`` is a
private individual (D-19).

Reference data set by people (WP5, D-69): the legal entity, warehouses without Erply, the planning
role of each warehouse and the class of each sales document type. Roles and classes are versions:
a change closes the current row (``valid_to``) and adds a new one with its author, reason and
origin class (D-61). Nothing has a default in code: a warehouse or document type without a current
row has "no data" and the data quality screen shows it.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Final

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    ForeignKey,
    Identity,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.types import StrictNumeric, UTCDateTime, utc_now

SCHEMA = "catalog"
ERPLY = "erply"
# A warehouse kept by hand, without Erply (CAT-03): a planning warehouse such as Spain.
MANUAL = "manual"

# Planning roles of a warehouse (CAT-03, D-69): the minimal set until Q-03 is answered.
WAREHOUSE_ROLES: Final = ("planning", "excluded")
# Classes of a sales document type (CAT-05).
DOCUMENT_CLASSES: Final = ("demand", "return", "transfer", "internal", "ignore")
# Origin of a value set by a person (D-61): set on purpose, or confirmed by KTS with a source.
ORIGINS: Final = ("manual", "confirmed")
SALES: Final = "sales"


class _Reference:
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    source_system: Mapped[str] = mapped_column(String(16), default=ERPLY)
    external_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(256))
    synced_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class Warehouse(_Reference, Base):
    __tablename__ = "warehouse"
    __table_args__ = (UniqueConstraint("source_system", "external_id"), {"schema": SCHEMA})

    code: Mapped[str | None] = mapped_column(String(64), nullable=True)


class Brand(_Reference, Base):
    __tablename__ = "brand"
    __table_args__ = (UniqueConstraint("source_system", "external_id"), {"schema": SCHEMA})


class ProductGroup(_Reference, Base):
    __tablename__ = "product_group"
    __table_args__ = (UniqueConstraint("source_system", "external_id"), {"schema": SCHEMA})

    parent_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class ProductCategory(_Reference, Base):
    __tablename__ = "product_category"
    __table_args__ = (UniqueConstraint("source_system", "external_id"), {"schema": SCHEMA})

    parent_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class Supplier(_Reference, Base):
    __tablename__ = "supplier"
    __table_args__ = (UniqueConstraint("source_system", "external_id"), {"schema": SCHEMA})


class Product(_Reference, Base):
    __tablename__ = "product"
    __table_args__ = (UniqueConstraint("source_system", "external_id"), {"schema": SCHEMA})

    code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    code2: Mapped[str | None] = mapped_column(String(128), nullable=True)
    code3: Mapped[str | None] = mapped_column(String(128), nullable=True)
    brand_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    group_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    category_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    supplier_external_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    manufacturer_name: Mapped[str | None] = mapped_column(String(256), nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    product_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    unit_name: Mapped[str | None] = mapped_column(String(32), nullable=True)
    net_weight: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    gross_weight: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    length: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    width: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    height: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    volume: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    # Financial: shown only with *.financials (SECURITY_BASELINE §5).
    purchase_price: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    reorder_multiple: Mapped[Decimal | None] = mapped_column(StrictNumeric(18, 6), nullable=True)
    # Package data as Erply gives it (getPackageInfo); empty for every product seen so far (Q-27).
    packages: Mapped[list[dict[str, str]] | None] = mapped_column(JSONB, nullable=True)
    erply_changed_at: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class LegalEntity(Base):
    """The one legal entity of V1 (CAT-01). Its name is set by the platform administrator, never
    invented, and kept in versions (``LegalEntityName``)."""

    __tablename__ = "legal_entity"
    __table_args__ = ({"schema": SCHEMA},)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class _Change:
    """Who changed a value and why; current while ``valid_to`` is empty."""

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    reason: Mapped[str] = mapped_column(String(256))
    valid_from: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    valid_to: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_by_login: Mapped[str] = mapped_column(String(64))


class LegalEntityName(_Change, Base):
    """A version of the legal entity's name with the Erply account it was given for (D-69): if
    another account becomes active, the screens say the name belongs to a different account."""

    __tablename__ = "legal_entity_name"
    __table_args__ = (
        Index(
            "uq_legal_entity_name_current",
            "legal_entity_id",
            unique=True,
            postgresql_where=text("valid_to IS NULL"),
        ),
        {"schema": SCHEMA},
    )

    legal_entity_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.legal_entity.id"), index=True
    )
    name: Mapped[str] = mapped_column(String(256))
    erply_account: Mapped[str | None] = mapped_column(String(16), nullable=True)


class _Version(_Change):
    """One version of a value set by a person, with its origin class (D-61)."""

    origin: Mapped[str] = mapped_column(String(16))
    # "Confirmed by KTS" names who in KTS confirmed it and on what date (D-49, D-61), apart from
    # who saved the version and when.
    confirmed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    confirmed_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class WarehouseRole(_Version, Base):
    __tablename__ = "warehouse_role"
    __table_args__ = (
        Index(
            "uq_warehouse_role_current",
            "warehouse_id",
            unique=True,
            postgresql_where=text("valid_to IS NULL"),
        ),
        {"schema": SCHEMA},
    )

    warehouse_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(f"{SCHEMA}.warehouse.id"), index=True
    )
    role: Mapped[str] = mapped_column(String(32))


class DocumentTypeClass(_Version, Base):
    __tablename__ = "document_type_class"
    __table_args__ = (
        Index(
            "uq_document_type_class_current",
            "document_source",
            "doc_type",
            unique=True,
            postgresql_where=text("valid_to IS NULL"),
        ),
        {"schema": SCHEMA},
    )

    document_source: Mapped[str] = mapped_column(String(16))
    doc_type: Mapped[str] = mapped_column(String(32))
    doc_class: Mapped[str] = mapped_column(String(16))
