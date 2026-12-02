"""Supply Planner fixes of the WP6 data review: the stock of warehouses without Erply, the one
holding rate kept one by the database, the run that took a recalculation request, tokens of
card forms already handled, the index of a pair's results.

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-02
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "supply_planner"


def upgrade() -> None:
    op.create_table(
        "manual_stock",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        sa.Column("warehouse_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["catalog.product.id"],
            name=op.f("fk_manual_stock_product_id_product"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["warehouse_id"],
            ["catalog.warehouse.id"],
            name=op.f("fk_manual_stock_warehouse_id_warehouse"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_manual_stock")),
        sa.UniqueConstraint("product_id", "warehouse_id", name=op.f("uq_manual_stock_product_id")),
        schema=SCHEMA,
    )
    name = "manual_stock_version"
    op.create_table(
        name,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("origin", sa.String(length=16), nullable=False),
        sa.Column("confirmed_by", sa.String(length=128), nullable=True),
        sa.Column("confirmed_on", sa.Date(), nullable=True),
        sa.Column("reason", sa.String(length=256), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_user_id", sa.BigInteger(), nullable=True),
        sa.Column("created_by_login", sa.String(length=64), nullable=False),
        sa.Column("manual_stock_id", sa.BigInteger(), nullable=False),
        sa.Column("counted_on", sa.Date(), nullable=False),
        sa.Column("physical", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.Column("reserved", sa.Numeric(precision=18, scale=6), nullable=False),
        sa.ForeignKeyConstraint(
            ["manual_stock_id"],
            [f"{SCHEMA}.manual_stock.id"],
            name=op.f("fk_manual_stock_version_manual_stock_id_manual_stock"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{name}")),
        schema=SCHEMA,
    )
    op.create_index(f"ix_{SCHEMA}_{name}_manual_stock_id", name, ["manual_stock_id"], schema=SCHEMA)
    op.create_index(
        f"uq_{name}_current",
        name,
        ["manual_stock_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_where=sa.text("valid_to IS NULL"),
    )
    op.create_table(
        "form_submission",
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("token", name=op.f("pk_form_submission")),
        schema=SCHEMA,
    )
    op.create_index(
        f"ix_{SCHEMA}_form_submission_created_at",
        "form_submission",
        ["created_at"],
        schema=SCHEMA,
    )
    op.add_column(
        "recalc_request",
        sa.Column("run_id", sa.BigInteger(), nullable=True),
        schema=SCHEMA,
    )
    op.create_foreign_key(
        op.f("fk_recalc_request_run_id_planning_run"),
        "recalc_request",
        "planning_run",
        ["run_id"],
        ["id"],
        source_schema=SCHEMA,
        referent_schema=SCHEMA,
        ondelete="SET NULL",
    )
    # The one holding rate of the module: two first saves at once cannot make two (review WP6).
    op.create_index(
        "uq_holding_rate_one",
        "holding_rate",
        [sa.text("(true)")],
        unique=True,
        schema=SCHEMA,
    )
    op.create_index(
        "ix_planning_result_pair",
        "planning_result",
        ["product_id", "warehouse_id", "run_id"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_planning_result_pair", table_name="planning_result", schema=SCHEMA)
    op.drop_index("uq_holding_rate_one", table_name="holding_rate", schema=SCHEMA)
    op.drop_constraint(
        op.f("fk_recalc_request_run_id_planning_run"),
        "recalc_request",
        schema=SCHEMA,
        type_="foreignkey",
    )
    op.drop_column("recalc_request", "run_id", schema=SCHEMA)
    op.drop_index(
        f"ix_{SCHEMA}_form_submission_created_at", table_name="form_submission", schema=SCHEMA
    )
    op.drop_table("form_submission", schema=SCHEMA)
    name = "manual_stock_version"
    op.drop_index(f"uq_{name}_current", table_name=name, schema=SCHEMA)
    op.drop_index(f"ix_{SCHEMA}_{name}_manual_stock_id", table_name=name, schema=SCHEMA)
    op.drop_table(name, schema=SCHEMA)
    op.drop_table("manual_stock", schema=SCHEMA)
