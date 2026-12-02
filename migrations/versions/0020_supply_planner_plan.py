"""Supply Planner manual plan (WP6, slice 5; SUP-06, D-13): the plan of a product in a warehouse
with versions.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-02
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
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


def _plain_entity(name: str, *columns: sa.Column[Any], unique: str | None = None) -> None:
    extra: list[Any] = []
    if unique is not None:
        extra.append(sa.UniqueConstraint(unique, name=op.f(f"uq_{name}_{unique}")))
    op.create_table(
        name,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        *columns,
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}")),
        *extra,
        schema=SCHEMA,
    )


def upgrade() -> None:
    op.create_table(
        "manual_plan",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
        _fk("manual_plan", "product_id", "catalog", "product"),
        _fk("manual_plan", "warehouse_id", "catalog", "warehouse"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_manual_plan")),
        sa.UniqueConstraint("product_id", "warehouse_id", name=op.f("uq_manual_plan_product_id")),
        schema=SCHEMA,
    )
    _version(
        "manual_plan_version",
        "manual_plan",
        [
            sa.Column("weeks", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("tool", sa.String(length=16), nullable=False),
        ],
    )


def downgrade() -> None:
    op.drop_index("uq_manual_plan_version_current", table_name="manual_plan_version", schema=SCHEMA)
    op.drop_index(
        f"ix_{SCHEMA}_manual_plan_version_manual_plan_id",
        table_name="manual_plan_version",
        schema=SCHEMA,
    )
    op.drop_table("manual_plan_version", schema=SCHEMA)
    op.drop_table("manual_plan", schema=SCHEMA)
