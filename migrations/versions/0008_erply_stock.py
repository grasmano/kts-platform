"""Erply stock: current state and history by change (WP4, ERP-03, D-53).

Revision ID: 0008
Revises: 0007
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def quantity() -> sa.Numeric:  # type: ignore[type-arg]
    return sa.Numeric(precision=18, scale=6)


def upgrade() -> None:
    op.create_table(
        "stock_state",
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
        sa.Column("physical", quantity(), nullable=False),
        sa.Column("reserved", quantity(), nullable=False),
        sa.Column("available", quantity(), nullable=False),
        sa.Column("reconstructed_zero", sa.Boolean(), nullable=False),
        sa.Column("changed_at", TS, nullable=False),
        sa.Column("checked_at", TS, nullable=False),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["catalog.product.id"],
            name=op.f("fk_stock_state_product_id_product"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["warehouse_id"],
            ["catalog.warehouse.id"],
            name=op.f("fk_stock_state_warehouse_id_warehouse"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("product_id", "warehouse_id", name=op.f("pk_stock_state")),
        schema="erply",
    )
    op.create_table(
        "stock_history",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
        sa.Column("physical", quantity(), nullable=False),
        sa.Column("reserved", quantity(), nullable=False),
        sa.Column("reconstructed_zero", sa.Boolean(), nullable=False),
        sa.Column("valid_from", TS, nullable=False),
        sa.Column("valid_to", TS, nullable=True),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["catalog.product.id"],
            name=op.f("fk_stock_history_product_id_product"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["warehouse_id"],
            ["catalog.warehouse.id"],
            name=op.f("fk_stock_history_warehouse_id_warehouse"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stock_history")),
        schema="erply",
    )
    op.create_index(
        "ix_stock_history_product_id",
        "stock_history",
        ["product_id", "warehouse_id", "valid_from"],
        unique=False,
        schema="erply",
    )


def downgrade() -> None:
    op.drop_index("ix_stock_history_product_id", table_name="stock_history", schema="erply")
    op.drop_table("stock_history", schema="erply")
    op.drop_table("stock_state", schema="erply")
