"""Where an approved individual provider's Enterprise Admin access stands, and the identity service's tenant id once it is linked

Revision ID: r7c2e5a9b3d6
Revises: q6b1d4f8a2c5
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "r7c2e5a9b3d6"
down_revision: Union[str, None] = "q6b1d4f8a2c5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "physician_applications"


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("portal_access_status", sa.String(length=20), nullable=True))
    op.add_column(TABLE, sa.Column("portal_access_error", sa.String(length=500), nullable=True))
    op.add_column(TABLE, sa.Column("portal_access_attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column(TABLE, sa.Column("portal_access_checked_at", sa.DateTime(), nullable=True))
    op.add_column(TABLE, sa.Column("portal_access_next_attempt_at", sa.DateTime(), nullable=True))
    op.add_column(TABLE, sa.Column("portal_access_locked_until", sa.DateTime(), nullable=True))
    op.add_column(TABLE, sa.Column("identity_tenant_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_index("ix_physician_applications_portal_access_status", TABLE, ["portal_access_status"])


def downgrade() -> None:
    op.drop_index("ix_physician_applications_portal_access_status", table_name=TABLE)
    for column in ("identity_tenant_id", "portal_access_locked_until", "portal_access_next_attempt_at", "portal_access_checked_at", "portal_access_attempts",
                   "portal_access_error", "portal_access_status"):
        op.drop_column(TABLE, column)
