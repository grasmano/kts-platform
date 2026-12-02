"""Supply Planner product parameters (WP6, slice 2; SUP-02, SUP-07, SUP-11, D-13, D-14): the
parameters of a product, and of a product in a warehouse, each a stable entity with versions.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-02
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "supply_planner"


def _entity(name: str) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}")),
        schema=SCHEMA,
    )


def _fk(table: str, column: str, target_schema: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column],
        [f"{target_schema}.{target}.id"],
        name=op.f(f"fk_{table}_{column}_{target}"),
        ondelete="RESTRICT" if target_schema == "catalog" else None,
    )


def _version(
    name: str,
    entity: str,
    columns: list[sa.Column[Any]],
    constraints: Sequence[sa.ForeignKeyConstraint] = (),
) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("confirmed_by", sa.String(length=128), nullable=True),
        sa.Column("confirmed_on", sa.Date(), nullable=True),
        sa.Column("reason", sa.String(length=256), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by_login", sa.String(length=64), nullable=False),
        sa.Column(f"{entity}_id", sa.BigInteger(), nullable=False),
        *columns,
        _fk(name, f"{entity}_id", SCHEMA, entity),
        *constraints,
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}")),
        schema=SCHEMA,
    )
    op.create_index(f"ix_{SCHEMA}_{name}_{entity}_id", name, [f"{entity}_id"], schema=SCHEMA)
    op.create_index(
        f"uq_{name}_current",
        name,
        [f"{entity}_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("valid_to IS NULL"),
    )


def upgrade() -> None:
    op.create_table(
        "sku",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        _fk("sku", "product_id", "catalog", "product"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sku")),
        sa.UniqueConstraint("product_id", name=op.f("uq_sku_product_id")),
        schema=SCHEMA,
    )
    _version(
        "sku_version",
        "sku",
        [
            sa.Column("factory_id", sa.BigInteger(), nullable=True),
            sa.Column("purchase_price", sa.Numeric(precision=18, scale=6), nullable=True),
            sa.Column("currency", sa.String(length=3), nullable=True),
            sa.Column("moq", sa.Numeric(precision=18, scale=6), nullable=True),
            sa.Column("order_multiple", sa.Numeric(precision=18, scale=6), nullable=True),
            sa.Column("pack_volume_m3", sa.Numeric(precision=12, scale=6), nullable=True),
            sa.Column("pack_weight_kg", sa.Numeric(precision=12, scale=3), nullable=True),
            sa.Column("analog_product_id", sa.BigInteger(), nullable=True),
            sa.Column("analog_coefficient", sa.Numeric(precision=8, scale=4), nullable=True),
            sa.Column("lifecycle", sa.String(length=16), nullable=False),
        ],
        [
            _fk("sku_version", "factory_id", SCHEMA, "factory"),
            _fk("sku_version", "analog_product_id", "catalog", "product"),
        ],
    )
    op.create_table(
        "sku_warehouse",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
        _fk("sku_warehouse", "product_id", "catalog", "product"),
        _fk("sku_warehouse", "warehouse_id", "catalog", "warehouse"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sku_warehouse")),
        sa.UniqueConstraint("product_id", "warehouse_id", name=op.f("uq_sku_warehouse_product_id")),
        schema=SCHEMA,
    )
    _version(
        "sku_warehouse_version",
        "sku_warehouse",
        [
            sa.Column("sales_start", sa.Date(), nullable=True),
            sa.Column("reserve_kind", sa.String(length=8), nullable=True),
            sa.Column("reserve_value", sa.Numeric(precision=18, scale=6), nullable=True),
            sa.Column("growth_pct", sa.Numeric(precision=8, scale=3), nullable=True),
            sa.Column("seasonality", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
            sa.Column("blend_weight", sa.Numeric(precision=5, scale=4), nullable=True),
        ],
    )


def downgrade() -> None:
    for name, entity in (("sku_warehouse_version", "sku_warehouse"), ("sku_version", "sku")):
        op.drop_index(f"uq_{name}_current", table_name=name, schema=SCHEMA)
        op.drop_index(f"ix_{SCHEMA}_{name}_{entity}_id", table_name=name, schema=SCHEMA)
        op.drop_table(name, schema=SCHEMA)
    op.drop_table("sku_warehouse", schema=SCHEMA)
    op.drop_table("sku", schema=SCHEMA)
