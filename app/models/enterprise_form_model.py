"""Configurable Enterprise setup forms (docs/enterprise-forms.md).

The first three tables have the same shape as the Event and Training form configuration tables, so the common form builder works on them.
The assignment table holds which form and version a business was given, and afterwards its custom values.
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.database import Base


class EnterpriseFormConfiguration(Base):
    __tablename__ = "enterprise_form_configurations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    description = Column(Text)
    scope = Column(String(20), nullable=False, default="selective")    # global = the default form | selective = a specialized one
    status = Column(String(20), nullable=False, default="draft")       # draft | published | retired
    is_active = Column(Boolean, default=False, nullable=False)
    current_version = Column(Integer, default=1, nullable=False)
    created_by = Column(String(255))
    published_at = Column(DateTime)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class EnterpriseFormConfigurationVersion(Base):
    __tablename__ = "enterprise_form_configuration_versions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    configuration_id = Column(UUID(as_uuid=True), ForeignKey("enterprise_form_configurations.id", ondelete="CASCADE"), nullable=False, index=True)
    version = Column(Integer, nullable=False)
    status = Column(String(20), nullable=False, default="draft")       # draft | published (a published version never changes)
    sections = Column(JSONB, default=list, nullable=False)
    reviewed_hash = Column(String(64), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    reviewed_by = Column(String(255), nullable=True)
    created_by = Column(String(255))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    published_at = Column(DateTime)

    __table_args__ = (UniqueConstraint("configuration_id", "version", name="uq_enterprise_form_config_version"),)


class EnterpriseFormAudit(Base):
    __tablename__ = "enterprise_form_audits"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    configuration_id = Column(UUID(as_uuid=True), ForeignKey("enterprise_form_configurations.id", ondelete="CASCADE"), nullable=True, index=True)
    version_id = Column(UUID(as_uuid=True), ForeignKey("enterprise_form_configuration_versions.id", ondelete="SET NULL"), nullable=True)
    actor_id = Column(String(255))
    action = Column(String(100), nullable=False)
    before = Column(JSONB)
    after = Column(JSONB)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class EnterpriseFormAssignment(Base):
    """One row per business. `version_id` empty = the basic built-in form."""
    __tablename__ = "enterprise_form_assignments"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False, unique=True)
    status = Column(String(30), nullable=False)                        # awaiting_assignment | assigned | completed
    configuration_id = Column(UUID(as_uuid=True), ForeignKey("enterprise_form_configurations.id"), nullable=True, index=True)
    version_id = Column(UUID(as_uuid=True), ForeignKey("enterprise_form_configuration_versions.id"), nullable=True)
    enterprise_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    business_name = Column(String(255))
    contact_email = Column(String(255))
    requested_at = Column(DateTime)                                    # when the business was first told to wait
    assigned_by = Column(String(255))
    assigned_at = Column(DateTime)
    completed_at = Column(DateTime)
    custom_values = Column(JSONB, default=dict)                        # {field key: value}; never part of the public Enterprise
    updated_by = Column(String(255))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (Index("ix_enterprise_form_assignments_status", "status"),)


class EnterpriseFormHistory(Base):
    """What happened to a business's assignment and values, with before and after. Rows are only ever added."""
    __tablename__ = "enterprise_form_history"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    enterprise_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    actor_id = Column(String(255))
    action = Column(String(40), nullable=False)                        # assigned | reassigned | setup | edited
    before = Column(JSONB)
    after = Column(JSONB)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
