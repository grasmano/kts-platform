"""Logistics Invoice Audit baseline: the module's tables in ``logistics_audit`` (WP3).

One new baseline replaces the 20 SQLite migrations of kts-logistics-auditor, which stay as
history in that repository (audit §10, item 4). Decimals are ``NUMERIC`` with the precision and
scale of the old columns; timestamps are ``timestamptz``; the partial unique indexes are
PostgreSQL partial indexes. The application role gets DML on these tables through the default
privileges of migration 0002.

Seeded as the old migrations seeded them (0006, 0007, 0010, 0011, 0019): the DPD weight
profiles and the default money and weight tolerances. The tolerances are the old defaults; from
then on the settings screen changes them (R081-R083, R100).

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


SCHEMA = "logistics_audit"
WEIGHT_PROFILE_SOURCE = "customer statement of 2026-09-23, owner decision R058"
DOMESTIC_PROFILE_SOURCE = (
    "customer statement of 2026-09-23 (R058); volumetric floor: oferta krajowa (R103)"
)


def _seed() -> None:
    profile = sa.table(
        "weight_profile",
        sa.column("carrier", sa.String),
        sa.column("service_kind", sa.String),
        sa.column("volumetric_divisor", sa.Integer),
        sa.column("chargeable_rule", sa.String),
        sa.column("valid_from", sa.Date),
        sa.column("parcel_limit_kg", sa.Numeric),
        sa.column("volumetric_min_kg", sa.Numeric),
        sa.column("source", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
        schema=SCHEMA,
    )
    created = datetime(2026, 9, 24, tzinfo=UTC)
    op.bulk_insert(
        profile,
        [
            {
                "carrier": "dpd",
                "service_kind": "domestic",
                "volumetric_divisor": 6000,
                "chargeable_rule": "max_gross_volumetric",
                "valid_from": None,
                "parcel_limit_kg": None,
                "volumetric_min_kg": Decimal("10"),
                "source": DOMESTIC_PROFILE_SOURCE,
                "created_at": created,
            },
            {
                "carrier": "dpd",
                "service_kind": "international",
                "volumetric_divisor": 5000,
                "chargeable_rule": "max_gross_volumetric",
                "valid_from": None,
                "parcel_limit_kg": Decimal("31.5"),
                "volumetric_min_kg": None,
                "source": WEIGHT_PROFILE_SOURCE,
                "created_at": created,
            },
        ],
    )
    money = sa.table(
        "money_tolerance",
        sa.column("carrier", sa.String),
        sa.column("charge_type", sa.String),
        sa.column("percent", sa.Numeric),
        sa.column("absolute", sa.Numeric),
        sa.column("updated_at", sa.DateTime(timezone=True)),
        schema=SCHEMA,
    )
    op.bulk_insert(
        money,
        [
            {
                "carrier": "dpd",
                "charge_type": None,
                "percent": Decimal("10"),
                "absolute": Decimal("0.50"),
                "updated_at": created,
            }
        ],
    )
    weight = sa.table(
        "weight_tolerance",
        sa.column("carrier", sa.String),
        sa.column("percent", sa.Numeric),
        sa.column("kg", sa.Numeric),
        sa.column("updated_at", sa.DateTime(timezone=True)),
        schema=SCHEMA,
    )
    op.bulk_insert(
        weight,
        [
            {
                "carrier": "dpd",
                "percent": Decimal("10"),
                "kg": Decimal("1"),
                "updated_at": datetime(2026, 9, 28, tzinfo=UTC),
            }
        ],
    )


def upgrade() -> None:
    op.create_table(
        "analysis_run",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("carrier", sa.String(length=32), nullable=False),
        sa.Column("performed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("is_reference", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_analysis_run")),
        schema="logistics_audit",
    )
    op.create_index(
        "uq_analysis_run_reference",
        "analysis_run",
        ["carrier"],
        unique=True,
        schema="logistics_audit",
        postgresql_where=sa.text("is_reference"),
    )
    op.create_table(
        "import_file",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(length=32), nullable=False),
        sa.Column("carrier", sa.String(length=32), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("shipment_count", sa.Integer(), nullable=False),
        sa.Column("unknown_charge_count", sa.Integer(), nullable=False),
        sa.Column("duplicate_of_id", sa.Integer(), nullable=True),
        sa.Column("file_date", sa.Date(), nullable=True),
        sa.Column("file_date_source", sa.String(length=16), nullable=True),
        sa.Column("product_count", sa.Integer(), nullable=False),
        sa.Column("skipped_row_count", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["duplicate_of_id"],
            ["logistics_audit.import_file.id"],
            name=op.f("fk_import_file_duplicate_of_id_import_file"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_import_file")),
        sa.UniqueConstraint("sha256", name=op.f("uq_import_file_sha256")),
        schema="logistics_audit",
    )
    op.create_index(
        op.f("ix_logistics_audit_import_file_file_date"),
        "import_file",
        ["file_date"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_table(
        "money_tolerance",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("carrier", sa.String(length=32), nullable=False),
        sa.Column("charge_type", sa.String(length=128), nullable=True),
        sa.Column("percent", sa.Numeric(precision=7, scale=4), nullable=False),
        sa.Column("absolute", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_money_tolerance")),
        sa.UniqueConstraint("carrier", "charge_type", name=op.f("uq_money_tolerance_carrier")),
        schema="logistics_audit",
    )
    op.create_index(
        "uq_money_tolerance_global",
        "money_tolerance",
        ["carrier"],
        unique=True,
        schema="logistics_audit",
        postgresql_where=sa.text("charge_type IS NULL"),
    )
    op.create_table(
        "rate_file",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("table", sa.String(length=1), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("first_day", sa.Date(), nullable=False),
        sa.Column("last_day", sa.Date(), nullable=False),
        sa.Column("source_name", sa.String(length=255), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rate_file")),
        sa.UniqueConstraint("sha256", name=op.f("uq_rate_file_sha256")),
        schema="logistics_audit",
    )
    op.create_index(
        "ix_rate_file_currency_days",
        "rate_file",
        ["currency", "first_day", "last_day"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_table(
        "stored_setting",
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("value", sa.String(length=1024), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_stored_setting")),
        schema="logistics_audit",
    )
    op.create_table(
        "surcharge_rate",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("carrier", sa.String(length=32), nullable=False),
        sa.Column("service_kind", sa.String(length=16), nullable=False),
        sa.Column("charge_type", sa.String(length=128), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("valid_to", sa.Date(), nullable=False),
        sa.Column("basis", sa.String(length=16), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("source", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_surcharge_rate")),
        schema="logistics_audit",
    )
    op.create_index(
        "ix_surcharge_rate_charge",
        "surcharge_rate",
        ["carrier", "service_kind", "charge_type", "valid_from"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_table(
        "tariff_version",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("carrier", sa.String(length=32), nullable=False),
        sa.Column("service_kind", sa.String(length=16), nullable=False),
        sa.Column("label", sa.String(length=64), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("format_version", sa.Integer(), nullable=False),
        sa.Column("rounding", sa.String(length=16), nullable=False),
        sa.Column("source_name", sa.String(length=255), nullable=False),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("prepared_by", sa.String(length=128), nullable=False),
        sa.Column("prepared_on", sa.Date(), nullable=False),
        sa.Column("csv_sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tariff_version")),
        sa.UniqueConstraint(
            "carrier", "service_kind", "label", name=op.f("uq_tariff_version_carrier")
        ),
        sa.UniqueConstraint("csv_sha256", name=op.f("uq_tariff_version_csv_sha256")),
        schema="logistics_audit",
    )
    op.create_table(
        "weight_profile",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("carrier", sa.String(length=32), nullable=False),
        sa.Column("service_kind", sa.String(length=16), nullable=False),
        sa.Column("volumetric_divisor", sa.Integer(), nullable=False),
        sa.Column("chargeable_rule", sa.String(length=32), nullable=False),
        sa.Column("valid_from", sa.Date(), nullable=True),
        sa.Column("parcel_limit_kg", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("volumetric_min_kg", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("source", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_weight_profile")),
        sa.UniqueConstraint(
            "carrier", "service_kind", "valid_from", name=op.f("uq_weight_profile_carrier")
        ),
        schema="logistics_audit",
    )
    op.create_index(
        "uq_weight_profile_undated",
        "weight_profile",
        ["carrier", "service_kind"],
        unique=True,
        schema="logistics_audit",
        postgresql_where=sa.text("valid_from IS NULL"),
    )
    op.create_table(
        "weight_tolerance",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("carrier", sa.String(length=32), nullable=False),
        sa.Column("percent", sa.Numeric(precision=7, scale=4), nullable=False),
        sa.Column("kg", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_weight_tolerance")),
        sa.UniqueConstraint("carrier", name=op.f("uq_weight_tolerance_carrier")),
        schema="logistics_audit",
    )
    op.create_table(
        "analysis_input",
        sa.Column("analysis_run_id", sa.Integer(), nullable=False),
        sa.Column("import_file_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["analysis_run_id"],
            ["logistics_audit.analysis_run.id"],
            name=op.f("fk_analysis_input_analysis_run_id_analysis_run"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["import_file_id"],
            ["logistics_audit.import_file.id"],
            name=op.f("fk_analysis_input_import_file_id_import_file"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "analysis_run_id", "import_file_id", name=op.f("pk_analysis_input")
        ),
        schema="logistics_audit",
    )
    op.create_table(
        "analysis_invoice",
        sa.Column("analysis_run_id", sa.Integer(), nullable=False),
        sa.Column("invoice_no", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(
            ["analysis_run_id"],
            ["logistics_audit.analysis_run.id"],
            name=op.f("fk_analysis_invoice_analysis_run_id_analysis_run"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("analysis_run_id", "invoice_no", name=op.f("pk_analysis_invoice")),
        schema="logistics_audit",
    )
    op.create_table(
        "analysis_tariff_version",
        sa.Column("analysis_run_id", sa.Integer(), nullable=False),
        sa.Column("tariff_version_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["analysis_run_id"],
            ["logistics_audit.analysis_run.id"],
            name=op.f("fk_analysis_tariff_version_analysis_run_id_analysis_run"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tariff_version_id"],
            ["logistics_audit.tariff_version.id"],
            name=op.f("fk_analysis_tariff_version_tariff_version_id_tariff_version"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint(
            "analysis_run_id", "tariff_version_id", name=op.f("pk_analysis_tariff_version")
        ),
        schema="logistics_audit",
    )
    op.create_table(
        "exchange_rate",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("mid", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("table_no", sa.String(length=32), nullable=False),
        sa.Column("rate_file_id", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["rate_file_id"],
            ["logistics_audit.rate_file.id"],
            name=op.f("fk_exchange_rate_rate_file_id_rate_file"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exchange_rate")),
        sa.UniqueConstraint("currency", "effective_date", name=op.f("uq_exchange_rate_currency")),
        schema="logistics_audit",
    )
    op.create_table(
        "order_row",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("import_file_id", sa.Integer(), nullable=False),
        sa.Column("carrier", sa.String(length=32), nullable=True),
        sa.Column("customer_ref", sa.String(length=128), nullable=True),
        sa.Column("sku", sa.String(length=128), nullable=True),
        sa.Column("ean", sa.String(length=32), nullable=True),
        sa.Column("destination_country", sa.String(length=2), nullable=True),
        sa.Column("postal_code", sa.String(length=16), nullable=True),
        sa.Column("service_kind", sa.String(length=16), nullable=False),
        sa.Column("parcel_weight", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("length_cm", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("width_cm", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("height_cm", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("dpd_guarantee", sa.Boolean(), nullable=True),
        sa.Column("source_row", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["import_file_id"],
            ["logistics_audit.import_file.id"],
            name=op.f("fk_order_row_import_file_id_import_file"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_order_row")),
        schema="logistics_audit",
    )
    op.create_index(
        op.f("ix_logistics_audit_order_row_customer_ref"),
        "order_row",
        ["customer_ref"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_index(
        op.f("ix_logistics_audit_order_row_import_file_id"),
        "order_row",
        ["import_file_id"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_table(
        "product",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("import_file_id", sa.Integer(), nullable=False),
        sa.Column("article_number", sa.String(length=128), nullable=False),
        sa.Column("ean", sa.String(length=32), nullable=True),
        sa.Column("length_cm", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("width_cm", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("height_cm", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("gross_weight", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("book_volumetric_weight", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("volumetric_matches_book", sa.Boolean(), nullable=True),
        sa.Column("implausible_dimensions", sa.Boolean(), nullable=False),
        sa.Column("source_row", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["import_file_id"],
            ["logistics_audit.import_file.id"],
            name=op.f("fk_product_import_file_id_import_file"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_product")),
        sa.UniqueConstraint(
            "import_file_id", "article_number", name=op.f("uq_product_import_file_id")
        ),
        schema="logistics_audit",
    )
    op.create_index(
        op.f("ix_logistics_audit_product_article_number"),
        "product",
        ["article_number"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_table(
        "shipment",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("import_file_id", sa.Integer(), nullable=False),
        sa.Column("carrier", sa.String(length=32), nullable=False),
        sa.Column("invoice_no", sa.String(length=64), nullable=False),
        sa.Column("consignment_no", sa.String(length=64), nullable=False),
        sa.Column("primary_consignment_no", sa.String(length=64), nullable=True),
        sa.Column("client_id", sa.String(length=32), nullable=True),
        sa.Column("payer_no", sa.String(length=32), nullable=True),
        sa.Column("service_date", sa.Date(), nullable=True),
        sa.Column("sending_date", sa.Date(), nullable=True),
        sa.Column("origin_country", sa.String(length=2), nullable=True),
        sa.Column("destination_country", sa.String(length=2), nullable=True),
        sa.Column("service_kind", sa.String(length=16), nullable=False),
        sa.Column("row_kind", sa.String(length=32), nullable=False),
        sa.Column("dpd_weight", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("parcel_count", sa.Integer(), nullable=False),
        sa.Column("header_price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("total_price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("customer_ref", sa.String(length=128), nullable=True),
        sa.Column("sku_token", sa.String(length=128), nullable=True),
        sa.Column("content", sa.String(length=255), nullable=True),
        sa.Column("source_row", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["import_file_id"],
            ["logistics_audit.import_file.id"],
            name=op.f("fk_shipment_import_file_id_import_file"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shipment")),
        sa.UniqueConstraint(
            "import_file_id", "consignment_no", name=op.f("uq_shipment_import_file_id")
        ),
        schema="logistics_audit",
    )
    op.create_index(
        op.f("ix_logistics_audit_shipment_consignment_no"),
        "shipment",
        ["consignment_no"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_index(
        op.f("ix_logistics_audit_shipment_invoice_no"),
        "shipment",
        ["invoice_no"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_table(
        "tariff_rule",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tariff_version_id", sa.Integer(), nullable=False),
        sa.Column("charge_type", sa.String(length=128), nullable=False),
        sa.Column("basis", sa.String(length=16), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("weight_from", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("weight_to", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("base_price", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("discount_percent", sa.Numeric(precision=7, scale=4), nullable=False),
        sa.Column("list_price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("country", sa.String(length=2), nullable=True),
        sa.Column("source_row", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tariff_version_id"],
            ["logistics_audit.tariff_version.id"],
            name=op.f("fk_tariff_rule_tariff_version_id_tariff_version"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tariff_rule")),
        schema="logistics_audit",
    )
    op.create_index(
        op.f("ix_logistics_audit_tariff_rule_tariff_version_id"),
        "tariff_rule",
        ["tariff_version_id"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_table(
        "charge_line",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("shipment_id", sa.Integer(), nullable=False),
        sa.Column("charge_type", sa.String(length=128), nullable=False),
        sa.Column("raw_description", sa.String(length=255), nullable=False),
        sa.Column("source_consignment_no", sa.String(length=64), nullable=True),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("is_header", sa.Boolean(), nullable=False),
        sa.Column("is_known", sa.Boolean(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("source_row", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["shipment_id"],
            ["logistics_audit.shipment.id"],
            name=op.f("fk_charge_line_shipment_id_shipment"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_charge_line")),
        schema="logistics_audit",
    )
    op.create_index(
        op.f("ix_logistics_audit_charge_line_shipment_id"),
        "charge_line",
        ["shipment_id"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_table(
        "audit_result",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("analysis_run_id", sa.Integer(), nullable=False),
        sa.Column("shipment_id", sa.Integer(), nullable=False),
        sa.Column("rule", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=False),
        sa.Column("expected", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("actual", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("difference", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("weight_profile_id", sa.Integer(), nullable=True),
        sa.Column("order_row_id", sa.Integer(), nullable=True),
        sa.Column("product_id", sa.Integer(), nullable=True),
        sa.Column("tariff_version_id", sa.Integer(), nullable=True),
        sa.Column("charge_line_id", sa.Integer(), nullable=True),
        sa.Column("exchange_rate_id", sa.Integer(), nullable=True),
        sa.Column("surcharge_rate_id", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(
            ["analysis_run_id"],
            ["logistics_audit.analysis_run.id"],
            name=op.f("fk_audit_result_analysis_run_id_analysis_run"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["charge_line_id"],
            ["logistics_audit.charge_line.id"],
            name=op.f("fk_audit_result_charge_line_id_charge_line"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["exchange_rate_id"],
            ["logistics_audit.exchange_rate.id"],
            name=op.f("fk_audit_result_exchange_rate_id_exchange_rate"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["order_row_id"],
            ["logistics_audit.order_row.id"],
            name=op.f("fk_audit_result_order_row_id_order_row"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["logistics_audit.product.id"],
            name=op.f("fk_audit_result_product_id_product"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["shipment_id"],
            ["logistics_audit.shipment.id"],
            name=op.f("fk_audit_result_shipment_id_shipment"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["surcharge_rate_id"],
            ["logistics_audit.surcharge_rate.id"],
            name=op.f("fk_audit_result_surcharge_rate_id_surcharge_rate"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tariff_version_id"],
            ["logistics_audit.tariff_version.id"],
            name=op.f("fk_audit_result_tariff_version_id_tariff_version"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["weight_profile_id"],
            ["logistics_audit.weight_profile.id"],
            name=op.f("fk_audit_result_weight_profile_id_weight_profile"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_result")),
        schema="logistics_audit",
    )
    op.create_index(
        op.f("ix_logistics_audit_audit_result_analysis_run_id"),
        "audit_result",
        ["analysis_run_id"],
        unique=False,
        schema="logistics_audit",
    )
    op.create_index(
        "uq_audit_result_charge_line",
        "audit_result",
        ["analysis_run_id", "charge_line_id", "rule"],
        unique=True,
        schema="logistics_audit",
        postgresql_where=sa.text("charge_line_id IS NOT NULL"),
    )
    op.create_index(
        "uq_audit_result_shipment_rule",
        "audit_result",
        ["analysis_run_id", "shipment_id", "rule"],
        unique=True,
        schema="logistics_audit",
        postgresql_where=sa.text("charge_line_id IS NULL"),
    )

    _seed()


def downgrade() -> None:
    op.drop_index(
        "uq_audit_result_shipment_rule",
        table_name="audit_result",
        schema="logistics_audit",
        postgresql_where=sa.text("charge_line_id IS NULL"),
    )
    op.drop_index(
        "uq_audit_result_charge_line",
        table_name="audit_result",
        schema="logistics_audit",
        postgresql_where=sa.text("charge_line_id IS NOT NULL"),
    )
    op.drop_index(
        op.f("ix_logistics_audit_audit_result_analysis_run_id"),
        table_name="audit_result",
        schema="logistics_audit",
    )
    op.drop_table("audit_result", schema="logistics_audit")
    op.drop_index(
        op.f("ix_logistics_audit_charge_line_shipment_id"),
        table_name="charge_line",
        schema="logistics_audit",
    )
    op.drop_table("charge_line", schema="logistics_audit")
    op.drop_index(
        op.f("ix_logistics_audit_tariff_rule_tariff_version_id"),
        table_name="tariff_rule",
        schema="logistics_audit",
    )
    op.drop_table("tariff_rule", schema="logistics_audit")
    op.drop_index(
        op.f("ix_logistics_audit_shipment_invoice_no"),
        table_name="shipment",
        schema="logistics_audit",
    )
    op.drop_index(
        op.f("ix_logistics_audit_shipment_consignment_no"),
        table_name="shipment",
        schema="logistics_audit",
    )
    op.drop_table("shipment", schema="logistics_audit")
    op.drop_index(
        op.f("ix_logistics_audit_product_article_number"),
        table_name="product",
        schema="logistics_audit",
    )
    op.drop_table("product", schema="logistics_audit")
    op.drop_index(
        op.f("ix_logistics_audit_order_row_import_file_id"),
        table_name="order_row",
        schema="logistics_audit",
    )
    op.drop_index(
        op.f("ix_logistics_audit_order_row_customer_ref"),
        table_name="order_row",
        schema="logistics_audit",
    )
    op.drop_table("order_row", schema="logistics_audit")
    op.drop_table("exchange_rate", schema="logistics_audit")
    op.drop_table("analysis_tariff_version", schema="logistics_audit")
    op.drop_table("analysis_invoice", schema="logistics_audit")
    op.drop_table("analysis_input", schema="logistics_audit")
    op.drop_table("weight_tolerance", schema="logistics_audit")
    op.drop_index(
        "uq_weight_profile_undated",
        table_name="weight_profile",
        schema="logistics_audit",
        postgresql_where=sa.text("valid_from IS NULL"),
    )
    op.drop_table("weight_profile", schema="logistics_audit")
    op.drop_table("tariff_version", schema="logistics_audit")
    op.drop_index("ix_surcharge_rate_charge", table_name="surcharge_rate", schema="logistics_audit")
    op.drop_table("surcharge_rate", schema="logistics_audit")
    op.drop_table("stored_setting", schema="logistics_audit")
    op.drop_index("ix_rate_file_currency_days", table_name="rate_file", schema="logistics_audit")
    op.drop_table("rate_file", schema="logistics_audit")
    op.drop_index(
        "uq_money_tolerance_global",
        table_name="money_tolerance",
        schema="logistics_audit",
        postgresql_where=sa.text("charge_type IS NULL"),
    )
    op.drop_table("money_tolerance", schema="logistics_audit")
    op.drop_index(
        op.f("ix_logistics_audit_import_file_file_date"),
        table_name="import_file",
        schema="logistics_audit",
    )
    op.drop_table("import_file", schema="logistics_audit")
    op.drop_index(
        "uq_analysis_run_reference",
        table_name="analysis_run",
        schema="logistics_audit",
        postgresql_where=sa.text("is_reference"),
    )
    op.drop_table("analysis_run", schema="logistics_audit")
