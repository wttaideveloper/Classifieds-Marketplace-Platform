"""Settle a business in each currency its customers paid in, without converting.

Revision ID: g6d0b3f8c2e5
Revises: f5c9a2e7b1d4

pay_settlement_configs.net_by_currency     true: one settlement per currency; false: converted into the payout currency; NULL: the platform policy

One nullable column. The platform policy defaults to false, which is how settlement has always worked.
"""
import sqlalchemy as sa
from alembic import op

revision = "g6d0b3f8c2e5"
down_revision = "f5c9a2e7b1d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pay_settlement_configs", sa.Column("net_by_currency", sa.Boolean))


def downgrade() -> None:
    op.drop_column("pay_settlement_configs", "net_by_currency")
