"""Merchant calendar sync (Google / Outlook) and customer calendar invitations.

Revision ID: b8d1e4f7a0c3
Revises: a7c0d3e6f9b2

New tables only: calendar_connections, calendar_settings, calendar_sync_items, calendar_invites. Nothing existing changes.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "b8d1e4f7a0c3"
down_revision = "a7c0d3e6f9b2"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "calendar_connections",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, nullable=False, unique=True),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("account_email", sa.String(255)),
        sa.Column("account_name", sa.String(255)),
        sa.Column("access_token", sa.Text()),
        sa.Column("refresh_token", sa.Text()),
        sa.Column("token_expires_at", sa.DateTime()),
        sa.Column("scope", sa.Text()),
        sa.Column("calendar_id", sa.String(255)),
        sa.Column("calendar_name", sa.String(255)),
        sa.Column("connected_by", UUID),
        sa.Column("last_error", sa.String(500)),
        sa.Column("connected_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "calendar_settings",
        sa.Column("tenant_id", UUID, primary_key=True),
        sa.Column("customer_invitations", sa.Boolean()),
        sa.Column("updated_by", UUID),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "calendar_sync_items",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID, nullable=False),
        sa.Column("connection_id", UUID),
        sa.Column("provider", sa.String(20)),
        sa.Column("resource_type", sa.String(30), nullable=False),
        sa.Column("resource_id", UUID, nullable=False),
        sa.Column("scope", sa.String(100), nullable=False, server_default=""),
        sa.Column("title", sa.String(255)),
        sa.Column("starts_at", sa.DateTime()),
        sa.Column("external_id", sa.String(255)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("fingerprint", sa.String(64)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(500)),
        sa.Column("synced_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "resource_type", "resource_id", "scope", name="uq_calendar_sync_item"),
    )
    op.create_index("ix_calendar_sync_items_tenant_id", "calendar_sync_items", ["tenant_id"])
    op.create_index("ix_calendar_sync_items_status", "calendar_sync_items", ["status", "attempts"])
    op.create_table(
        "calendar_invites",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("tenant_id", UUID),
        sa.Column("uid", sa.String(255), nullable=False),
        sa.Column("recipient_email", sa.String(255), nullable=False),
        sa.Column("resource_type", sa.String(30), nullable=False),
        sa.Column("resource_id", UUID, nullable=False),
        sa.Column("scope", sa.String(100), nullable=False, server_default=""),
        sa.Column("method", sa.String(10), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("fingerprint", sa.String(64)),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(500)),
        sa.Column("sent_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_calendar_invites_tenant_id", "calendar_invites", ["tenant_id"])
    op.create_index("ix_calendar_invites_created_at", "calendar_invites", ["created_at"])
    op.create_index("ix_calendar_invites_uid_recipient", "calendar_invites", ["uid", "recipient_email"])


def downgrade():
    op.drop_table("calendar_invites")
    op.drop_table("calendar_sync_items")
    op.drop_table("calendar_settings")
    op.drop_table("calendar_connections")
