"""Catalog reference data set by people (WP5, D-69): the legal entity, warehouse roles, classes of
sales document types.

Roles and classes are versions: one current row per warehouse or document type (``valid_to`` is
empty), enforced by a partial unique index. The one legal entity of V1 is created here, without a
name: the administrator sets it, nothing is invented (CAT-01).

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "catalog"


def _version_columns() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("confirmed_source", sa.String(length=256), nullable=True),
        sa.Column("reason", sa.String(length=256), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by_login", sa.String(length=64), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "legal_entity",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("name", sa.String(length=256), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by_login", sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_legal_entity")),
        schema=SCHEMA,
    )
    op.execute(sa.text("INSERT INTO catalog.legal_entity (name) VALUES (NULL)"))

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
    op.drop_table("legal_entity", schema=SCHEMA)
