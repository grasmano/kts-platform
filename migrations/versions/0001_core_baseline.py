"""Core baseline: module schemas and the background job journal.

Revision ID: 0001
Revises:
Create Date: 2026-11-25
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# ``core`` is created by env.py before the version table; the rest belong to the modules (D-06).
MODULE_SCHEMAS = ("erply", "catalog", "logistics_audit", "supply_planner", "pricing")


def upgrade() -> None:
    for schema in MODULE_SCHEMAS:
        op.execute(sa.text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))

    op.create_table(
        "job_run",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("job_type", sa.String(length=64), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("requested_by", sa.String(length=64), nullable=False),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=8), nullable=True),
        sa.Column("error_step", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'succeeded', 'failed')",
            name=op.f("ck_job_run_status_known"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_run")),
        schema="core",
    )
    op.create_index(
        "ix_job_run_status_queued_at", "job_run", ["status", "queued_at"], schema="core"
    )
    op.create_index(
        "uq_job_run_queued",
        "job_run",
        ["job_type", "params"],
        unique=True,
        schema="core",
        postgresql_where=sa.text("status = 'queued'"),
    )


def downgrade() -> None:
    op.drop_index("uq_job_run_queued", table_name="job_run", schema="core")
    op.drop_index("ix_job_run_status_queued_at", table_name="job_run", schema="core")
    op.drop_table("job_run", schema="core")
    for schema in reversed(MODULE_SCHEMAS):
        op.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}"'))
