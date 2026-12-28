"""Wise sweeps, buyer service fee and commission per product / service

New columns (the money ones default to 0, so existing rows and the code running before this are unaffected) and three new tables. No data is changed.

Revision ID: y6f0d4b8c3e5
Revises: x5e9c3a7b2d4
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "y6f0d4b8c3e5"
down_revision = "x5e9c3a7b2d4"
branch_labels = None
depends_on = None

MONEY, RATE, PERCENT = sa.Numeric(20, 4), sa.Numeric(24, 10), sa.Numeric(9, 6)
OPEN_SWEEPS = "status IN ('submitting', 'pending', 'unknown')"


def _money(name):
    return sa.Column(name, MONEY, nullable=False, server_default="0")


COLUMNS = {
    "pay_payments": lambda: [_money("service_fee"), _money("service_fee_tax"), sa.Column("service_fee_details", JSONB), sa.Column("commission_snapshot", JSONB)],
    "pay_refunds": lambda: [_money("service_fee_refunded"), _money("service_fee_tax_refunded")],
    "pay_settlement_items": lambda: [_money("service_fee"), sa.Column("commission_percent", PERCENT), sa.Column("commission_source", sa.String(20)),
                                     sa.Column("commission_lines", JSONB)],
}


def _id():
    return sa.Column("id", UUID(as_uuid=True), primary_key=True)


def upgrade() -> None:
    for table, columns in COLUMNS.items():
        for column in columns():
            op.add_column(table, column)

    op.create_table(
        "pay_item_commissions",
        _id(),
        sa.Column("item_type", sa.String(10), nullable=False),
        sa.Column("item_id", UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", UUID(as_uuid=True)),
        sa.Column("commission_percent", PERCENT),
        sa.Column("commission_fixed_fee", MONEY),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("updated_by", sa.String(100)),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("item_type", "item_id", name="uq_pay_item_commission"),
    )
    op.create_index("ix_pay_item_commissions_tenant_id", "pay_item_commissions", ["tenant_id"])

    op.create_table(
        "pay_wise_quotes",
        _id(),
        sa.Column("wise_quote_id", sa.String(64), nullable=False),
        sa.Column("profile_id", sa.String(40), nullable=False),
        sa.Column("source_balance_id", sa.String(40), nullable=False),
        sa.Column("source_currency", sa.String(3), nullable=False),
        sa.Column("target_currency", sa.String(3), nullable=False),
        sa.Column("source_amount", MONEY, nullable=False),
        sa.Column("target_amount", MONEY, nullable=False),
        sa.Column("exchange_rate", RATE, nullable=False),
        sa.Column("fee_amount", MONEY, nullable=False),
        sa.Column("fee_currency", sa.String(3), nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("sweep_id", UUID(as_uuid=True)),
        sa.Column("created_by", sa.String(100)),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )

    op.create_table(
        "pay_wise_sweeps",
        _id(),
        sa.Column("quote_id", UUID(as_uuid=True), sa.ForeignKey("pay_wise_quotes.id"), nullable=False),
        sa.Column("profile_id", sa.String(40), nullable=False),
        sa.Column("source_balance_id", sa.String(40), nullable=False),
        sa.Column("source_currency", sa.String(3), nullable=False),
        sa.Column("source_amount", MONEY, nullable=False),
        sa.Column("target_currency", sa.String(3), nullable=False),
        sa.Column("target_amount", MONEY, nullable=False),
        sa.Column("fee_amount", MONEY, nullable=False),
        sa.Column("fee_currency", sa.String(3), nullable=False),
        sa.Column("exchange_rate", RATE, nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("idempotency_key", sa.String(100), nullable=False, unique=True),
        sa.Column("wise_idempotence_uuid", sa.String(36), nullable=False, unique=True),
        sa.Column("wise_movement_id", sa.String(40)),
        sa.Column("failure_message", sa.String(255)),
        sa.Column("note", sa.String(255)),
        sa.Column("created_by", sa.String(100)),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_pay_wise_sweeps_status", "pay_wise_sweeps", ["status"])
    op.create_index("ix_pay_wise_sweeps_created_at", "pay_wise_sweeps", ["created_at"])
    op.create_index("uq_pay_wise_open_sweep", "pay_wise_sweeps", ["source_balance_id"], unique=True, postgresql_where=sa.text(OPEN_SWEEPS),
                    sqlite_where=sa.text(OPEN_SWEEPS))


def downgrade() -> None:
    for table in ("pay_wise_sweeps", "pay_wise_quotes", "pay_item_commissions"):
        op.drop_table(table)
    for table, columns in COLUMNS.items():
        for column in columns():
            op.drop_column(table, column.name)
