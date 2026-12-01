"""Erply sync runs record the account they read from (WP4 review: no mixing of accounts).

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "sync_run", sa.Column("account", sa.String(length=16), nullable=True), schema="erply"
    )


def downgrade() -> None:
    op.drop_column("sync_run", "account", schema="erply")
