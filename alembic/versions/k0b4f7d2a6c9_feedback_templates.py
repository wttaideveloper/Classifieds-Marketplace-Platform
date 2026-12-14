"""Customer feedback loop: templates, responses and the pop-up history.

Revision ID: k0b4f7d2a6c9
Revises: j9a3e6c1f5b8

Three new tables; nothing existing changes.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "k0b4f7d2a6c9"
down_revision = "j9a3e6c1f5b8"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "feedback_templates",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("key", sa.String(40), nullable=False, unique=True),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("intro", sa.String(300)),
        sa.Column("kind", sa.String(14), nullable=False, server_default="quick"),
        sa.Column("trigger", sa.String(40), nullable=False),
        sa.Column("questions", postgresql.JSONB, nullable=False),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("cooldown_days", sa.Integer, nullable=False, server_default="30"),
        sa.Column("max_dismissals", sa.Integer, nullable=False, server_default="3"),
        sa.Column("starts_at", sa.DateTime),
        sa.Column("ends_at", sa.DateTime),
        sa.Column("created_by", UUID),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_feedback_templates_trigger", "feedback_templates", ["trigger"])
    op.create_table(
        "feedback_responses",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("template_id", UUID, sa.ForeignKey("feedback_templates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("template_key", sa.String(40), nullable=False),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("tenant_id", UUID),
        sa.Column("answers", postgresql.JSONB, nullable=False),
        sa.Column("related_type", sa.String(40)),
        sa.Column("related_id", sa.String(64)),
        sa.Column("platform", sa.String(20)),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    for column in ("template_id", "template_key", "user_id", "created_at"):
        op.create_index(f"ix_feedback_responses_{column}", "feedback_responses", [column])
    op.create_table(
        "feedback_prompt_events",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("template_id", UUID, nullable=False),
        sa.Column("related_key", sa.String(110), nullable=False, server_default=""),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    for column in ("user_id", "template_id", "created_at"):
        op.create_index(f"ix_feedback_prompt_events_{column}", "feedback_prompt_events", [column])
    op.create_index("ix_feedback_prompt_user_template", "feedback_prompt_events", ["user_id", "template_id"])


def downgrade() -> None:
    op.drop_table("feedback_prompt_events")
    op.drop_table("feedback_responses")
    op.drop_table("feedback_templates")
