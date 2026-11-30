"""Core: credentials of integrations, encrypted, in versions (D-64, D-59).

``core.integration_credential`` holds the Erply credentials (and those of later integrations)
entered by an administrator in the web interface. The password is encrypted with
``KTS_SECRET_KEYS``; only the active version holds it. The application role gets DML through the
default privileges of migration 0002.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "integration_credential",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("integration", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("account", sa.String(length=64), nullable=False),
        sa.Column("username", sa.String(length=128), nullable=False),
        sa.Column("secret_enc", sa.Text(), nullable=True),
        sa.Column("key_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by_login", sa.String(length=72), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rights_mark", sa.String(length=16), nullable=False),
        sa.Column("rights_marked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rights_marked_by_login", sa.String(length=72), nullable=True),
        sa.CheckConstraint(
            "status IN ('active', 'superseded', 'removed')",
            name=op.f("ck_integration_credential_status_known"),
        ),
        sa.CheckConstraint(
            "rights_mark IN ('none', 'development', 'verified')",
            name=op.f("ck_integration_credential_rights_mark_known"),
        ),
        sa.CheckConstraint(
            "(status = 'active') = (secret_enc IS NOT NULL AND key_id IS NOT NULL)",
            name=op.f("ck_integration_credential_secret_only_when_active"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_integration_credential")),
        sa.UniqueConstraint(
            "integration", "version", name=op.f("uq_integration_credential_integration")
        ),
        schema="core",
    )
    op.create_index(
        "uq_integration_credential_active",
        "integration_credential",
        ["integration"],
        unique=True,
        schema="core",
        postgresql_where=sa.text("status = 'active'"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_integration_credential_active", table_name="integration_credential", schema="core"
    )
    op.drop_table("integration_credential", schema="core")
