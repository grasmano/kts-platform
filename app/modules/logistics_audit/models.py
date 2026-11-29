"""Tables of the module, in the ``logistics_audit`` schema (ported from kts-logistics-auditor).

Imported files, the invoice structure, the product master and order rows; price lists,
tolerances, rates and surcharges; saved analyses and their results. Recipient names, streets,
cities and contacts are never stored (R021i): no column exists for them.

Users, roles and the action journal are the platform's (audit R5): the old ``users``, ``roles``
and ``audit_log`` tables are gone; ``AnalysisRun.actor`` keeps the login of the person who ran
the check. The SQLite partial indexes are PostgreSQL partial indexes (``postgresql_where``).
"""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Column, ForeignKey, Index, String, Table, UniqueConstraint, false, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.modules.logistics_audit.db import Base
from app.modules.logistics_audit.db_types import (
    Measure,
    Money,
    Percent,
    Quantity,
    Rate,
    UTCDateTime,
    utc_now,
)


class SourceType(StrEnum):
    DPD_INVOICE = "dpd_invoice"
    COMPANY_ORDERS = "company_orders"


class ImportStatus(StrEnum):
    IMPORTED = "imported"
    # Same invoice already imported from a different file: excluded from analysis until an
    # operator decides (R028).
    PENDING_REVIEW = "pending_review"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


# Only these statuses take part in analysis.
ACTIVE_IMPORT_STATUSES = (ImportStatus.IMPORTED,)


class ServiceKind(StrEnum):
    DOMESTIC = "domestic"
    INTERNATIONAL = "international"
    UNKNOWN = "unknown"


class DaySource(StrEnum):
    """Where the day of an order file came from (owner, 28.09.2026): the files carry no date."""

    # Exactly one DD.MM.YYYY in the file name: the surest source.
    NAME = "name"
    # The date the workbook itself records as last saved: a day or so off at times.
    WORKBOOK = "workbook"
    # Neither: the day the file was loaded.
    IMPORTED = "imported"


class RowKind(StrEnum):
    SHIPMENT = "shipment"
    # Pickup-request pseudo-shipments: zero parcels. Imported so totals reconcile, excluded from
    # weight and tariff audit and from reports (R015).
    COLLECTION_ORDER = "collection_order"


class ChargeScope(StrEnum):
    SHIPMENT = "shipment"
    PARCEL = "parcel"


class ImportFile(Base):
    __tablename__ = "import_file"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_type: Mapped[str] = mapped_column(String(32))
    carrier: Mapped[str] = mapped_column(String(32))
    # Kept as data only; the stored copy is named after the content hash (R034).
    original_name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    size_bytes: Mapped[int]
    status: Mapped[str] = mapped_column(String(32))
    imported_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    row_count: Mapped[int]
    shipment_count: Mapped[int] = mapped_column(default=0)
    unknown_charge_count: Mapped[int] = mapped_column(default=0)
    duplicate_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("import_file.id", ondelete="SET NULL")
    )
    # The day an order file covers; NULL for invoices (R017, R019). Where the day came from:
    # a ``DaySource`` value, NULL for invoices.
    file_date: Mapped[date | None] = mapped_column(index=True)
    file_date_source: Mapped[str | None] = mapped_column(String(16))
    product_count: Mapped[int] = mapped_column(default=0)
    # Order-sheet rows without an order: blank rows and template rows (R024i).
    skipped_row_count: Mapped[int] = mapped_column(default=0)

    # Every collection in the file's own order: PostgreSQL returns rows in no order of its own,
    # and a rule that takes "the first" line must take the same one each time (review WP3).
    shipments: Mapped[list["Shipment"]] = relationship(
        back_populates="import_file",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: (Shipment.source_row, Shipment.id),
    )
    products: Mapped[list["Product"]] = relationship(
        back_populates="import_file",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: (Product.source_row, Product.id),
    )
    orders: Mapped[list["OrderRow"]] = relationship(
        back_populates="import_file",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: (OrderRow.source_row, OrderRow.id),
    )


