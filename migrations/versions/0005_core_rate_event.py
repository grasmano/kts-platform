"""Core: rate limit of actions of a signed-in person other than sign-in (CORE-03, review WP3).

``core.rate_event`` holds one row per limited action (an upload) for a minute's quota per person,
as ``core.login_attempt`` does for sign-in per IP. The application role gets DML through the
default privileges of migration 0002.

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rate_event",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("subject", sa.String(length=64), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rate_event")),
        schema="core",
    )
    op.create_index(
        "ix_rate_event_scope_subject_at",
        "rate_event",
        ["scope", "subject", "at"],
        unique=False,
        schema="core",
    )


def downgrade() -> None:
    op.drop_index("ix_rate_event_scope_subject_at", table_name="rate_event", schema="core")
    op.drop_table("rate_event", schema="core")
