"""Erply sales and purchase document rows (WP4, ERP-04, ERP-05, D-18).

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def line_columns() -> list[sa.Column]:  # type: ignore[type-arg]
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("source_system", sa.String(length=16), nullable=False),
        sa.Column("document_id", sa.BigInteger(), nullable=False),
        sa.Column("stable_row_id", sa.BigInteger(), nullable=False),
        sa.Column("doc_type", sa.String(length=32), nullable=False),
        sa.Column("doc_number", sa.String(length=64), nullable=True),
        sa.Column("doc_date", sa.Date(), nullable=True),
        sa.Column("warehouse_external_id", sa.BigInteger(), nullable=True),
        sa.Column("product_external_id", sa.BigInteger(), nullable=True),
        sa.Column("amount", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("confirmed", sa.Boolean(), nullable=True),
        sa.Column("base_documents", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("erply_changed_at", sa.BigInteger(), nullable=True),
        sa.Column("synced_at", TS, nullable=False),
        sa.Column("removed_at", TS, nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "sales_line",
        *line_columns(),
        sa.Column("shipping_date", sa.Date(), nullable=True),
        sa.Column("client_external_id", sa.BigInteger(), nullable=True),
        sa.Column("invoice_state", sa.String(length=32), nullable=True),
        sa.Column("reserve_goods", sa.Boolean(), nullable=False),
        sa.Column("reserve_until", sa.Date(), nullable=True),
        sa.Column("follow_up_documents", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sales_line")),
        sa.UniqueConstraint(
            "source_system",
            "document_id",
            "stable_row_id",
            name=op.f("uq_sales_line_source_system"),
        ),
        schema="erply",
    )
    op.create_index(
        "ix_sales_line_product_external_id",
        "sales_line",
        ["product_external_id", "doc_date"],
        unique=False,
        schema="erply",
    )
    op.create_table(
        "purchase_line",
        *line_columns(),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("supplier_external_id", sa.BigInteger(), nullable=True),
        sa.Column("delivery_date", sa.Date(), nullable=True),
        sa.Column("unit_cost", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_purchase_line")),
        sa.UniqueConstraint(
            "source_system",
            "document_id",
            "stable_row_id",
            name=op.f("uq_purchase_line_source_system"),
        ),
        schema="erply",
    )
    op.create_index(
        "ix_purchase_line_product_external_id",
        "purchase_line",
        ["product_external_id"],
        unique=False,
        schema="erply",
    )


def downgrade() -> None:
    op.drop_index(
        "ix_purchase_line_product_external_id", table_name="purchase_line", schema="erply"
    )
    op.drop_table("purchase_line", schema="erply")
    op.drop_index("ix_sales_line_product_external_id", table_name="sales_line", schema="erply")
    op.drop_table("sales_line", schema="erply")