class Shipment(Base):
    """One invoice shipment: the header row plus its detail rows, grouped by Consignment_No."""

    __tablename__ = "shipment"

    id: Mapped[int] = mapped_column(primary_key=True)
    import_file_id: Mapped[int] = mapped_column(ForeignKey("import_file.id", ondelete="CASCADE"))
    carrier: Mapped[str] = mapped_column(String(32))
    invoice_no: Mapped[str] = mapped_column(String(64), index=True)
    consignment_no: Mapped[str] = mapped_column(String(64), index=True)
    primary_consignment_no: Mapped[str | None] = mapped_column(String(64))
    client_id: Mapped[str | None] = mapped_column(String(32))
    payer_no: Mapped[str | None] = mapped_column(String(32))
    service_date: Mapped[date | None]
    sending_date: Mapped[date | None]
    # Two-letter country codes only. Domestic rows carry a city or a depot code in the same
    # source column; those are not stored (D20).
    origin_country: Mapped[str | None] = mapped_column(String(2))
    destination_country: Mapped[str | None] = mapped_column(String(2))
    service_kind: Mapped[str] = mapped_column(String(16))
    row_kind: Mapped[str] = mapped_column(String(32))
    dpd_weight: Mapped[Decimal | None] = mapped_column(Measure())
    parcel_count: Mapped[int]
    header_price: Mapped[Decimal] = mapped_column(Money())
    total_price: Mapped[Decimal] = mapped_column(Money())
    # Parsed from Remarks1: "<customer reference>;<SKU>;<content>;;;;".
    customer_ref: Mapped[str | None] = mapped_column(String(128))
    sku_token: Mapped[str | None] = mapped_column(String(128))
    content: Mapped[str | None] = mapped_column(String(255))
    source_row: Mapped[int]

    import_file: Mapped[ImportFile] = relationship(back_populates="shipments")
    # In the invoice's order (see ImportFile): the first fuel line is the invoice's first.
    charge_lines: Mapped[list["ChargeLine"]] = relationship(
        back_populates="shipment",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: (ChargeLine.source_row, ChargeLine.id),
    )

    __table_args__ = (UniqueConstraint("import_file_id", "consignment_no"),)


class ChargeLine(Base):
    """One invoice row, header rows included, so that source rows and stored lines match 1:1."""

    __tablename__ = "charge_line"

    id: Mapped[int] = mapped_column(primary_key=True)
    shipment_id: Mapped[int] = mapped_column(
        ForeignKey("shipment.id", ondelete="CASCADE"), index=True
    )
    charge_type: Mapped[str] = mapped_column(String(128))
    raw_description: Mapped[str] = mapped_column(String(255))
    # Parcel number after "||"; NULL for shipment-level charges. It may differ from the
    # shipment's Consignment_No: on multi-parcel shipments it names the other parcel (D02).
    source_consignment_no: Mapped[str | None] = mapped_column(String(64))
    scope: Mapped[str] = mapped_column(String(16))
    is_header: Mapped[bool]
    # False for a charge type outside the known catalogue; stored, never dropped (R013).
    is_known: Mapped[bool]
    amount: Mapped[Decimal] = mapped_column(Money())
    # The invoice has no currency column; every amount is in PLN (D04).
    currency: Mapped[str] = mapped_column(String(3), default="PLN")
    source_row: Mapped[int]

    shipment: Mapped[Shipment] = relationship(back_populates="charge_lines")


