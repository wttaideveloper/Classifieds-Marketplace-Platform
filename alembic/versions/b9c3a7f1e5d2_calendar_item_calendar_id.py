"""calendar sync items record the calendar they were written to

Revision ID: b9c3a7f1e5d2
Revises: a8b2f6d0e5a7
"""
import sqlalchemy as sa
from alembic import op

revision = "b9c3a7f1e5d2"
down_revision = "a8b2f6d0e5a7"
branch_labels = None
depends_on = None


def _has_column() -> bool:
    return any(c["name"] == "calendar_id" for c in sa.inspect(op.get_bind()).get_columns("calendar_sync_items"))


def upgrade() -> None:
    if not _has_column():
        op.add_column("calendar_sync_items", sa.Column("calendar_id", sa.String(255), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column("calendar_sync_items", "calendar_id")
