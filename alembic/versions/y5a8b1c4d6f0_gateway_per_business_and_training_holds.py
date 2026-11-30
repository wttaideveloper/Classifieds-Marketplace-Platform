"""Payment gateway per business, and the seat hold of a paid training checkout.

Revision ID: y5a8b1c4d6f0
Revises: x4f7a0b3c5e9

pay_settlement_configs.payment_gateway   stripe | razorpay | test, null = the platform default (PAYMENT_GATEWAY). Existing rows stay null,
                                         so every business keeps using the platform default until the Super Admin assigns one.
training_orders.enrolment_id             the enrolment an order pays for (null on existing orders; they are matched by participant email)
training_orders.hold_expires_at          a pending paid checkout holds its seat until then (null on existing orders: they never expire)
pay_settlement_items.exchange_rate       the charge -> payout rate each settlement item used (null on existing items)
pay_settlement_items.fee_source          gateway (reported fee, converted) | estimated (GATEWAY_FEE_PERCENT)

Only nullable columns are added; nothing existing changes.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "y5a8b1c4d6f0"
down_revision = "x4f7a0b3c5e9"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pay_settlement_configs", sa.Column("payment_gateway", sa.String(20), nullable=True))
    op.add_column("pay_settlement_items", sa.Column("exchange_rate", sa.Numeric(24, 10), nullable=True))
    op.add_column("pay_settlement_items", sa.Column("fee_source", sa.String(10), nullable=True))
    op.add_column("training_orders", sa.Column("enrolment_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("training_orders", sa.Column("hold_expires_at", sa.DateTime(), nullable=True))
    op.create_index("ix_training_orders_enrolment_id", "training_orders", ["enrolment_id"])
    op.create_index("ix_training_orders_hold_expires_at", "training_orders", ["hold_expires_at"])


def downgrade():
    op.drop_index("ix_training_orders_hold_expires_at", table_name="training_orders")
    op.drop_index("ix_training_orders_enrolment_id", table_name="training_orders")
    op.drop_column("training_orders", "hold_expires_at")
    op.drop_column("training_orders", "enrolment_id")
    op.drop_column("pay_settlement_items", "fee_source")
    op.drop_column("pay_settlement_items", "exchange_rate")
    op.drop_column("pay_settlement_configs", "payment_gateway")
