"""Payment governance, agreements, recurring billing, bank links and payouts.

This revision merges the six existing heads and adds only payment-module schema.
Existing saved methods require renewed recurring consent (default false).
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy import Text

revision = "p5a8c1e4b7d0"
down_revision = ("a4b8c2d6e901", "b8d1e4f7a0c3", "e1f4a7c9b3d5", "f7a8b9c0d1e2", "i6f9a1b2c3d4", "o4f7b0d3e8a5")
branch_labels = None
depends_on = None


def upgrade():

    op.create_table('pay_bank_links',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('provider', sa.String(length=20), nullable=False),
    sa.Column('item_id', sa.String(length=160), nullable=False),
    sa.Column('encrypted_access_token', postgresql.JSONB(astext_type=Text()), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('item_id')
    )
    op.create_index(op.f('ix_pay_bank_links_user_id'), 'pay_bank_links', ['user_id'], unique=False)
    op.create_table('pay_payment_evidence',
    sa.Column('payment_id', sa.UUID(), nullable=False),
    sa.Column('fulfilled_at', sa.DateTime(), nullable=True),
    sa.Column('clearing_status', sa.String(length=16), nullable=False),
    sa.Column('cleared_at', sa.DateTime(), nullable=True),
    sa.Column('source', sa.String(length=30), nullable=True),
    sa.Column('reference', sa.String(length=200), nullable=True),
    sa.Column('disputed', sa.Boolean(), nullable=False),
    sa.Column('updated_by', sa.String(length=100), nullable=True),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['payment_id'], ['pay_payments.id'], ),
    sa.PrimaryKeyConstraint('payment_id')
    )
    op.create_table('pay_agreements',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('tenant_id', sa.UUID(), nullable=False),
    sa.Column('title', sa.String(length=200), nullable=False),
    sa.Column('terms', sa.Text(), nullable=False),
    sa.Column('commission_terms', sa.Text(), nullable=False),
    sa.Column('settlement_terms', sa.Text(), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('supersedes_id', sa.UUID(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=True),
    sa.Column('issued_by', sa.String(length=100), nullable=True),
    sa.Column('issued_at', sa.DateTime(), nullable=True),
    sa.Column('signed_by', sa.String(length=100), nullable=True),
    sa.Column('signer_name', sa.String(length=200), nullable=True),
    sa.Column('signed_at', sa.DateTime(), nullable=True),
    sa.Column('signature_ip', sa.String(length=64), nullable=True),
    sa.Column('pdf', sa.LargeBinary(), nullable=True),
    sa.Column('pdf_hash', sa.String(length=64), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['supersedes_id'], ['pay_agreements.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_pay_agreements_tenant_id'), 'pay_agreements', ['tenant_id'], unique=False)
    op.create_table('pay_subscription_plans',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('tenant_id', sa.UUID(), nullable=False),
    sa.Column('name', sa.String(length=200), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('item_reference', sa.String(length=100), nullable=False),
    sa.Column('amount', sa.Numeric(precision=20, scale=4), nullable=False),
    sa.Column('currency', sa.String(length=3), nullable=False),
    sa.Column('interval', sa.String(length=8), nullable=False),
    sa.Column('interval_count', sa.Integer(), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_pay_subscription_plans_tenant_id'), 'pay_subscription_plans', ['tenant_id'], unique=False)
    op.create_table('pay_subscriptions',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('plan_id', sa.UUID(), nullable=False),
    sa.Column('tenant_id', sa.UUID(), nullable=False),
    sa.Column('customer_user_id', sa.UUID(), nullable=False),
    sa.Column('customer_email', sa.String(length=255), nullable=True),
    sa.Column('creation_key', sa.String(length=100), nullable=False),
    sa.Column('saved_method_id', sa.UUID(), nullable=False),
    sa.Column('provider', sa.String(length=20), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('billing', postgresql.JSONB(astext_type=Text()), nullable=False),
    sa.Column('shipping', postgresql.JSONB(astext_type=Text()), nullable=True),
    sa.Column('plan_snapshot', postgresql.JSONB(astext_type=Text()), nullable=False),
    sa.Column('next_billing_at', sa.DateTime(), nullable=False),
    sa.Column('anchor_at', sa.DateTime(), nullable=False),
    sa.Column('cancel_at_period_end', sa.Boolean(), nullable=False),
    sa.Column('cancelled_at', sa.DateTime(), nullable=True),
    sa.Column('consent_at', sa.DateTime(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['plan_id'], ['pay_subscription_plans.id'], ),
    sa.ForeignKeyConstraint(['saved_method_id'], ['pay_saved_methods.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('creation_key')
    )
    op.create_index(op.f('ix_pay_subscriptions_customer_user_id'), 'pay_subscriptions', ['customer_user_id'], unique=False)
    op.create_index(op.f('ix_pay_subscriptions_next_billing_at'), 'pay_subscriptions', ['next_billing_at'], unique=False)
    op.create_index(op.f('ix_pay_subscriptions_tenant_id'), 'pay_subscriptions', ['tenant_id'], unique=False)
    op.create_table('pay_subscription_cycles',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('subscription_id', sa.UUID(), nullable=False),
    sa.Column('period_start', sa.DateTime(), nullable=False),
    sa.Column('period_end', sa.DateTime(), nullable=False),
    sa.Column('payment_id', sa.UUID(), nullable=True),
    sa.Column('fulfillment_order_id', sa.UUID(), nullable=True),
    sa.Column('completed_at', sa.DateTime(), nullable=True),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('attempts', sa.Integer(), nullable=False),
    sa.Column('retry_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['fulfillment_order_id'], ['orders.id'], ),
    sa.ForeignKeyConstraint(['payment_id'], ['pay_payments.id'], ),
    sa.ForeignKeyConstraint(['subscription_id'], ['pay_subscriptions.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('fulfillment_order_id'),
    sa.UniqueConstraint('subscription_id', 'period_start', name='uq_pay_subscription_cycle')
    )
    op.create_index(op.f('ix_pay_subscription_cycles_subscription_id'), 'pay_subscription_cycles', ['subscription_id'], unique=False)
    op.create_table('pay_method_setups',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('user_id', sa.UUID(), nullable=False),
    sa.Column('provider', sa.String(length=20), nullable=False),
    sa.Column('gateway_customer_id', sa.String(length=120), nullable=True),
    sa.Column('gateway_setup_id', sa.String(length=160), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('gateway_setup_id')
    )
    op.create_index(op.f('ix_pay_method_setups_user_id'), 'pay_method_setups', ['user_id'], unique=False)
    op.create_table('pay_gateway_connections',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('tenant_id', sa.UUID(), nullable=False),
    sa.Column('provider', sa.String(length=20), nullable=False),
    sa.Column('account_id', sa.String(length=160), nullable=True),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('account_id'),
    sa.UniqueConstraint('tenant_id', 'provider', name='uq_pay_gateway_connection')
    )
    op.create_index(op.f('ix_pay_gateway_connections_tenant_id'), 'pay_gateway_connections', ['tenant_id'], unique=False)
    op.create_table('pay_payout_attempts',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('settlement_id', sa.UUID(), nullable=False),
    sa.Column('provider', sa.String(length=20), nullable=False),
    sa.Column('destination', sa.String(length=160), nullable=False),
    sa.Column('status', sa.String(length=20), nullable=False),
    sa.Column('gateway_reference', sa.String(length=160), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['settlement_id'], ['pay_settlements.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('settlement_id')
    )

    op.add_column("pay_saved_methods", sa.Column("recurring_ready", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("pay_saved_methods", sa.Column("bank_link_id", sa.UUID(), nullable=True))
    op.create_foreign_key("fk_pay_saved_method_bank_link", "pay_saved_methods", "pay_bank_links", ["bank_link_id"], ["id"])


def downgrade():
    op.drop_constraint("fk_pay_saved_method_bank_link", "pay_saved_methods", type_="foreignkey")
    op.drop_column("pay_saved_methods", "bank_link_id")
    op.drop_column("pay_saved_methods", "recurring_ready")
    op.drop_table('pay_payout_attempts')
    op.drop_table('pay_gateway_connections')
    op.drop_table('pay_method_setups')
    op.drop_table('pay_subscription_cycles')
    op.drop_table('pay_subscriptions')
    op.drop_table('pay_subscription_plans')
    op.drop_table('pay_agreements')
    op.drop_table('pay_payment_evidence')
    op.drop_table('pay_bank_links')
