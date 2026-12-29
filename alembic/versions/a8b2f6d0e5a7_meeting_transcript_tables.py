"""Storage for meeting transcripts (nothing fills or reads it yet).

Revision ID: a8b2f6d0e5a7
Revises: z7a1e5c9d4f6
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a8b2f6d0e5a7"
down_revision = "z7a1e5c9d4f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "meeting_transcripts",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("resource_type", sa.String(30), nullable=False),
        sa.Column("resource_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope", sa.String(100), nullable=False),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("provider_meeting_id", sa.String(255), nullable=False),
        sa.Column("language", sa.String(20)),
        sa.Column("started_at", sa.DateTime()),
        sa.Column("ended_at", sa.DateTime()),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("consent_reference", sa.String(100)),
        sa.Column("fetched_at", sa.DateTime()),
        sa.Column("delete_after", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("provider", "provider_meeting_id", "started_at", name="uq_meeting_transcript_meeting"),
    )
    op.create_index("ix_meeting_transcripts_tenant_id", "meeting_transcripts", ["tenant_id"])
    op.create_index("ix_meeting_transcripts_delete_after", "meeting_transcripts", ["delete_after"])
    op.create_index("ix_meeting_transcripts_resource", "meeting_transcripts", ["resource_type", "resource_id", "scope"])
    op.create_table(
        "meeting_transcript_segments",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("transcript_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("meeting_transcripts.id", ondelete="CASCADE"), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("speaker_label", sa.Text()),
        sa.Column("user_id", postgresql.UUID(as_uuid=True)),
        sa.Column("start_ms", sa.Integer()),
        sa.Column("end_ms", sa.Integer()),
        sa.Column("text", sa.Text(), nullable=False),
        sa.UniqueConstraint("transcript_id", "position", name="uq_meeting_transcript_segment_position"),
    )


def downgrade() -> None:
    op.drop_table("meeting_transcript_segments")
    op.drop_table("meeting_transcripts")
