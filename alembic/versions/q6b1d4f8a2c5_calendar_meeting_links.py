"""Calendar sync can use the Google Meet event as its own entry (no duplicate), and curriculum Live lesson meetings remember their schedule

Revision ID: q6b1d4f8a2c5
Revises: p5a9c3e7f1b4
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "q6b1d4f8a2c5"
down_revision: Union[str, None] = "p5a9c3e7f1b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("calendar_sync_items", sa.Column("meeting_hosted", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("meeting_links", sa.Column("schedule_key", sa.String(length=64), nullable=True))
    op.add_column("calendar_invites", sa.Column("title", sa.String(length=255), nullable=True))
    op.add_column("calendar_invites", sa.Column("starts_at", sa.DateTime(), nullable=True))


def downgrade() -> None:
    op.drop_column("calendar_invites", "starts_at")
    op.drop_column("calendar_invites", "title")
    op.drop_column("meeting_links", "schedule_key")
    op.drop_column("calendar_sync_items", "meeting_hosted")
