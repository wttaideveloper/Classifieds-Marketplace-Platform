"""App usage and navigation insights.

Revision ID: l1c5a8e3b7d0
Revises: k0b4f7d2a6c9

usage_events    one row per screen view / tap / feature use
usage_consent   a person's opt-out
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "l1c5a8e3b7d0"
down_revision = "k0b4f7d2a6c9"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "usage_events",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("tenant_id", UUID),
        sa.Column("session_id", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(20), nullable=False),
        sa.Column("screen", sa.String(120)),
        sa.Column("target", sa.String(120)),
        sa.Column("properties", postgresql.JSONB),
        sa.Column("platform", sa.String(20)),
        sa.Column("app_version", sa.String(30)),
        sa.Column("occurred_at", sa.DateTime, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_usage_events_user_id", "usage_events", ["user_id"])
    op.create_index("ix_usage_events_type_time", "usage_events", ["event_type", "occurred_at"])
    op.create_index("ix_usage_events_session", "usage_events", ["session_id", "occurred_at"])
    op.create_index("ix_usage_events_screen", "usage_events", ["screen"])
    op.create_table(
        "usage_consent",
        sa.Column("user_id", UUID, primary_key=True),
        sa.Column("allowed", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("usage_consent")
    op.drop_table("usage_events")
