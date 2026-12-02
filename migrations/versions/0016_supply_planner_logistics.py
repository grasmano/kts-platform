"""Supply Planner logistics (WP6, slice 1; SUP-03, D-62, D-68): factories with their calendars,
ports, routes with the days of each stage, and the queue of recalculations (D-47).

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-02
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "supply_planner"
STAGES = (
    "preparation_days",
    "production_days",
    "to_port_days",
    "sea_days",
    "port_customs_days",
    "to_warehouse_days",
    "receiving_days",
)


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
    _entity("factory")
    _version(
        "factory_version",
        "factory",
        [
            sa.Column("manufacturer_id", sa.BigInteger(), nullable=False),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("default_moq", sa.Numeric(precision=18, scale=6), nullable=True),
            sa.Column("default_multiple", sa.Numeric(precision=18, scale=6), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False),
        ],
        [_fk("factory_version", "manufacturer_id", SCHEMA, "manufacturer")],
    )
    op.create_index(
        f"ix_{SCHEMA}_factory_version_manufacturer_id",
        "factory_version",
        ["manufacturer_id"],
        schema=SCHEMA,
    )
    _version(
        "factory_calendar_version",
        "factory",
        [
            sa.Column("weekdays", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("closures", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        ],
    )
    _entity("port")
    _version(
        "port_version",
        "port",
        [
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("code", sa.String(length=16), nullable=True),
            sa.Column("active", sa.Boolean(), nullable=False),
        ],
    )
    _entity("route")
    _version(
        "route_version",
        "route",
        [
            sa.Column("factory_id", sa.BigInteger(), nullable=False),
            sa.Column("port_from_id", sa.BigInteger(), nullable=False),
            sa.Column("port_to_id", sa.BigInteger(), nullable=False),
            sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("is_default", sa.Boolean(), nullable=False),
            sa.Column("active", sa.Boolean(), nullable=False),
            *(sa.Column(stage, sa.Integer(), nullable=True) for stage in STAGES),
        ],
        [
            _fk("route_version", "factory_id", SCHEMA, "factory"),
            _fk("route_version", "port_from_id", SCHEMA, "port"),
            _fk("route_version", "port_to_id", SCHEMA, "port"),
            _fk("route_version", "warehouse_id", "catalog", "warehouse"),
        ],
    )
    op.create_index(
        "uq_route_version_default",
        "route_version",
        ["factory_id", "warehouse_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("valid_to IS NULL AND is_default"),
    )
    op.create_table(
        "recalc_request",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("scope", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("cause", sa.String(length=32), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requested_by_login", sa.String(length=64), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recalc_request")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_recalc_request_pending",
        "recalc_request",
        ["id"],
        schema=SCHEMA,
        postgresql_where=sa.text("done_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_recalc_request_pending", table_name="recalc_request", schema=SCHEMA)
    op.drop_table("recalc_request", schema=SCHEMA)
    op.drop_index("uq_route_version_default", table_name="route_version", schema=SCHEMA)
    op.drop_index(
        f"ix_{SCHEMA}_factory_version_manufacturer_id", table_name="factory_version", schema=SCHEMA
    )
    for name, entity in (
        ("route_version", "route"),
        ("port_version", "port"),
        ("factory_calendar_version", "factory"),
        ("factory_version", "factory"),
    ):
        op.drop_index(f"uq_{name}_current", table_name=name, schema=SCHEMA)
        op.drop_index(f"ix_{SCHEMA}_{name}_{entity}_id", table_name=name, schema=SCHEMA)
        op.drop_table(name, schema=SCHEMA)
    for entity in ("route", "port", "factory"):
        op.drop_table(entity, schema=SCHEMA)
