"""Gamification: rules, badges, profiles, the points ledger and earned badges.

Revision ID: i8f2d5b0e4a7
Revises: h7e1c4a9d3f6

Five new tables; nothing existing changes. The default rules and badges live in code, so no seed data is needed.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "i8f2d5b0e4a7"
down_revision = "h7e1c4a9d3f6"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "gamification_rules",
        sa.Column("event_key", sa.String(40), primary_key=True),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("points", sa.Integer, nullable=False, server_default="0"),
        sa.Column("daily_limit", sa.Integer),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("updated_by", UUID),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "gamification_badges",
        sa.Column("code", sa.String(40), primary_key=True),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("description", sa.String(255)),
        sa.Column("metric", sa.String(10), nullable=False, server_default="count"),
        sa.Column("event_key", sa.String(40)),
        sa.Column("threshold", sa.Integer, nullable=False, server_default="1"),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("updated_by", UUID),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "gamification_profiles",
        sa.Column("user_id", UUID, primary_key=True),
        sa.Column("display_name", sa.String(120)),
        sa.Column("total_points", sa.Integer, nullable=False, server_default="0"),
        sa.Column("show_on_leaderboard", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("tenant_id", UUID),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_gamification_profiles_total_points", "gamification_profiles", ["total_points"])
    op.create_index("ix_gamification_profiles_tenant_id", "gamification_profiles", ["tenant_id"])
    op.create_table(
        "gamification_points",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("event_key", sa.String(40), nullable=False),
        sa.Column("source_id", sa.String(64), nullable=False),
        sa.Column("points", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "event_key", "source_id", name="uq_gamification_points_event"),
    )
    op.create_index("ix_gamification_points_user_id", "gamification_points", ["user_id"])
    op.create_index("ix_gamification_points_created_at", "gamification_points", ["created_at"])
    op.create_index("ix_gamification_points_user_event", "gamification_points", ["user_id", "event_key"])
    op.create_table(
        "gamification_user_badges",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", UUID, nullable=False),
        sa.Column("badge_code", sa.String(40), nullable=False),
        sa.Column("awarded_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "badge_code", name="uq_gamification_user_badge"),
    )
    op.create_index("ix_gamification_user_badges_user_id", "gamification_user_badges", ["user_id"])


def downgrade() -> None:
    for table in ("gamification_user_badges", "gamification_points", "gamification_profiles", "gamification_badges", "gamification_rules"):
        op.drop_table(table)
