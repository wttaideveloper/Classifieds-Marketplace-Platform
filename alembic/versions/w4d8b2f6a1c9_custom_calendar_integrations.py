"""Calendar integrations a business adds itself (CalDAV: Apple iCloud and others).

Revision ID: w4d8b2f6a1c9
Revises: v2c7e4a9d1f3

custom_integrations            new: the saved integrations of a business (secrets encrypted)
integration_type_settings      new: the Super Admin's switch per addable type
integration_audit              new: who did what

New tables only. The Google / Outlook calendar tables are not touched.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "w4d8b2f6a1c9"
down_revision = "v2c7e4a9d1f3"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()


def upgrade():
    op.create_table(
        "custom_integrations",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("type", sa.String(30), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("preset", sa.String(30), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("config", JSONB, nullable=False),
        sa.Column("secrets", sa.Text(), nullable=True),
        sa.Column("calendar_connection_id", UUID, nullable=True),
        sa.Column("last_tested_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.Column("created_by", UUID, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("archived_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_custom_integrations_tenant_id", "custom_integrations", ["tenant_id"])
    op.create_index("ix_custom_integrations_connection", "custom_integrations", ["calendar_connection_id"])
    op.create_table(
        "integration_type_settings",
        sa.Column("type", sa.String(30), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("updated_by", UUID, nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "integration_audit",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, nullable=True),
        sa.Column("integration_id", UUID, nullable=True),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("actor_id", UUID, nullable=True),
        sa.Column("details", JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    for column in ("tenant_id", "integration_id", "created_at"):
        op.create_index(f"ix_integration_audit_{column}", "integration_audit", [column])


def downgrade():
    op.drop_table("integration_audit")
    op.drop_table("integration_type_settings")
    op.drop_table("custom_integrations")
