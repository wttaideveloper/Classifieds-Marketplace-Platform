"""Stripe Tax: tax classes on every catalog module, the tax snapshot, Stripe Tax reversals, exemption documents, the provider log.

Revision ID: z6b9c2d5e7a1
Revises: y5a8b1c4d6f0

services / events / trainings .tax_class      like products.tax_class (null on existing rows)
pay_tax_transactions .tax_source / .provider  third_party | manual_fallback | manual; stripe_tax | manual (null on existing rows = manual)
pay_tax_exemptions .document_url / .document_ref / .issuer / .details     the exemption certificate's metadata
pay_refunds .tax_reversal_id / .tax_reversal_status                       the Stripe Tax reversal of a refund
pay_invoices .tax_snapshot                     the immutable tax snapshot of the invoice
pay_tax_provider_events                        new table: tax provider failures, fallbacks and blocked checkouts

Only nullable columns and a new table; nothing existing changes. The tax provider settings live in pay_platform_settings
("tax_provider"), which already exists.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "z6b9c2d5e7a1"
down_revision = "y5a8b1c4d6f0"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()


def upgrade():
    for table in ("services", "events", "trainings"):
        op.add_column(table, sa.Column("tax_class", sa.String(50), nullable=True))
    op.add_column("pay_tax_transactions", sa.Column("tax_source", sa.String(20), nullable=True))
    op.add_column("pay_tax_transactions", sa.Column("provider", sa.String(20), nullable=True))
    op.create_index("ix_pay_tax_transactions_tax_source", "pay_tax_transactions", ["tax_source"])
    op.create_index("ix_pay_tax_transactions_provider", "pay_tax_transactions", ["provider"])
    op.add_column("pay_tax_exemptions", sa.Column("document_url", sa.Text(), nullable=True))
    op.add_column("pay_tax_exemptions", sa.Column("document_ref", sa.String(120), nullable=True))
    op.add_column("pay_tax_exemptions", sa.Column("issuer", sa.String(255), nullable=True))
    op.add_column("pay_tax_exemptions", sa.Column("details", JSONB, nullable=True))
    op.add_column("pay_refunds", sa.Column("tax_reversal_id", sa.String(120), nullable=True))
    op.add_column("pay_refunds", sa.Column("tax_reversal_status", sa.String(16), nullable=True))
    op.add_column("pay_invoices", sa.Column("tax_snapshot", JSONB, nullable=True))
    op.create_table(
        "pay_tax_provider_events",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("event", sa.String(24), nullable=False),
        sa.Column("error_code", sa.String(60)),
        sa.Column("message", sa.String(500)),
        sa.Column("mode", sa.String(8)),
        sa.Column("country", sa.String(2)),
        sa.Column("state", sa.String(60)),
        sa.Column("tenant_id", UUID),
        sa.Column("payment_id", UUID),
        sa.Column("purchase_type", sa.String(20)),
        sa.Column("purchase_id", sa.String(64)),
        sa.Column("details", JSONB),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_pay_tax_provider_events_event", "pay_tax_provider_events", ["event"])
    op.create_index("ix_pay_tax_provider_events_tenant_id", "pay_tax_provider_events", ["tenant_id"])
    op.create_index("ix_pay_tax_provider_events_created_at", "pay_tax_provider_events", ["created_at"])


def downgrade():
    op.drop_table("pay_tax_provider_events")
    op.drop_column("pay_invoices", "tax_snapshot")
    op.drop_column("pay_refunds", "tax_reversal_status")
    op.drop_column("pay_refunds", "tax_reversal_id")
    for column in ("details", "issuer", "document_ref", "document_url"):
        op.drop_column("pay_tax_exemptions", column)
    op.drop_index("ix_pay_tax_transactions_provider", table_name="pay_tax_transactions")
    op.drop_index("ix_pay_tax_transactions_tax_source", table_name="pay_tax_transactions")
    op.drop_column("pay_tax_transactions", "provider")
    op.drop_column("pay_tax_transactions", "tax_source")
    for table in ("services", "events", "trainings"):
        op.drop_column(table, "tax_class")
