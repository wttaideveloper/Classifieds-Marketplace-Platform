"""Individual provider onboarding: LinkedIn, personal ID, certification, private documents and their access log.

Revision ID: n3e7c1a5d9f2
Revises: m2d6b9f4c8e1
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "n3e7c1a5d9f2"
down_revision = "m2d6b9f4c8e1"
branch_labels = None
depends_on = None

UUID = postgresql.UUID(as_uuid=True)
COLUMNS = (
    ("linkedin_url", sa.String(300)), ("personal_id_type", sa.String(40)), ("personal_id_number_enc", sa.Text()), ("personal_id_masked", sa.String(40)),
    ("personal_id_hash", sa.String(64)), ("personal_id_expires_on", sa.Date()), ("certification_name", sa.String(255)), ("issuing_organization", sa.String(255)),
    ("certification_issued_on", sa.Date()), ("certification_expires_on", sa.Date()), ("license_document_id", UUID), ("identity_document_id", UUID),
    ("personal_id_document_id", UUID), ("certificate_document_id", UUID),
)
ONE_LIVE_ID = sa.text("status <> 'rejected' AND personal_id_hash IS NOT NULL")


def upgrade() -> None:
    op.add_column("physician_country_rules", sa.Column("requires_personal_id", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("physician_country_rules", sa.Column("id_types", postgresql.JSONB()))
    for name, kind in COLUMNS:
        op.add_column("physician_applications", sa.Column(name, kind))
    op.create_index("uq_physician_one_live_personal_id", "physician_applications", ["personal_id_hash"], unique=True,
                    postgresql_where=ONE_LIVE_ID, sqlite_where=ONE_LIVE_ID)
    op.create_table(
        "provider_documents",
        sa.Column("id", UUID, primary_key=True), sa.Column("user_id", UUID, nullable=False), sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("original_name", sa.String(200), nullable=False), sa.Column("content_type", sa.String(100), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False), sa.Column("sha256", sa.String(64), nullable=False), sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_provider_documents_user_id", "provider_documents", ["user_id"])
    op.create_table(
        "provider_document_access",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("document_id", UUID, sa.ForeignKey("provider_documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("actor_id", UUID), sa.Column("actor_role", sa.String(20)), sa.Column("action", sa.String(20), nullable=False),
        sa.Column("ip_address", sa.String(64)), sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_provider_document_access_document_id", "provider_document_access", ["document_id"])


def downgrade() -> None:
    op.drop_table("provider_document_access")
    op.drop_table("provider_documents")
    op.drop_index("uq_physician_one_live_personal_id", table_name="physician_applications")
    for name, _ in reversed(COLUMNS):
        op.drop_column("physician_applications", name)
    op.drop_column("physician_country_rules", "id_types")
    op.drop_column("physician_country_rules", "requires_personal_id")
