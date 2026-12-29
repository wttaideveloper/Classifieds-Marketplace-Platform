"""Meeting creation safety and capacity; verification vendors and automated checks.

Revision ID: z7a1e5c9d4f6
Revises: y6f0d4b8c3e5
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "z7a1e5c9d4f6"
down_revision = "y6f0d4b8c3e5"
branch_labels = None
depends_on = None

_LINK = (("claimed_at", sa.DateTime()), ("create_key", sa.String(64)), ("create_uncertain", sa.Boolean()), ("participant_limit", sa.Integer()))
_CONNECTION = (("capabilities", postgresql.JSONB()), ("capabilities_checked_at", sa.DateTime()))
_CHECK = (("credential_type", sa.String(30)), ("credential_track", sa.String(60)), ("mode", sa.String(12)), ("idempotency_key", sa.String(80)),
          ("retry_of", postgresql.UUID(as_uuid=True)), ("attempt", sa.Integer()))
_ADDED = (("meeting_links", _LINK), ("meeting_connections", _CONNECTION), ("provider_verification_checks", _CHECK))


def upgrade() -> None:
    for table, columns in _ADDED:
        for name, kind in columns:
            op.add_column(table, sa.Column(name, kind, nullable=True))
    op.create_index("uq_provider_check_idempotency", "provider_verification_checks", ["application_id", "idempotency_key"], unique=True,
                    postgresql_where=sa.text("idempotency_key IS NOT NULL"))
    op.create_index("uq_provider_check_pending", "provider_verification_checks", ["application_id", "provider", "credential_type"], unique=True,
                    postgresql_where=sa.text("kind = 'vendor_check' AND status = 'pending'"))

    op.create_table(
        "verification_vendors",
        sa.Column("key", sa.String(40), primary_key=True),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("adapter", sa.String(30), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("countries", postgresql.JSONB(), nullable=False),
        sa.Column("professions", postgresql.JSONB(), nullable=False),
        sa.Column("credential_types", postgresql.JSONB(), nullable=False),
        sa.Column("credential_tracks", postgresql.JSONB(), nullable=False),
        sa.Column("config", postgresql.JSONB(), nullable=False),
        sa.Column("secrets", sa.Text()),
        sa.Column("limitations", sa.Text()),
        sa.Column("cost_note", sa.Text()),
        sa.Column("last_tested_at", sa.DateTime()),
        sa.Column("last_test_ok", sa.Boolean()),
        sa.Column("last_test_message", sa.String(255)),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True)),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "verification_vendor_audit",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("vendor", sa.String(40), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True)),
        sa.Column("details", postgresql.JSONB()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_verification_vendor_audit_vendor", "verification_vendor_audit", ["vendor"])
    op.create_index("ix_verification_vendor_audit_created_at", "verification_vendor_audit", ["created_at"])


def downgrade() -> None:
    op.drop_table("verification_vendor_audit")
    op.drop_table("verification_vendors")
    op.drop_index("uq_provider_check_pending", table_name="provider_verification_checks")
    op.drop_index("uq_provider_check_idempotency", table_name="provider_verification_checks")
    for table, columns in _ADDED:
        for name, _kind in columns:
            op.drop_column(table, name)
