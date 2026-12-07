"""Individual physician onboarding and free consultations.

Revision ID: d3f6a9c2e5b8
Revises: c9e2f5a8b1d4

physician_country_rules / physician_applications / physician_application_events   the onboarding flow and its audit trail
services.is_consultation                                                          marks a medical consultation
service_bookings.free_consultation, free_consultation_number                      which bookings used a patient's free allowance

New tables and defaulted columns only; nothing existing changes.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "d3f6a9c2e5b8"
down_revision = "c9e2f5a8b1d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "physician_country_rules",
        sa.Column("country", sa.String(2), primary_key=True),
        sa.Column("country_name", sa.String(100), nullable=False),
        sa.Column("authority_label", sa.String(120), nullable=False),
        sa.Column("number_label", sa.String(80), nullable=False, server_default="Registration number"),
        sa.Column("number_pattern", sa.String(200)),
        sa.Column("requires_expiry", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("requires_license_document", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("requires_identity_document", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("extra_fields", postgresql.JSONB),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("updated_by", sa.String(100)),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "physician_applications",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("country", sa.String(2)),
        sa.Column("full_name", sa.String(255)),
        sa.Column("email", sa.String(255)),
        sa.Column("phone", sa.String(40)),
        sa.Column("specialty", sa.String(150)),
        sa.Column("qualification", sa.String(255)),
        sa.Column("years_experience", sa.Integer),
        sa.Column("bio", sa.Text),
        sa.Column("registration_authority", sa.String(200)),
        sa.Column("registration_number", sa.String(100)),
        sa.Column("registration_number_key", sa.String(100)),
        sa.Column("registration_issued_on", sa.Date),
        sa.Column("registration_expires_on", sa.Date),
        sa.Column("license_document_url", sa.Text),
        sa.Column("identity_document_url", sa.Text),
        sa.Column("extra", postgresql.JSONB),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True)),
        sa.Column("enterprise_id", postgresql.UUID(as_uuid=True)),
        sa.Column("submitted_at", sa.DateTime),
        sa.Column("reviewed_by", postgresql.UUID(as_uuid=True)),
        sa.Column("reviewed_at", sa.DateTime),
        sa.Column("review_note", sa.Text),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    for column in ("user_id", "status", "country", "tenant_id", "enterprise_id"):
        op.create_index(f"ix_physician_applications_{column}", "physician_applications", [column])
    op.create_index("uq_physician_one_live_application_per_user", "physician_applications", ["user_id"], unique=True,
                    postgresql_where=sa.text("status <> 'rejected'"))
    op.create_index("uq_physician_one_live_licence", "physician_applications", ["country", "registration_number_key"], unique=True,
                    postgresql_where=sa.text("status <> 'rejected' AND registration_number_key IS NOT NULL"))
    op.create_table(
        "physician_application_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("physician_applications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.String(30), nullable=False),
        sa.Column("from_status", sa.String(20)),
        sa.Column("to_status", sa.String(20)),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True)),
        sa.Column("actor_role", sa.String(20)),
        sa.Column("note", sa.Text),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_physician_application_events_application_id", "physician_application_events", ["application_id"])

    op.add_column("services", sa.Column("is_consultation", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("service_bookings", sa.Column("free_consultation", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("service_bookings", sa.Column("free_consultation_number", sa.Integer))


def downgrade() -> None:
    op.drop_column("service_bookings", "free_consultation_number")
    op.drop_column("service_bookings", "free_consultation")
    op.drop_column("services", "is_consultation")
    op.drop_index("ix_physician_application_events_application_id", table_name="physician_application_events")
    op.drop_table("physician_application_events")
    op.drop_index("uq_physician_one_live_licence", table_name="physician_applications")
    op.drop_index("uq_physician_one_live_application_per_user", table_name="physician_applications")
    for column in ("enterprise_id", "tenant_id", "country", "status", "user_id"):
        op.drop_index(f"ix_physician_applications_{column}", table_name="physician_applications")
    op.drop_table("physician_applications")
    op.drop_table("physician_country_rules")
