"""Feedback, suggestions and defect reports.

Revision ID: h7e1c4a9d3f6
Revises: g6d0b3f8c2e5

feedback_items     one row per report (feedback, suggestion or defect) with its triage state
feedback_events    what happened to it: status changes, replies to the person, internal notes

Two new tables; nothing existing changes.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "h7e1c4a9d3f6"
down_revision = "g6d0b3f8c2e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "feedback_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("reference", sa.String(16), nullable=False, unique=True),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.Column("category", sa.String(60)),
        sa.Column("severity", sa.String(10)),
        sa.Column("rating", sa.Integer),
        sa.Column("status", sa.String(14), nullable=False, server_default="new"),
        sa.Column("steps_to_reproduce", sa.Text),
        sa.Column("expected_result", sa.Text),
        sa.Column("actual_result", sa.Text),
        sa.Column("context", postgresql.JSONB),
        sa.Column("attachments", postgresql.JSONB),
        sa.Column("related_type", sa.String(40)),
        sa.Column("related_id", sa.String(64)),
        sa.Column("submitted_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("submitter_name", sa.String(255)),
        sa.Column("submitter_email", sa.String(255)),
        sa.Column("submitter_role", sa.String(20)),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True)),
        sa.Column("assignee", sa.String(255)),
        sa.Column("duplicate_of", postgresql.UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("resolved_at", sa.DateTime),
    )
    for column in ("kind", "status", "submitted_by", "tenant_id", "created_at"):
        op.create_index(f"ix_feedback_items_{column}", "feedback_items", [column])
    op.create_index("ix_feedback_kind_status", "feedback_items", ["kind", "status"])
    op.create_table(
        "feedback_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("item_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("feedback_items.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action", sa.String(20), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True)),
        sa.Column("actor_role", sa.String(20)),
        sa.Column("actor_name", sa.String(255)),
        sa.Column("from_value", sa.String(60)),
        sa.Column("to_value", sa.String(60)),
        sa.Column("message", sa.Text),
        sa.Column("visible_to_submitter", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_feedback_events_item_id", "feedback_events", ["item_id"])


def downgrade() -> None:
    op.drop_table("feedback_events")
    op.drop_table("feedback_items")