class Product(Base):
    """One row of the product master sheet, as found in one order file.

    Every daily order file carries its own copy of the master, and each copy is kept with its
    file: the master can change between days, and a result must point at the copy it used.
    Measures are stored exactly as the book states them; nothing is corrected or guessed.
    """

    __tablename__ = "product"

    id: Mapped[int] = mapped_column(primary_key=True)
    import_file_id: Mapped[int] = mapped_column(ForeignKey("import_file.id", ondelete="CASCADE"))
    article_number: Mapped[str] = mapped_column(String(128), index=True)
    ean: Mapped[str | None] = mapped_column(String(32))
    length_cm: Mapped[Decimal | None] = mapped_column(Measure())
    width_cm: Mapped[Decimal | None] = mapped_column(Measure())
    height_cm: Mapped[Decimal | None] = mapped_column(Measure())
    gross_weight: Mapped[Decimal | None] = mapped_column(Measure())
    # The book's own volumetric figure (unnamed column K, D06); only some files have it.
    book_volumetric_weight: Mapped[Decimal | None] = mapped_column(Measure())
    # Whether the book's figure equals the dimensions under the book's own formula; NULL when
    # the book has no such figure (R016).
    volumetric_matches_book: Mapped[bool | None]
    # Denser than configured as plausible: most likely a typing error in a dimension. Flagged,
    # never corrected (R016).
    implausible_dimensions: Mapped[bool]
    source_row: Mapped[int]

    import_file: Mapped[ImportFile] = relationship(back_populates="products")

    __table_args__ = (UniqueConstraint("import_file_id", "article_number"),)


class OrderRow(Base):
    """One order from a daily order file, reduced to the fields linking and pricing need.

    Recipient name, street, city, e-mail and phone have no column here (R021i); the postal code
    is kept for the zone fee (R022). A repeated order in another file is stored again: files
    are not deduplicated against each other (R018).
    """

    __tablename__ = "order_row"

    id: Mapped[int] = mapped_column(primary_key=True)
    import_file_id: Mapped[int] = mapped_column(
        ForeignKey("import_file.id", ondelete="CASCADE"), index=True
    )
    # From the DPD/GLS column, lower case; orders of another carrier stay out of a DPD audit
    # (R020).
    carrier: Mapped[str | None] = mapped_column(String(32))
    # Ref. no. 1: the customer's order reference, matched to the first field of Remarks1.
    customer_ref: Mapped[str | None] = mapped_column(String(128), index=True)
    # Ref. no. 2 holds the article number despite its name (D07).
    sku: Mapped[str | None] = mapped_column(String(128))
    ean: Mapped[str | None] = mapped_column(String(32))
    destination_country: Mapped[str | None] = mapped_column(String(2))
    postal_code: Mapped[str | None] = mapped_column(String(16))
    service_kind: Mapped[str] = mapped_column(String(16))
    parcel_weight: Mapped[Decimal | None] = mapped_column(Measure())
    length_cm: Mapped[Decimal | None] = mapped_column(Measure())
    width_cm: Mapped[Decimal | None] = mapped_column(Measure())
    height_cm: Mapped[Decimal | None] = mapped_column(Measure())
    # The order asked for the DPD Guarantee service; the invoice charges it separately (R099).
    # NULL only for rows imported before the mark was read: unknown, not "no".
    dpd_guarantee: Mapped[bool | None]
    source_row: Mapped[int]

    import_file: Mapped[ImportFile] = relationship(back_populates="orders")


class TariffStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"


class TariffRounding(StrEnum):
    """How the carrier rounds a price worked out from a base price and a discount (R079)."""

    HALF_UP = "half_up"
    HALF_EVEN = "half_even"
    DOWN = "down"
    UP = "up"


class TariffBasis(StrEnum):
    # The price depends on the weight band: lower bound excluded, upper bound included, as the
    # price lists word it ("powyżej 2,0 do 5,0 kg").
    WEIGHT_BAND = "weight_band"
    FLAT = "flat"


