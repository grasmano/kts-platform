"""Erply: when a failed run ended, and the account's quota pause (WP4 verification review).

- ``dataset_freshness.last_finished_at``: the pause after a failure counts from the end of the
  failed run, not from its start.
- ``account_state.quota_until``: after Erply's hourly quota (1002) nothing is sent for the account
  until then, by any job, queued or new.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dataset_freshness",
        sa.Column("last_finished_at", sa.DateTime(timezone=True), nullable=True),
        schema="erply",
    )
    op.create_table(
        "account_state",
        sa.Column("account", sa.String(length=16), nullable=False),
        sa.Column("quota_until", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("account", name=op.f("pk_account_state")),
        schema="erply",
    )


def downgrade() -> None:
    op.drop_table("account_state", schema="erply")
    op.drop_column("dataset_freshness", "last_finished_at", schema="erply")
