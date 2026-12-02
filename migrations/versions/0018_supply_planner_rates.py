"""Supply Planner rates (WP6, slice 3; SUP-17, SUP-18, D-51, D-68): freight rates of a route x
container type over a period, the holding rate, exchange rates to EUR — stable entities with
versions.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-02
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | None = "0017"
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
    _plain_entity("freight_rate")
    _version(
        "freight_rate_version",
        "freight_rate",
        [
            sa.Column("route_id", sa.BigInteger(), nullable=False),
            sa.Column("container_type_id", sa.BigInteger(), nullable=False),
            sa.Column("period_start", sa.Date(), nullable=False),
            sa.Column("period_end", sa.Date(), nullable=True),
            sa.Column("amount", sa.Numeric(precision=18, scale=2), nullable=False),
            sa.Column("currency", sa.String(length=3), nullable=False),
            sa.Column("includes", sa.String(length=256), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False),
        ],
        [
            _fk("freight_rate_version", "route_id", SCHEMA, "route"),
            _fk("freight_rate_version", "container_type_id", SCHEMA, "container_type"),
        ],
    )
    _plain_entity("holding_rate")
    _version(
        "holding_rate_version",
        "holding_rate",
        [sa.Column("percent_a_year", sa.Numeric(precision=7, scale=3), nullable=False)],
    )
    _plain_entity(
        "exchange_rate",
        sa.Column("currency", sa.String(length=3), nullable=False),
        unique="currency",
    )
    _version(
        "exchange_rate_version",
        "exchange_rate",
        [sa.Column("eur_per_unit", sa.Numeric(precision=18, scale=8), nullable=False)],
    )


def downgrade() -> None:
    for name, entity in (
        ("exchange_rate_version", "exchange_rate"),
        ("holding_rate_version", "holding_rate"),
        ("freight_rate_version", "freight_rate"),
    ):
        op.drop_index(f"uq_{name}_current", table_name=name, schema=SCHEMA)
        op.drop_index(f"ix_{SCHEMA}_{name}_{entity}_id", table_name=name, schema=SCHEMA)
        op.drop_table(name, schema=SCHEMA)
        op.drop_table(entity, schema=SCHEMA)