class TariffVersion(Base):
    """One immutable version of a price list, with its provenance (R067-R071).

    Loaded from the CSV exchange format as a draft; a person puts it into force. A new price
    list is a new version, never an edit of an old one, and the version in force is chosen by
    date, never as "the latest" (R068).
    """

    __tablename__ = "tariff_version"

    id: Mapped[int] = mapped_column(primary_key=True)
    carrier: Mapped[str] = mapped_column(String(32))
    service_kind: Mapped[str] = mapped_column(String(16))
    label: Mapped[str] = mapped_column(String(64))
    valid_from: Mapped[date]
    status: Mapped[str] = mapped_column(String(16))
    format_version: Mapped[int]
    # Applied when an expected charge is worked out from base price and discount; the printed
    # list price may round differently (D15).
    rounding: Mapped[str] = mapped_column(String(16))
    # Provenance: the source document, its hash, who prepared the version and on which day.
    source_name: Mapped[str] = mapped_column(String(255))
    source_sha256: Mapped[str] = mapped_column(String(64))
    prepared_by: Mapped[str] = mapped_column(String(128))
    prepared_on: Mapped[date]
    # The exchange file itself: loading the same bytes again is a no-op.
    csv_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)

    rules: Mapped[list["TariffRule"]] = relationship(
        back_populates="version",
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by=lambda: (TariffRule.source_row, TariffRule.id),
    )

    __table_args__ = (
        UniqueConstraint("carrier", "service_kind", "label"),
        # Two versions in force never share a start day (R068), also when two people put them
        # into force at the same moment: the database refuses the second (migration 0004).
        Index(
            "uq_tariff_version_active_start",
            "carrier",
            "service_kind",
            "valid_from",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )


class TariffRule(Base):
    """One priced line of a version: a weight band or a fixed fee for one invoice charge type.

    Base price, discount and the printed list price are all kept, so the price list's own
    arithmetic stays checkable (R067).
    """

    __tablename__ = "tariff_rule"

    id: Mapped[int] = mapped_column(primary_key=True)
    tariff_version_id: Mapped[int] = mapped_column(
        ForeignKey("tariff_version.id", ondelete="CASCADE"), index=True
    )
    # The invoice's own name for the charge, matched literally (R013).
    charge_type: Mapped[str] = mapped_column(String(128))
    basis: Mapped[str] = mapped_column(String(16))
    scope: Mapped[str] = mapped_column(String(16))
    weight_from: Mapped[Decimal | None] = mapped_column(Measure())
    # NULL for a flat fee, or for the last band of a country, open upwards (format 2).
    weight_to: Mapped[Decimal | None] = mapped_column(Measure())
    # NULL when the source prints no base price, as the discount card does (format 2).
    base_price: Mapped[Decimal | None] = mapped_column(Money())
    discount_percent: Mapped[Decimal] = mapped_column(Percent())
    list_price: Mapped[Decimal] = mapped_column(Money())
    currency: Mapped[str] = mapped_column(String(3))
    # Destination country of a band, ISO two letters (format 2); NULL: valid everywhere.
    country: Mapped[str | None] = mapped_column(String(2))
    source_row: Mapped[int]

    version: Mapped[TariffVersion] = relationship(back_populates="rules")


analysis_input = Table(
    "analysis_input",
    Base.metadata,
    Column("analysis_run_id", ForeignKey("analysis_run.id", ondelete="CASCADE"), primary_key=True),
    # Deleting an import removes it from the analyses that used it (R097).
    Column("import_file_id", ForeignKey("import_file.id", ondelete="CASCADE"), primary_key=True),
)

analysis_tariff_version = Table(
    "analysis_tariff_version",
    Base.metadata,
    Column("analysis_run_id", ForeignKey("analysis_run.id", ondelete="CASCADE"), primary_key=True),
    # Versions are immutable and never deleted while an analysis refers to them.
    Column(
        "tariff_version_id", ForeignKey("tariff_version.id", ondelete="RESTRICT"), primary_key=True
    ),
)


# The invoices an analysis judged: chosen by the operator, or those no analysis had seen (R084).
# A file may hold several invoices, so the numbers are kept, not only the files.
analysis_invoice = Table(
    "analysis_invoice",
    Base.metadata,
    Column("analysis_run_id", ForeignKey("analysis_run.id", ondelete="CASCADE"), primary_key=True),
    Column("invoice_no", String(64), primary_key=True),
)


class AnalysisRun(Base):
    """A saved analysis: when it ran, who ran it, which files and price lists it used (R085).

    Saving and viewing arrive in Phase 4 (R086); results link here in Phases 2-3 (R009).
    """

    __tablename__ = "analysis_run"

    id: Mapped[int] = mapped_column(primary_key=True)
    carrier: Mapped[str] = mapped_column(String(32))
    performed_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    actor: Mapped[str] = mapped_column(String(128))
    # The analysis a person checked and marked: later ones are compared with it (R072).
    is_reference: Mapped[bool] = mapped_column(default=False, server_default=false())

    inputs: Mapped[list[ImportFile]] = relationship(
        secondary=analysis_input, order_by=lambda: ImportFile.id
    )
    tariff_versions: Mapped[list[TariffVersion]] = relationship(
        secondary=analysis_tariff_version, order_by=lambda: TariffVersion.id
    )

    __table_args__ = (
        # One reference per carrier.
        Index(
            "uq_analysis_run_reference",
            "carrier",
            unique=True,
            postgresql_where=text("is_reference"),
        ),
    )


class ChargeableRule(StrEnum):
    # The heavier of gross and volumetric weight is charged (R059).
    MAX_GROSS_VOLUMETRIC = "max_gross_volumetric"


class WeightProfile(Base):
    """How a carrier turns a parcel into a chargeable weight, per kind of delivery (R058, R059).

    Dated and stored as data, never as constants in code (R008). ``valid_from`` NULL means "no
    known start": the rule was stated without a date. Until the tariff engine of Phase 3 exists,
    this table is where the volumetric divisor lives; every weight result points at the row used.
    """

    __tablename__ = "weight_profile"

    id: Mapped[int] = mapped_column(primary_key=True)
    carrier: Mapped[str] = mapped_column(String(32))
    service_kind: Mapped[str] = mapped_column(String(16))
    volumetric_divisor: Mapped[int]
    chargeable_rule: Mapped[str] = mapped_column(String(32))
    valid_from: Mapped[date | None]
    # The heaviest single parcel before the technical-limit charge applies; NULL when the kind
    # of delivery has no such charge (R061, R063).
    parcel_limit_kg: Mapped[Decimal | None] = mapped_column(Measure())
    # The volumetric weight counts only above this; NULL counts it always. The domestic offer
    # applies volumetric weight to parcels whose volumetric weight exceeds 10 kg (R103).
    volumetric_min_kg: Mapped[Decimal | None] = mapped_column(Measure())
    # Where the values come from, for the person reading a result.
    source: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)

    __table_args__ = (
        UniqueConstraint("carrier", "service_kind", "valid_from"),
        # NULLs never collide in a unique constraint, so undated rows need their own index: two
        # undated profiles for one kind would make the choice ambiguous.
        Index(
            "uq_weight_profile_undated",
            "carrier",
            "service_kind",
            unique=True,
            postgresql_where=text("valid_from IS NULL"),
        ),
    )


