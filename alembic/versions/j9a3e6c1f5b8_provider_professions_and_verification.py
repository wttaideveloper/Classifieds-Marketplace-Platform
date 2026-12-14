"""Provider professions, identity / credential verification on physician applications.

Revision ID: j9a3e6c1f5b8
Revises: i8f2d5b0e4a7

provider_professions                 Super Admin overrides of the built-in professions
physician_applications.profession    default 'physician' (every existing application keeps working)
physician_applications.identity_verified_at, credentials_verified_at, verified_by
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "j9a3e6c1f5b8"
down_revision = "i8f2d5b0e4a7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_professions",
        sa.Column("code", sa.String(30), primary_key=True),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("requires_credentials", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True)),
        sa.Column("updated_at", sa.DateTime, nullable=False, server_default=sa.func.now()),
    )
    op.add_column("physician_applications", sa.Column("profession", sa.String(30), nullable=False, server_default="physician"))
    op.create_index("ix_physician_applications_profession", "physician_applications", ["profession"])
    op.add_column("physician_applications", sa.Column("identity_verified_at", sa.DateTime))
    op.add_column("physician_applications", sa.Column("credentials_verified_at", sa.DateTime))
    op.add_column("physician_applications", sa.Column("verified_by", postgresql.UUID(as_uuid=True)))


def downgrade() -> None:
    for column in ("verified_by", "credentials_verified_at", "identity_verified_at"):
        op.drop_column("physician_applications", column)
    op.drop_index("ix_physician_applications_profession", table_name="physician_applications")
    op.drop_column("physician_applications", "profession")
    op.drop_table("provider_professions")
