"""Orders and Containers (WP7, slice 1; ORD-04…ORD-06): an order of a factory for a warehouse in an
order week, its versions and the lines of every version.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "supply_planner"


def upgrade() -> None:
    op.create_table(
        "supply_order",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("factory_id", sa.BigInteger(), nullable=False),
        sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
        sa.Column("order_week", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["factory_id"],
            [f"{SCHEMA}.factory.id"],
            name=op.f("fk_supply_order_factory_id_factory"),
        ),
        sa.ForeignKeyConstraint(
            ["warehouse_id"],
            ["catalog.warehouse.id"],
            name=op.f("fk_supply_order_warehouse_id_warehouse"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_supply_order")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_supply_order_group",
        "supply_order",
        ["factory_id", "warehouse_id", "order_week"],
        schema=SCHEMA,
    )
    op.create_table(
        "supply_order_version",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("confirmed_by", sa.String(length=128), nullable=True),
        sa.Column("confirmed_on", sa.Date(), nullable=True),
        sa.Column("reason", sa.String(length=256), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by_login", sa.String(length=64), nullable=False),
        sa.Column("order_id", sa.BigInteger(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("container_type_id", sa.BigInteger(), nullable=True),
        sa.Column("route_id", sa.BigInteger(), nullable=True),
        sa.Column("eta", sa.Date(), nullable=True),
        sa.ForeignKeyConstraint(
            ["order_id"],
            [f"{SCHEMA}.supply_order.id"],
            name=op.f("fk_supply_order_version_order_id_supply_order"),
        ),
        sa.ForeignKeyConstraint(
            ["container_type_id"],
            [f"{SCHEMA}.container_type.id"],
            name=op.f("fk_supply_order_version_container_type_id_container_type"),
        ),
        sa.ForeignKeyConstraint(
            ["route_id"],
            [f"{SCHEMA}.route.id"],
            name=op.f("fk_supply_order_version_route_id_route"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_supply_order_version")),
        schema=SCHEMA,
    )
    op.create_index(
        f"ix_{SCHEMA}_supply_order_version_order_id",
        "supply_order_version",
        ["order_id"],
        schema=SCHEMA,
    )
    op.create_index(
        "uq_supply_order_version_current",
        "supply_order_version",
        ["order_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("valid_to IS NULL"),
    )
    op.create_table(
        "supply_order_line",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("version_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("needed", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("recommended", sa.Numeric(precision=18, scale=6), nullable=True),
        sa.Column("unavoidable", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("result_id", sa.BigInteger(), nullable=True),
        sa.Column("po_document_id", sa.BigInteger(), nullable=True),
        sa.Column("po_stable_row_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(
            ["version_id"],
            [f"{SCHEMA}.supply_order_version.id"],
            name=op.f("fk_supply_order_line_version_id_supply_order_version"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["catalog.product.id"],
            name=op.f("fk_supply_order_line_product_id_product"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["result_id"],
            [f"{SCHEMA}.planning_result.id"],
            name=op.f("fk_supply_order_line_result_id_planning_result"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_supply_order_line")),
        sa.UniqueConstraint(
            "version_id", "product_id", name=op.f("uq_supply_order_line_version_id")
        ),
        schema=SCHEMA,
    )
    op.create_index(
        f"ix_{SCHEMA}_supply_order_line_version_id",
        "supply_order_line",
        ["version_id"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index(
        f"ix_{SCHEMA}_supply_order_line_version_id", table_name="supply_order_line", schema=SCHEMA
    )
    op.drop_table("supply_order_line", schema=SCHEMA)
    op.drop_index(
        "uq_supply_order_version_current", table_name="supply_order_version", schema=SCHEMA
    )
    op.drop_index(
        f"ix_{SCHEMA}_supply_order_version_order_id",
        table_name="supply_order_version",
        schema=SCHEMA,
    )
    op.drop_table("supply_order_version", schema=SCHEMA)
    op.drop_index("ix_supply_order_group", table_name="supply_order", schema=SCHEMA)
    op.drop_table("supply_order", schema=SCHEMA)