class MoneyTolerance(Base):
    """How far an invoiced amount may stray from the expected one before it is flagged (R081, R082).

    One global row per carrier (``charge_type`` NULL) and optional overrides per invoice charge
    type. Kept in the database, not in the environment: the settings screen changes it without a
    restart (R083). A price differs when either threshold is exceeded (R102).
    """

    __tablename__ = "money_tolerance"

    id: Mapped[int] = mapped_column(primary_key=True)
    carrier: Mapped[str] = mapped_column(String(32))
    # The invoice's own name for the charge; NULL for the global default.
    charge_type: Mapped[str | None] = mapped_column(String(128))
    percent: Mapped[Decimal] = mapped_column(Percent())
    absolute: Mapped[Decimal] = mapped_column(Money())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)

    __table_args__ = (
        UniqueConstraint("carrier", "charge_type"),
        # NULLs never collide in a unique constraint: one global row per carrier needs its own
        # index.
        Index(
            "uq_money_tolerance_global",
            "carrier",
            unique=True,
            postgresql_where=text("charge_type IS NULL"),
        ),
    )


class WeightTolerance(Base):
    """How far DPD's weight may stray from the expected one before it is flagged (R100).

    One row per carrier. The weight differs only when both thresholds are exceeded. Kept in the
    database, not in the environment: the settings screen changes it without a restart (owner,
    28.09.2026).
    """

    __tablename__ = "weight_tolerance"

    id: Mapped[int] = mapped_column(primary_key=True)
    carrier: Mapped[str] = mapped_column(String(32), unique=True)
    percent: Mapped[Decimal] = mapped_column(Percent())
    kg: Mapped[Decimal] = mapped_column(Measure())
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class RateFile(Base):
    """One saved NBP API answer: every table A of one currency over a period (R074i).

    The answer lists every table NBP published between its first and last day, so a day inside
    that span without a table is proven to have none; a day outside it is merely not loaded.
    """

    __tablename__ = "rate_file"

    id: Mapped[int] = mapped_column(primary_key=True)
    table: Mapped[str] = mapped_column(String(1))
    currency: Mapped[str] = mapped_column(String(3))
    first_day: Mapped[date]
    last_day: Mapped[date]
    # Provenance: the saved answer's name and hash; loading the same bytes again is a no-op.
    source_name: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    loaded_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)

    __table_args__ = (Index("ix_rate_file_currency_days", "currency", "first_day", "last_day"),)


