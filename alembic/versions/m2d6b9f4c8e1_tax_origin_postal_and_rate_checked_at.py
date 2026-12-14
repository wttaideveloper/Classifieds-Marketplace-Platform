"""Tax origin postal code, and exchange rates that are confirmed instead of repeated.

Revision ID: m2d6b9f4c8e1
Revises: l1c5a8e3b7d0

pay_merchant_tax_profiles.postal_code   Stripe Tax needs the ZIP of a US origin
pay_exchange_rates.checked_at           the last time the provider confirmed this same rate (an unchanged rate no longer adds a history row)
"""
import sqlalchemy as sa
from alembic import op

revision = "m2d6b9f4c8e1"
down_revision = "l1c5a8e3b7d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pay_merchant_tax_profiles", sa.Column("postal_code", sa.String(20), nullable=True))
    op.add_column("pay_exchange_rates", sa.Column("checked_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("pay_exchange_rates", "checked_at")
    op.drop_column("pay_merchant_tax_profiles", "postal_code")
