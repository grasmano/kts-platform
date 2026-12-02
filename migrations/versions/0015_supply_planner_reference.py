"""Supply Planner reference data (WP5, D-65, D-68, D-69): manufacturers and container types, each a
stable entity with versions (one current version per entity, partial unique index).

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-01
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | None = "0014"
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


def _version(name: str, entity: str, columns: list[sa.Column[Any]]) -> None:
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
        sa.ForeignKeyConstraint(
            [f"{entity}_id"],
            [f"{SCHEMA}.{entity}.id"],
            name=op.f(f"fk_{name}_{entity}_id_{entity}"),
        ),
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
    _entity("manufacturer")
    _version(
        "manufacturer_version",
        "manufacturer",
        [
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("in_module", sa.Boolean(), nullable=False),
            sa.Column(
                "brand_external_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False
            ),
            sa.Column(
                "supplier_external_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False
            ),
        ],
    )
    _entity("container_type")
    _version(
        "container_type_version",
        "container_type",
        [
            sa.Column("name", sa.String(length=64), nullable=False),
            sa.Column("volume_m3", sa.Numeric(precision=10, scale=3), nullable=False),
            sa.Column("max_weight_kg", sa.Numeric(precision=10, scale=1), nullable=False),
            sa.Column("constraints", sa.String(length=256), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False),
        ],
    )


def downgrade() -> None:
    for name, entity in (
        ("container_type_version", "container_type"),
        ("manufacturer_version", "manufacturer"),
    ):
        op.drop_index(f"uq_{name}_current", table_name=name, schema=SCHEMA)
        op.drop_index(f"ix_{SCHEMA}_{name}_{entity}_id", table_name=name, schema=SCHEMA)
        op.drop_table(name, schema=SCHEMA)
        op.drop_table(entity, schema=SCHEMA)
