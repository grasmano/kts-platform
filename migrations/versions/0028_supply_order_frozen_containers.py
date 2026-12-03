"""Orders and Containers (WP7, review): the containers of an approved order frozen in its version,
each with its own ETA (ORD-05, ORD-06).

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "supply_planner"


def upgrade() -> None:
    op.create_table(
        "supply_order_container",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("version_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("volume", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("weight", sa.Numeric(precision=18, scale=3), nullable=False),
        sa.Column("volume_cap", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("weight_cap", sa.Numeric(precision=18, scale=3), nullable=False),
        sa.Column("eta", sa.Date(), nullable=True),
        sa.Column("parts", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["version_id"],
            [f"{SCHEMA}.supply_order_version.id"],
            name=op.f("fk_supply_order_container_version_id_supply_order_version"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_supply_order_container")),
        sa.UniqueConstraint(
            "version_id", "position", name=op.f("uq_supply_order_container_version_id")
        ),
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("supply_order_container", schema=SCHEMA)
