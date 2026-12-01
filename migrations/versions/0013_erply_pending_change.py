"""Erply: conclusions about absence wait for the run's success (WP4 verification review, cycle 6).

``pending_change`` holds what a run concluded about things Erply no longer has - documents in the
deletion log or not returned by id, catalogue rows missing from a full reading. They are applied
in the transaction that marks the run successful; a failed run leaves none applied, and a resumed
run carries them on.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pending_change",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("sync_run_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("target", sa.String(length=32), nullable=False),
        sa.Column("ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["sync_run_id"],
            ["erply.sync_run.id"],
            name=op.f("fk_pending_change_sync_run_id_sync_run"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_pending_change")),
        schema="erply",
    )
    op.create_index(
        "ix_pending_change_sync_run_id",
        "pending_change",
        ["sync_run_id"],
        unique=False,
        schema="erply",
    )


def downgrade() -> None:
    op.drop_index("ix_pending_change_sync_run_id", table_name="pending_change", schema="erply")
    op.drop_table("pending_change", schema="erply")
