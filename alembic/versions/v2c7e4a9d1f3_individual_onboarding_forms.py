"""Configurable, versioned onboarding forms for individual providers.

Revision ID: v2c7e4a9d1f3
Revises: t9e4a7c2d5b1

onboarding_forms .scope / .is_active / .current_version / .assignment / .created_by     used by individual forms
onboarding_form_versions                     new: the sections of each version; a published version never changes
onboarding_form_audit                        new: who changed a form and when
physician_applications .domain / .pillar / .form_configuration_version_id / .custom_values

Only new tables and columns that are nullable or have a default, and one data change: an individual form saved as "published" by the earlier
builder becomes "draft". It was never shown to applicants, and it has to be published again to be. Enterprise onboarding forms are not changed.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "v2c7e4a9d1f3"
down_revision = "t9e4a7c2d5b1"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()


def upgrade():
    op.add_column("onboarding_forms", sa.Column("scope", sa.String(20), nullable=True))
    op.add_column("onboarding_forms", sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("onboarding_forms", sa.Column("current_version", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("onboarding_forms", sa.Column("assignment", JSONB, nullable=True))
    op.add_column("onboarding_forms", sa.Column("created_by", sa.String(64), nullable=True))

    op.execute("UPDATE onboarding_forms SET status = 'draft' WHERE registration_type = 'individual' AND status = 'published'")

    op.create_table(
        "onboarding_form_versions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("form_id", UUID, sa.ForeignKey("onboarding_forms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("sections", JSONB, nullable=False),
        sa.Column("created_by", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("form_id", "version", name="uq_onboarding_form_versions_form_version"),
    )
    op.create_index("ix_onboarding_form_versions_form_id", "onboarding_form_versions", ["form_id"])

    op.create_table(
        "onboarding_form_audit",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("form_id", UUID, sa.ForeignKey("onboarding_forms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version_id", UUID, nullable=True),
        sa.Column("actor_id", sa.String(64), nullable=True),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("before", JSONB, nullable=True),
        sa.Column("after", JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_onboarding_form_audit_form_id", "onboarding_form_audit", ["form_id"])

    op.add_column("physician_applications", sa.Column("domain", sa.String(100), nullable=True))
    op.add_column("physician_applications", sa.Column("pillar", sa.String(100), nullable=True))
    op.add_column("physician_applications", sa.Column("form_configuration_version_id", UUID, nullable=True))
    op.add_column("physician_applications", sa.Column("custom_values", JSONB, nullable=True))


def downgrade():
    for column in ("custom_values", "form_configuration_version_id", "pillar", "domain"):
        op.drop_column("physician_applications", column)
    op.drop_index("ix_onboarding_form_audit_form_id", table_name="onboarding_form_audit")
    op.drop_table("onboarding_form_audit")
    op.drop_index("ix_onboarding_form_versions_form_id", table_name="onboarding_form_versions")
    op.drop_table("onboarding_form_versions")
    for column in ("created_by", "assignment", "current_version", "is_active", "scope"):
        op.drop_column("onboarding_forms", column)
