"""Coupons / promo codes and the currency settings kept in the database.

Revision ID: w3e6f9a2c4d8
Revises: v2c5e8f1b3d7

New tables only: pay_platform_settings (base currency, exchange-rate provider), pay_merchant_currencies (a business's allowed payment currencies),
pay_coupons, pay_coupon_redemptions. Nothing existing changes; with no rows the platform behaves exactly as before (base currency and rate
provider from the server settings, every active currency allowed, no coupons).
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "w3e6f9a2c4d8"
down_revision = "v2c5e8f1b3d7"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
MONEY = sa.Numeric(20, 4)


def upgrade():
    op.create_table(
        "pay_platform_settings",
        sa.Column("key", sa.String(60), primary_key=True),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        sa.Column("updated_by", sa.String(100)),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "pay_merchant_currencies",
        sa.Column("tenant_id", UUID, primary_key=True),
        sa.Column("allowed_currencies", postgresql.JSONB()),
        sa.Column("updated_by", sa.String(100)),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "pay_coupons",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(120)),
        sa.Column("description", sa.Text()),
        sa.Column("scope", sa.String(12), nullable=False),
        sa.Column("tenant_id", UUID),
        sa.Column("tenant_ids", postgresql.JSONB()),
        sa.Column("modules", postgresql.JSONB()),
        sa.Column("discount_type", sa.String(10), nullable=False),
        sa.Column("value", MONEY, nullable=False),
        sa.Column("currency", sa.String(3)),
        sa.Column("max_discount", MONEY),
        sa.Column("min_order_amount", MONEY),
        sa.Column("starts_at", sa.DateTime()),
        sa.Column("ends_at", sa.DateTime()),
        sa.Column("usage_limit", sa.Integer()),
        sa.Column("per_customer_limit", sa.Integer()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.String(100)),
        sa.Column("created_by_role", sa.String(20)),
        sa.Column("deleted_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("code", name="uq_pay_coupons_code"),
    )
    op.create_index("ix_pay_coupons_tenant_id", "pay_coupons", ["tenant_id"])
    op.create_table(
        "pay_coupon_redemptions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("coupon_id", UUID, sa.ForeignKey("pay_coupons.id"), nullable=False),
        sa.Column("payment_id", UUID, sa.ForeignKey("pay_payments.id"), nullable=False),
        sa.Column("customer_user_id", UUID),
        sa.Column("tenant_id", UUID),
        sa.Column("purchase_type", sa.String(30), nullable=False),
        sa.Column("purchase_id", sa.String(64), nullable=False),
        sa.Column("item_currency", sa.String(3), nullable=False),
        sa.Column("discount_amount", MONEY, nullable=False),
        sa.Column("charge_currency", sa.String(3), nullable=False),
        sa.Column("charge_discount", MONEY, nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("redeemed_at", sa.DateTime()),
        sa.Column("released_at", sa.DateTime()),
        sa.UniqueConstraint("payment_id", name="uq_pay_coupon_redemptions_payment"),
    )
    for name, cols in (("ix_pay_coupon_redemptions_coupon_id", ["coupon_id"]), ("ix_pay_coupon_redemptions_customer_user_id", ["customer_user_id"]),
                       ("ix_pay_coupon_redemptions_tenant_id", ["tenant_id"]), ("ix_pay_coupon_redemptions_status", ["status"]),
                       ("ix_pay_coupon_redemptions_coupon_status", ["coupon_id", "status"])):
        op.create_index(name, "pay_coupon_redemptions", cols)


def downgrade():
    op.drop_table("pay_coupon_redemptions")
    op.drop_table("pay_coupons")
    op.drop_table("pay_merchant_currencies")
    op.drop_table("pay_platform_settings")
