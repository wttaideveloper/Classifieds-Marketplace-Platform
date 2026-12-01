"""Who cancelled an Event registration or a Training enrolment, when and why.

Revision ID: a7c0d3e6f9b2
Revises: z6b9c2d5e7a1

event_registrations / training_enrolments: cancel_reason, cancelled_at, cancelled_by, cancelled_by_role
(customer | merchant | system). Nullable columns only; existing cancellations keep null (shown as cancelled, by an unknown party).
"""
import sqlalchemy as sa
from alembic import op

revision = "a7c0d3e6f9b2"
down_revision = "z6b9c2d5e7a1"
branch_labels = None
depends_on = None

TABLES = ("event_registrations", "training_enrolments")


def upgrade():
    for table in TABLES:
        op.add_column(table, sa.Column("cancel_reason", sa.Text(), nullable=True))
        op.add_column(table, sa.Column("cancelled_at", sa.DateTime(), nullable=True))
        op.add_column(table, sa.Column("cancelled_by", sa.String(100), nullable=True))
        op.add_column(table, sa.Column("cancelled_by_role", sa.String(20), nullable=True))


def downgrade():
    for table in TABLES:
        for column in ("cancelled_by_role", "cancelled_by", "cancelled_at", "cancel_reason"):
            op.drop_column(table, column)
