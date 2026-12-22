"""Delivery records of provider notifications (one row per attempt).

Revision ID: t9e4a7c2d5b1
Revises: s8d3f6b1c4a9
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "t9e4a7c2d5b1"
down_revision = "s8d3f6b1c4a9"
branch_labels = None
depends_on = None

TABLE = "provider_notification_attempts"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("application_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("physician_applications.id", ondelete="CASCADE"), nullable=False),
        sa.Column("delivery_key", sa.String(255), nullable=False),
        sa.Column("event_type", sa.String(60), nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("recipient_user_id", postgresql.UUID(as_uuid=True)),
        sa.Column("recipient_email", sa.String(255)),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True)),
        sa.Column("actor_role", sa.String(20)),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("result", sa.String(20), nullable=False),
        sa.Column("error", sa.String(255)),
        sa.Column("subject", sa.String(200)),
        sa.Column("message", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index(f"ix_{TABLE}_application", TABLE, ["application_id", "created_at"])
    op.create_index(f"ix_{TABLE}_delivery", TABLE, ["delivery_key", "recipient_email"])


def downgrade():
    op.drop_index(f"ix_{TABLE}_delivery", table_name=TABLE)
    op.drop_index(f"ix_{TABLE}_application", table_name=TABLE)
    op.drop_table(TABLE)
