"""Supply Planner business rules and runs (WP6, slice 11; SUP-13, SUP-15, D-47, D-49): the
rule registry with versions, runs and their results per product and warehouse.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-02
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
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
        "business_rule",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_business_rule")),
        sa.UniqueConstraint("code", name=op.f("uq_business_rule_code")),
        schema=SCHEMA,
    )
    _version(
        "business_rule_version",
        "business_rule",
        [
            sa.Column("value", sa.String(length=32), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
        ],
    )
    op.create_table(
        "planning_run",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("trigger", sa.String(length=32), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("first_week", sa.Date(), nullable=False),
        sa.Column("algorithm", sa.String(length=16), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("data_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stale", sa.Boolean(), nullable=False),
        sa.Column("settings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("rules", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("pairs", sa.Integer(), nullable=False),
        sa.Column("inputs_hash", sa.String(length=64), nullable=True),
        sa.Column("results_hash", sa.String(length=64), nullable=True),
        sa.Column("error", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_planning_run")),
        schema=SCHEMA,
    )
    op.create_table(
        "planning_result",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
        sa.Column("inputs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("inputs_hash", sa.String(length=64), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("result_hash", sa.String(length=64), nullable=False),
        sa.Column("risk_week", sa.Date(), nullable=True),
        sa.Column("deadline", sa.Date(), nullable=True),
        sa.Column("quantity", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("flags", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("changes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"],
            [f"{SCHEMA}.planning_run.id"],
            name=op.f("fk_planning_result_run_id_planning_run"),
            ondelete="CASCADE",
        ),
        _fk("planning_result", "product_id", "catalog", "product"),
        _fk("planning_result", "warehouse_id", "catalog", "warehouse"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_planning_result")),
        sa.UniqueConstraint(
            "run_id", "product_id", "warehouse_id", name=op.f("uq_planning_result_run_id")
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("planning_result", schema=SCHEMA)
    op.drop_table("planning_run", schema=SCHEMA)
    name, entity = "business_rule_version", "business_rule"
    op.drop_index(f"uq_{name}_current", table_name=name, schema=SCHEMA)
    op.drop_index(f"ix_{SCHEMA}_{name}_{entity}_id", table_name=name, schema=SCHEMA)
    op.drop_table(name, schema=SCHEMA)
    op.drop_table(entity, schema=SCHEMA)