class ExchangeRate(Base):
    """The NBP table-A mid rate of one currency on one day, in PLN per unit (R008, R074i).

    Never changed once loaded: a result worked out from it must stay reproducible.
    """

    __tablename__ = "exchange_rate"

    id: Mapped[int] = mapped_column(primary_key=True)
    currency: Mapped[str] = mapped_column(String(3))
    effective_date: Mapped[date]
    mid: Mapped[Decimal] = mapped_column(Rate())
    # NBP's own table number, e.g. "157/A/NBP/2026": what a person quotes to DPD.
    table_no: Mapped[str] = mapped_column(String(32))
    # The answer that first brought this rate.
    rate_file_id: Mapped[int] = mapped_column(ForeignKey("rate_file.id", ondelete="RESTRICT"))

    __table_args__ = (UniqueConstraint("currency", "effective_date"),)


class SurchargeBasis(StrEnum):
    # A fixed amount for each invoice line of the charge; per-parcel charges have a line per
    # parcel (D17). Other kinds (a percentage of a base) arrive with the customer's table (q. 6).
    LINE_AMOUNT = "line_amount"


class SurchargeRate(Base):
    """One period of a variable surcharge: fuel, energy or road fee (R073, R008).

    The offers leave these to "the table on dpd.com.pl" (question 6): the rate lives here, dated,
    never in code. A period runs from ``valid_from`` to ``valid_to``, both included, so a rate
    never stretches into a period nobody entered. Periods of one charge never overlap.
    """

    __tablename__ = "surcharge_rate"

    id: Mapped[int] = mapped_column(primary_key=True)
    carrier: Mapped[str] = mapped_column(String(32))
    service_kind: Mapped[str] = mapped_column(String(16))
    # The invoice's own name for the charge, matched literally (R013).
    charge_type: Mapped[str] = mapped_column(String(128))
    valid_from: Mapped[date]
    valid_to: Mapped[date]
    basis: Mapped[str] = mapped_column(String(16))
    amount: Mapped[Decimal] = mapped_column(Money())
    currency: Mapped[str] = mapped_column(String(3))
    # Where the value comes from, for the person reading a result.
    source: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)

    __table_args__ = (
        Index("ix_surcharge_rate_charge", "carrier", "service_kind", "charge_type", "valid_from"),
    )


class AuditRule(StrEnum):
    WEIGHT = "weight"
    TECHNICAL_LIMIT = "technical_limit"
    BASE_PRICE = "base_price"
    # One verdict per invoice line of a variable surcharge (R073).
    SURCHARGE = "surcharge"
    # One verdict per invoice line priced by the price list itself (R077).
    LINE_PRICE = "line_price"
    # One verdict per invoice line no price check covers: unknown or without a price rule (R013).
    OTHER_CHARGE = "other_charge"
    # What a weight discrepancy costs: DPD's weight priced against the company's (R006, R087).
    DISPUTED = "disputed"


