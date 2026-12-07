"""Group chat: history visibility, read-only history after leaving, group display names, report workflow, audit names.

Revision ID: e4b8d1f6a3c9
Revises: d3f6a9c2e5b8

conversations.history_visibility / history_visible_from      who may read what was posted before they joined
conversation_participants.custom_display_name                the name a member chose for this group
conversation_participants.past_access / former_at            the periods a departed member may still read
group_audit_log.actor_name / target_name                     names as they were when it happened
group_reports.public_summary                                 what the reporter is told about the outcome
group_reaction_notices                                       one reaction notification per person, message and emoji

New nullable or defaulted columns and one new table; no existing row is rewritten. Every group starts as
"from_join_date", which is today's behaviour.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "e4b8d1f6a3c9"
down_revision = "d3f6a9c2e5b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("history_visibility", sa.String(20), nullable=False, server_default="from_join_date"))
    op.add_column("conversations", sa.Column("history_visible_from", sa.DateTime))
    op.add_column("conversation_participants", sa.Column("custom_display_name", sa.String(120)))
    op.add_column("conversation_participants", sa.Column("past_access", postgresql.JSONB))
    op.add_column("conversation_participants", sa.Column("former_at", sa.DateTime))
    op.add_column("group_audit_log", sa.Column("actor_name", sa.String(255)))
    op.add_column("group_audit_log", sa.Column("target_name", sa.String(255)))
    op.add_column("group_reports", sa.Column("public_summary", sa.String(500)))
    op.create_table(
        "group_reaction_notices",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("emoji", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("message_id", "user_id", "emoji", name="uq_group_reaction_notice"),
    )


def downgrade() -> None:
    op.drop_table("group_reaction_notices")
    op.drop_column("group_reports", "public_summary")
    op.drop_column("group_audit_log", "target_name")
    op.drop_column("group_audit_log", "actor_name")
    op.drop_column("conversation_participants", "former_at")
    op.drop_column("conversation_participants", "past_access")
    op.drop_column("conversation_participants", "custom_display_name")
    op.drop_column("conversations", "history_visible_from")
    op.drop_column("conversations", "history_visibility")
