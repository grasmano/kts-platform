"""Erply freshness marks belong to an account (WP4 verification review, cycle 3).

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-01
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "dataset_freshness",
        sa.Column("account", sa.String(length=16), nullable=True),
        schema="erply",
    )


def downgrade() -> None:
    op.drop_column("dataset_freshness", "account", schema="erply")
