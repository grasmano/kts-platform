"""Catalog reference data set by people (WP5, D-69): the legal entity, warehouse roles, classes of
sales document types.

Roles, classes and the legal entity's name are versions: one current row per key (``valid_to``
is empty), enforced by a partial unique index. The one legal entity of V1 is created here, without a
name: the administrator sets it, nothing is invented (CAT-01).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-01
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "catalog"


def _change_columns() -> list[sa.Column[Any]]:
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("reason", sa.String(length=256), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by_login", sa.String(length=64), nullable=False),
    ]


def _version_columns() -> list[sa.Column[Any]]:
    return [
        *_change_columns(),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("confirmed_by", sa.String(length=128), nullable=True),
        sa.Column("confirmed_on", sa.Date(), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "legal_entity",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_legal_entity")),
        schema=SCHEMA,
    )
    op.execute(sa.text("INSERT INTO catalog.legal_entity (created_at) VALUES (now())"))
    op.create_table(
        "legal_entity_name",
        *_change_columns(),
        sa.Column("legal_entity_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column("erply_account", sa.String(length=16), nullable=True),
        sa.ForeignKeyConstraint(
            ["legal_entity_id"],
            [f"{SCHEMA}.legal_entity.id"],
            name=op.f("fk_legal_entity_name_legal_entity_id_legal_entity"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_legal_entity_name")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_catalog_legal_entity_name_legal_entity_id",
        "legal_entity_name",
        ["legal_entity_id"],
        schema=SCHEMA,
    )
    op.create_index(
        "uq_legal_entity_name_current",
        "legal_entity_name",
        ["legal_entity_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("valid_to IS NULL"),
    )

    op.create_table(
        "warehouse_role",
        *_version_columns(),
        sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["warehouse_id"],
            [f"{SCHEMA}.warehouse.id"],
            name=op.f("fk_warehouse_role_warehouse_id_warehouse"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_warehouse_role")),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_catalog_warehouse_role_warehouse_id", "warehouse_role", ["warehouse_id"], schema=SCHEMA
    )
    op.create_index(
        "uq_warehouse_role_current",
        "warehouse_role",
        ["warehouse_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("valid_to IS NULL"),
    )

    op.create_table(
        "document_type_class",
        *_version_columns(),
        sa.Column("document_source", sa.String(length=16), nullable=False),
        sa.Column("doc_type", sa.String(length=32), nullable=False),
        sa.Column("doc_class", sa.String(length=16), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_type_class")),
        schema=SCHEMA,
    )
    op.create_index(
        "uq_document_type_class_current",
        "document_type_class",
        ["document_source", "doc_type"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("valid_to IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_document_type_class_current", table_name="document_type_class", schema=SCHEMA)
    op.drop_table("document_type_class", schema=SCHEMA)
    op.drop_index("uq_warehouse_role_current", table_name="warehouse_role", schema=SCHEMA)
    op.drop_index(
        "ix_catalog_warehouse_role_warehouse_id", table_name="warehouse_role", schema=SCHEMA
    )
    op.drop_table("warehouse_role", schema=SCHEMA)
    op.drop_index("uq_legal_entity_name_current", table_name="legal_entity_name", schema=SCHEMA)
    op.drop_index(
        "ix_catalog_legal_entity_name_legal_entity_id",
        table_name="legal_entity_name",
        schema=SCHEMA,
    )
    op.drop_table("legal_entity_name", schema=SCHEMA)
    op.drop_table("legal_entity", schema=SCHEMA)
