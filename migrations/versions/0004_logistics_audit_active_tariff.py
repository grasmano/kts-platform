"""Logistics Invoice Audit: one price list in force per start day, kept by the database (WP3).

R068 was checked by the activation only: two activations at the same moment could both find no
rival and both succeed (review WP3). A partial unique index over the versions in force refuses
the second; the activation turns that refusal into its usual message (E2xxx "start taken").

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-29
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "logistics_audit"


def upgrade() -> None:
    op.create_index(
        "uq_tariff_version_active_start",
        "tariff_version",
        ["carrier", "service_kind", "valid_from"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("status = 'active'"),
    )


def downgrade() -> None:
    op.drop_index("uq_tariff_version_active_start", table_name="tariff_version", schema=SCHEMA)