class AuditStatus(StrEnum):
    """Statuses tell a suspected invoice error from missing evidence (R005)."""

    OK = "OK"
    OVERCHARGE = "OVERCHARGE"
    UNDERCHARGE = "UNDERCHARGE"
    WEIGHT_DISCREPANCY = "WEIGHT_DISCREPANCY"
    UNVERIFIABLE = "UNVERIFIABLE"
    UNKNOWN_CHARGE = "UNKNOWN_CHARGE"
    MISSING_DATA = "MISSING_DATA"
    MISSING_TARIFF = "MISSING_TARIFF"


class AuditResult(Base):
    """One rule's verdict on one shipment, or on one invoice line, within one analysis (R005-R009).

    ``reason`` names a catalogue text (``result.<rule>.<reason>``) and ``params`` fills it, so the
    explanation is stored once and shown in any language. The row points at the evidence it used:
    the weight profile, the order and the product, and for prices the price-list version.
    """

    __tablename__ = "audit_result"

    id: Mapped[int] = mapped_column(primary_key=True)
    analysis_run_id: Mapped[int] = mapped_column(
        ForeignKey("analysis_run.id", ondelete="CASCADE"), index=True
    )
    shipment_id: Mapped[int] = mapped_column(ForeignKey("shipment.id", ondelete="CASCADE"))
    rule: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(String(64))
    # Kilograms for weight rules, PLN for price rules. The expected weight is kept to six
    # decimals; the comparison itself ran on the exact value. Prices are whole groszy.
    expected: Mapped[Decimal | None] = mapped_column(Quantity())
    actual: Mapped[Decimal | None] = mapped_column(Quantity())
    difference: Mapped[Decimal | None] = mapped_column(Quantity())
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    weight_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("weight_profile.id", ondelete="RESTRICT")
    )
    order_row_id: Mapped[int | None] = mapped_column(
        ForeignKey("order_row.id", ondelete="SET NULL")
    )
    product_id: Mapped[int | None] = mapped_column(ForeignKey("product.id", ondelete="SET NULL"))
    # The version a price was checked against; its rounding policy is part of it (R009).
    tariff_version_id: Mapped[int | None] = mapped_column(
        ForeignKey("tariff_version.id", ondelete="RESTRICT")
    )
    # The invoice line a per-line rule judged; NULL for rules that judge the whole shipment.
    charge_line_id: Mapped[int | None] = mapped_column(
        ForeignKey("charge_line.id", ondelete="CASCADE")
    )
    # The exchange rate a price in a foreign currency was converted at (R009, R074i).
    exchange_rate_id: Mapped[int | None] = mapped_column(
        ForeignKey("exchange_rate.id", ondelete="RESTRICT")
    )
    # The surcharge period a line was checked against (R009).
    surcharge_rate_id: Mapped[int | None] = mapped_column(
        ForeignKey("surcharge_rate.id", ondelete="RESTRICT")
    )

    __table_args__ = (
        # One verdict per rule and shipment, or per rule and invoice line for per-line rules.
        Index(
            "uq_audit_result_shipment_rule",
            "analysis_run_id",
            "shipment_id",
            "rule",
            unique=True,
            postgresql_where=text("charge_line_id IS NULL"),
        ),
        Index(
            "uq_audit_result_charge_line",
            "analysis_run_id",
            "charge_line_id",
            "rule",
            unique=True,
            postgresql_where=text("charge_line_id IS NOT NULL"),
        ),
    )


class StoredSetting(Base):
    """A setting of the module changed on its screen, one value per key: the retention period
    (R097). No row means the default. Kept in the database, not the environment, so a change
    needs no restart. (The backup folder is gone: the platform backs up, WP8.)"""

    __tablename__ = "stored_setting"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(String(1024))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now, onupdate=utc_now)
