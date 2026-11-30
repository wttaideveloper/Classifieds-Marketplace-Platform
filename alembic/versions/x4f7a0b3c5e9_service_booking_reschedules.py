"""Service booking rescheduling: requests (customer) and proposals (Enterprise Admin).

Revision ID: x4f7a0b3c5e9
Revises: w3e6f9a2c4d8

New table service_booking_reschedules, with a partial unique index: at most one pending reschedule per booking. Nothing existing changes.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "x4f7a0b3c5e9"
down_revision = "w3e6f9a2c4d8"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade():
    op.create_table(
        "service_booking_reschedules",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("booking_id", UUID, sa.ForeignKey("service_bookings.id", ondelete="CASCADE"), nullable=False),
        sa.Column("service_id", UUID, nullable=False),
        sa.Column("provider_user_id", UUID),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("old_starts_at", sa.DateTime(), nullable=False),
        sa.Column("old_ends_at", sa.DateTime(), nullable=False),
        sa.Column("new_starts_at", sa.DateTime(), nullable=False),
        sa.Column("new_ends_at", sa.DateTime(), nullable=False),
        sa.Column("participants", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text()),
        sa.Column("decision_reason", sa.Text()),
        sa.Column("requested_by", UUID),
        sa.Column("requested_by_role", sa.String(20)),
        sa.Column("decided_by", UUID),
        sa.Column("decided_by_role", sa.String(20)),
        sa.Column("hold_expires_at", sa.DateTime(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("decided_at", sa.DateTime()),
    )
    for name, cols in (("ix_service_booking_reschedules_booking_id", ["booking_id"]), ("ix_service_booking_reschedules_service_id", ["service_id"]),
                       ("ix_service_booking_reschedules_provider_user_id", ["provider_user_id"]), ("ix_service_booking_reschedules_status", ["status"]),
                       ("ix_service_booking_reschedules_hold", ["status", "hold_expires_at"])):
        op.create_index(name, "service_booking_reschedules", cols)
    op.create_index("uq_service_booking_reschedules_one_pending", "service_booking_reschedules", ["booking_id"], unique=True,
                    postgresql_where=sa.text("status = 'pending'"))


def downgrade():
    op.drop_table("service_booking_reschedules")
