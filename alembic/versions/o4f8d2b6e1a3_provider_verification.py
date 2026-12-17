"""Provider verification: consents, advisory checks and the verification fee.

Revision ID: o4f8d2b6e1a3
Revises: n3e7c1a5d9f2
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "o4f8d2b6e1a3"
down_revision = "n3e7c1a5d9f2"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
APPLICATION = sa.ForeignKey("physician_applications.id", ondelete="CASCADE")


def upgrade() -> None:
    op.create_table(
        "provider_consents",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("application_id", UUID, APPLICATION, nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("purpose", sa.String(30), nullable=False),
        sa.Column("notice_version", sa.String(40), nullable=False),
        sa.Column("granted_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime()),
        sa.Column("ip_address", sa.String(64)),
        sa.UniqueConstraint("application_id", "purpose", name="uq_provider_consent_purpose"),
    )
    op.create_index("ix_provider_consents_application_id", "provider_consents", ["application_id"])
    op.create_index("ix_provider_consents_user_id", "provider_consents", ["user_id"])
    op.create_table(
        "provider_verification_checks",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("application_id", UUID, sa.ForeignKey("physician_applications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("provider", sa.String(40)),
        sa.Column("reference_id", sa.String(120)),
        sa.Column("confidence", sa.Numeric(4, 2)),
        sa.Column("result", postgresql.JSONB()),
        sa.Column("error", sa.String(255)),
        sa.Column("requested_by", UUID),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("completed_at", sa.DateTime()),
    )
    op.create_index("ix_provider_verification_checks_application_id", "provider_verification_checks", ["application_id"])
    op.create_index("ix_provider_verification_checks_created_at", "provider_verification_checks", ["created_at"])
    op.create_table(
        "provider_verification_charges",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("application_id", UUID, sa.ForeignKey("physician_applications.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("amount", sa.Numeric(14, 4)),
        sa.Column("currency", sa.String(3)),
        sa.Column("payment_id", UUID),
        sa.Column("paid_at", sa.DateTime()),
        sa.Column("waived_reason", sa.String(255)),
        sa.Column("waived_by", UUID),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_provider_verification_charges_user_id", "provider_verification_charges", ["user_id"])


def downgrade() -> None:
    op.drop_table("provider_verification_charges")
    op.drop_table("provider_verification_checks")
    op.drop_table("provider_consents")
