"""Orders and Containers (WP7, slice 3; ORD-03, D-36): how many containers an order version lays
its lines into.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "supply_planner"


def upgrade() -> None:
    op.add_column(
        "supply_order_version",
        sa.Column("container_count", sa.Integer(), nullable=True),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_column("supply_order_version", "container_count", schema=SCHEMA)
