"""configurable Enterprise setup forms

Five new tables and one default form (the four fields setup asked before). Nothing existing is changed, and no business is required to use a form
until ENTERPRISE_FORM_REQUIRED_FROM is set.

Revision ID: x5e9c3a7b2d4
Revises: w4d8b2f6a1c9
"""
import uuid
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "x5e9c3a7b2d4"
down_revision = "w4d8b2f6a1c9"
branch_labels = None
depends_on = None

DEFAULT_CONFIGURATION_ID = uuid.UUID("00000000-0000-4000-a000-000000000021")
DEFAULT_VERSION_ID = uuid.UUID("00000000-0000-4000-a000-000000000022")

SECTIONS = [("business", "Business details"), ("contact", "Contact"), ("address", "Addresses"), ("branding", "Branding")]
# (section, key, label, type, value type, renderer, required, on, rules)
FIELDS = [
    ('business', 'business_short_name', 'Business name', 'short_text', 'string', 'text', True, True, {'max_length': 100}),
    ('business', 'business_legal_name', 'Legal name', 'short_text', 'string', 'text', True, True, {'max_length': 255}),
    ('business', 'business_email', 'Business email', 'short_text', 'string', 'text', True, True, {'max_length': 255, 'format': 'email'}),
    ('business', 'base_currency', 'Base currency', 'dropdown', 'string', 'select', False, True, {}),
    ('business', 'business_category', 'Category', 'short_text', 'string', 'text', False, False, {'max_length': 100}),
    ('business', 'business_description', 'Description', 'long_text', 'string', 'textarea', False, False, {'max_length': 5000}),
    ('business', 'tagline', 'Tagline', 'short_text', 'string', 'text', False, False, {'max_length': 255}),
    ('business', 'registration_number', 'Registration number', 'short_text', 'string', 'text', False, False, {'max_length': 100}),
    ('business', 'year_founded', 'Year founded', 'number', 'number', 'number', False, False, {'min': 1800, 'max': 2100, 'decimals': 0}),
    ('contact', 'business_phone', 'Business phone', 'short_text', 'string', 'text', False, False, {'max_length': 30, 'format': 'phone'}),
    ('contact', 'website', 'Website', 'reference_url', 'string', 'url', False, False, {}),
    ('contact', 'primary_contact_name', 'Primary contact', 'short_text', 'string', 'text', False, False, {'max_length': 255}),
    ('contact', 'primary_contact_title', 'Contact title', 'short_text', 'string', 'text', False, False, {'max_length': 100}),
    ('contact', 'secondary_email', 'Secondary email', 'short_text', 'string', 'text', False, False, {'max_length': 255, 'format': 'email'}),
    ('contact', 'secondary_phone', 'Secondary phone', 'short_text', 'string', 'text', False, False, {'max_length': 30, 'format': 'phone'}),
    ('address', 'registered_address', 'Registered address', 'long_text', 'string', 'textarea', False, False, {'max_length': 2000}),
    ('address', 'business_address', 'Business address', 'long_text', 'string', 'textarea', False, False, {'max_length': 2000}),
    ('address', 'communication_address', 'Communication address', 'long_text', 'string', 'textarea', False, False, {'max_length': 2000}),
    ('address', 'suite_unit', 'Suite / unit', 'short_text', 'string', 'text', False, False, {'max_length': 100}),
    ('branding', 'logo_url', 'Logo', 'additional_images', 'string', 'image_uploader', False, False, {'max_items': 1}),
    ('branding', 'banner_url', 'Banner', 'additional_images', 'string', 'image_uploader', False, False, {'max_items': 1}),
    ('branding', 'brand_color', 'Brand colour', 'short_text', 'string', 'text', False, False, {'max_length': 20}),
]


def _sections() -> list:
    out = []
    for position, (section, label) in enumerate(SECTIONS, start=1):
        fields = [{"id": f"field_{key}", "source": "core", "core_key": key, "stable_key": key, "label": title, "renderer": renderer, "value_type": value_type,
                   "field_type": field_type, "required": required, "is_enabled": enabled, "position": i, "placeholder": None, "help_text": None, "options": [],
                   "validation": rules, "composite_config": None}
                  for i, (_, key, title, field_type, value_type, renderer, required, enabled, rules) in enumerate((f for f in FIELDS if f[0] == section), start=1)]
        out.append({"id": f"section_{section}", "stable_key": section, "label": label, "description": None, "position": position, "is_enabled": True, "fields": fields})
    return out


