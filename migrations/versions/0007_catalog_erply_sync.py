"""Catalogue from Erply and the synchronisation journal (WP4, ERP-02, ERP-06, ERP-08, ERP-09).

``catalog``: warehouses, brands, product groups and categories, suppliers (companies only),
products. ``erply``: raw layer, runs, record errors, freshness. The application role gets DML
through the default privileges of migration 0002.

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def reference_columns() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("source_system", sa.String(length=16), nullable=False),
        sa.Column("external_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column("synced_at", TS, nullable=False),
        sa.Column("missing_since", TS, nullable=True),
    ]


def reference_table(name: str, *extra: sa.Column) -> None:  # type: ignore[type-arg]
    op.create_table(
        name,
        *reference_columns(),
        *extra,
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}")),
        sa.UniqueConstraint("source_system", "external_id", name=op.f(f"uq_{name}_source_system")),
        schema="catalog",
    )


def number() -> sa.Numeric:  # type: ignore[type-arg]
    return sa.Numeric(precision=18, scale=6)


def upgrade() -> None:
    reference_table("warehouse", sa.Column("code", sa.String(length=64), nullable=True))
    reference_table("brand")
    reference_table(
        "product_group", sa.Column("parent_external_id", sa.BigInteger(), nullable=True)
    )
    reference_table(
        "product_category", sa.Column("parent_external_id", sa.BigInteger(), nullable=True)
    )
    reference_table("supplier")
    reference_table(
        "product",
        sa.Column("code", sa.String(length=128), nullable=True),
        sa.Column("code2", sa.String(length=128), nullable=True),
        sa.Column("code3", sa.String(length=128), nullable=True),
        sa.Column("brand_external_id", sa.BigInteger(), nullable=True),
        sa.Column("group_external_id", sa.BigInteger(), nullable=True),
        sa.Column("category_external_id", sa.BigInteger(), nullable=True),
        sa.Column("supplier_external_id", sa.BigInteger(), nullable=True),
        sa.Column("manufacturer_name", sa.String(length=256), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("product_type", sa.String(length=32), nullable=True),
        sa.Column("unit_name", sa.String(length=32), nullable=True),
        sa.Column("net_weight", number(), nullable=True),
        sa.Column("gross_weight", number(), nullable=True),
        sa.Column("length", number(), nullable=True),
        sa.Column("width", number(), nullable=True),
        sa.Column("height", number(), nullable=True),
        sa.Column("volume", number(), nullable=True),
        sa.Column("purchase_price", number(), nullable=True),
        sa.Column("reorder_multiple", number(), nullable=True),
        sa.Column("packages", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("erply_changed_at", sa.BigInteger(), nullable=True),
    )

    op.create_table(
        "raw_record",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("dataset", sa.String(length=32), nullable=False),
        sa.Column("source_key", sa.String(length=64), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("fetched_at", TS, nullable=False),
        sa.Column("sync_run_id", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_raw_record")),
        sa.UniqueConstraint("dataset", "source_key", name=op.f("uq_raw_record_dataset")),
        schema="erply",
    )
    op.create_table(
        "sync_run",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("dataset", sa.String(length=32), nullable=False),
        sa.Column("mode", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("started_at", TS, nullable=False),
        sa.Column("finished_at", TS, nullable=True),
        sa.Column("step", sa.String(length=64), nullable=True),
        sa.Column("error_code", sa.String(length=8), nullable=True),
        sa.Column("counts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("cursor", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'failed')", name=op.f("ck_sync_run_status_known")
        ),
        sa.CheckConstraint("mode IN ('full', 'incremental')", name=op.f("ck_sync_run_mode_known")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sync_run")),
        schema="erply",
    )
    op.create_index(
        "ix_sync_run_dataset_started_at",
        "sync_run",
        ["dataset", "started_at"],
        unique=False,
        schema="erply",
    )
    op.create_table(
        "sync_error",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("sync_run_id", sa.BigInteger(), nullable=False),
        sa.Column("step", sa.String(length=64), nullable=False),
        sa.Column("record_key", sa.String(length=64), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("at", TS, nullable=False),
        sa.ForeignKeyConstraint(
            ["sync_run_id"],
            ["erply.sync_run.id"],
            name=op.f("fk_sync_error_sync_run_id_sync_run"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sync_error")),
        schema="erply",
    )
    op.create_index(
        "ix_sync_error_sync_run_id", "sync_error", ["sync_run_id"], unique=False, schema="erply"
    )
    op.create_table(
        "dataset_freshness",
        sa.Column("dataset", sa.String(length=32), nullable=False),
        sa.Column("last_success_at", TS, nullable=True),
        sa.Column("last_attempt_at", TS, nullable=True),
        sa.Column("last_status", sa.String(length=16), nullable=True),
        sa.Column("last_error_code", sa.String(length=8), nullable=True),
        sa.Column("erply_since", sa.BigInteger(), nullable=True),
        sa.Column("last_full_at", TS, nullable=True),
        sa.PrimaryKeyConstraint("dataset", name=op.f("pk_dataset_freshness")),
        schema="erply",
    )


def downgrade() -> None:
    op.drop_table("dataset_freshness", schema="erply")
    op.drop_index("ix_sync_error_sync_run_id", table_name="sync_error", schema="erply")
    op.drop_table("sync_error", schema="erply")
    op.drop_index("ix_sync_run_dataset_started_at", table_name="sync_run", schema="erply")
    op.drop_table("sync_run", schema="erply")
    op.drop_table("raw_record", schema="erply")
    for name in ("product", "supplier", "product_category", "product_group", "brand", "warehouse"):
        op.drop_table(name, schema="catalog")
