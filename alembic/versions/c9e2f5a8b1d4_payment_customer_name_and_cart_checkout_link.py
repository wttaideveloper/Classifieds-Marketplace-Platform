"""Who paid (pay_payments.customer_name) and the unpaid order a cart made (carts.checkout_order_id).

Revision ID: c9e2f5a8b1d4
Revises: p5a8c1e4b7d0

pay_payments.customer_name   the name of the payer as the purchase carries it, kept with the payment (null on existing payments: the API reads the
                             purchase's own name for those)
carts.checkout_order_id      the unpaid order POST /cart/checkout made from the cart. The cart is kept until that order is paid; null on existing carts.

Two nullable columns; nothing existing changes.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "c9e2f5a8b1d4"
down_revision = "p5a8c1e4b7d0"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("pay_payments", sa.Column("customer_name", sa.String(255), nullable=True))
    op.add_column("carts", sa.Column("checkout_order_id", postgresql.UUID(as_uuid=True), nullable=True))


def downgrade():
    op.drop_column("carts", "checkout_order_id")
    op.drop_column("pay_payments", "customer_name")