def _now():
    return sa.text("now()")


def upgrade():
    configurations = op.create_table(
        "enterprise_form_configurations",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text()),
        sa.Column("scope", sa.String(20), nullable=False, server_default="selective"),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("current_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_by", sa.String(255)),
        sa.Column("published_at", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=_now()),
        sa.Column("updated_at", sa.DateTime(), server_default=_now()),
    )
    versions = op.create_table(
        "enterprise_form_configuration_versions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("configuration_id", UUID(as_uuid=True), sa.ForeignKey("enterprise_form_configurations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="draft"),
        sa.Column("sections", JSONB, nullable=False, server_default="[]"),
        sa.Column("reviewed_hash", sa.String(64)),
        sa.Column("reviewed_at", sa.DateTime()),
        sa.Column("reviewed_by", sa.String(255)),
        sa.Column("created_by", sa.String(255)),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=_now()),
        sa.Column("published_at", sa.DateTime()),
        sa.UniqueConstraint("configuration_id", "version", name="uq_enterprise_form_config_version"),
    )
    op.create_index("ix_enterprise_form_configuration_versions_configuration_id", "enterprise_form_configuration_versions", ["configuration_id"])
    op.create_table(
        "enterprise_form_audits",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("configuration_id", UUID(as_uuid=True), sa.ForeignKey("enterprise_form_configurations.id", ondelete="CASCADE")),
        sa.Column("version_id", UUID(as_uuid=True), sa.ForeignKey("enterprise_form_configuration_versions.id", ondelete="SET NULL")),
        sa.Column("actor_id", sa.String(255)),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("before", JSONB),
        sa.Column("after", JSONB),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=_now()),
    )
    op.create_index("ix_enterprise_form_audits_configuration_id", "enterprise_form_audits", ["configuration_id"])
    op.create_table(
        "enterprise_form_assignments",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("configuration_id", UUID(as_uuid=True), sa.ForeignKey("enterprise_form_configurations.id")),
        sa.Column("version_id", UUID(as_uuid=True), sa.ForeignKey("enterprise_form_configuration_versions.id")),
        sa.Column("enterprise_id", UUID(as_uuid=True)),
        sa.Column("business_name", sa.String(255)),
        sa.Column("contact_email", sa.String(255)),
        sa.Column("requested_at", sa.DateTime()),
        sa.Column("assigned_by", sa.String(255)),
        sa.Column("assigned_at", sa.DateTime()),
        sa.Column("completed_at", sa.DateTime()),
        sa.Column("custom_values", JSONB),
        sa.Column("updated_by", sa.String(255)),
        sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=_now()),
    )
    op.create_index("ix_enterprise_form_assignments_configuration_id", "enterprise_form_assignments", ["configuration_id"])
    op.create_index("ix_enterprise_form_assignments_enterprise_id", "enterprise_form_assignments", ["enterprise_id"])
    op.create_index("ix_enterprise_form_assignments_status", "enterprise_form_assignments", ["status"])
    op.create_table(
        "enterprise_form_history",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), nullable=False),
        sa.Column("enterprise_id", UUID(as_uuid=True)),
        sa.Column("actor_id", sa.String(255)),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("before", JSONB),
        sa.Column("after", JSONB),
        sa.Column("created_at", sa.DateTime(), nullable=False, server_default=_now()),
    )
    op.create_index("ix_enterprise_form_history_tenant_id", "enterprise_form_history", ["tenant_id"])
    op.create_index("ix_enterprise_form_history_enterprise_id", "enterprise_form_history", ["enterprise_id"])

    now = datetime.utcnow()
    op.bulk_insert(configurations, [{"id": DEFAULT_CONFIGURATION_ID, "name": "Default Enterprise form", "description": "Basic business details", "scope": "global",
                                     "status": "published", "is_active": True, "current_version": 1, "created_by": "system", "published_at": now,
                                     "created_at": now, "updated_at": now}])
    op.bulk_insert(versions, [{"id": DEFAULT_VERSION_ID, "configuration_id": DEFAULT_CONFIGURATION_ID, "version": 1, "status": "published",
                               "sections": _sections(), "created_by": "system", "created_at": now, "published_at": now}])


def downgrade():
    for table in ("enterprise_form_history", "enterprise_form_assignments", "enterprise_form_audits", "enterprise_form_configuration_versions", "enterprise_form_configurations"):
        op.drop_table(table)
