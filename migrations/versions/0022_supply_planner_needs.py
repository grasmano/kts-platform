"""Supply Planner confirmed needs (WP6, slice 7; SUP-08a, D-18): needs, their links to Erply
lines and manual allocations of shipping lines, with versions.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-02
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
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
    _plain_entity("confirmed_need")
    _version(
        "confirmed_need_version",
        "confirmed_need",
        [
            sa.Column("product_id", sa.BigInteger(), nullable=False),
            sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
            sa.Column("week", sa.Date(), nullable=False),
            sa.Column("quantity", sa.Numeric(precision=18, scale=6), nullable=False),
            sa.Column("source", sa.String(length=128), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False),
        ],
        [
            _fk("confirmed_need_version", "product_id", "catalog", "product"),
            _fk("confirmed_need_version", "warehouse_id", "catalog", "warehouse"),
        ],
    )
    _plain_entity("need_link")
    _version(
        "need_link_version",
        "need_link",
        [
            sa.Column("confirmed_need_id", sa.BigInteger(), nullable=False),
            sa.Column("document_id", sa.BigInteger(), nullable=False),
            sa.Column("stable_row_id", sa.BigInteger(), nullable=False),
            sa.Column("quantity", sa.Numeric(precision=18, scale=6), nullable=False),
            sa.Column("is_sale", sa.Boolean(), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False),
        ],
        [_fk("need_link_version", "confirmed_need_id", SCHEMA, "confirmed_need")],
    )
    op.create_index(
        "uq_need_link_version_line",
        "need_link_version",
        ["document_id", "stable_row_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("valid_to IS NULL AND active"),
    )
    op.create_table(
        "allocation",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("document_id", sa.BigInteger(), nullable=False),
        sa.Column("stable_row_id", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_allocation")),
        sa.UniqueConstraint("document_id", "stable_row_id", name=op.f("uq_allocation_document_id")),
        schema=SCHEMA,
    )
    _version(
        "allocation_version",
        "allocation",
        [
            sa.Column("parts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False),
        ],
    )


def downgrade() -> None:
    op.drop_index("uq_need_link_version_line", table_name="need_link_version", schema=SCHEMA)
    for name, entity in (
        ("allocation_version", "allocation"),
        ("need_link_version", "need_link"),
        ("confirmed_need_version", "confirmed_need"),
    ):
        op.drop_index(f"uq_{name}_current", table_name=name, schema=SCHEMA)
        op.drop_index(f"ix_{SCHEMA}_{name}_{entity}_id", table_name=name, schema=SCHEMA)
        op.drop_table(name, schema=SCHEMA)
        op.drop_table(entity, schema=SCHEMA)
