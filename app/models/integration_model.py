"""Integrations a business adds itself (first release: CalDAV calendars such as Apple iCloud).

The link to the calendar connection is held HERE (`calendar_connection_id`), so the Google / Outlook tables are unchanged.
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.database import Base


class CustomIntegration(Base):
    """One saved integration of a business. Deleting archives it. Secrets are encrypted and never returned."""

    __tablename__ = "custom_integrations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    kind = Column(String(20), nullable=False)                                  # calendar
    type = Column(String(30), nullable=False)                                  # caldav
    name = Column(String(80), nullable=False)
    preset = Column(String(30))
    enabled = Column(Boolean, nullable=False, default=True)                    # the business's own switch
    config = Column(JSONB, nullable=False, default=dict)                       # not secret: server address, user name
    secrets = Column(Text)                                                     # encrypted JSON; null after a disconnect
    calendar_connection_id = Column(UUID(as_uuid=True), nullable=True)         # the live calendar connection that uses it
    last_tested_at = Column(DateTime)
    last_error = Column(String(500))
    created_by = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    archived_at = Column(DateTime)

    __table_args__ = (Index("ix_custom_integrations_connection", "calendar_connection_id"),)


class IntegrationTypeSetting(Base):
    """The Super Admin's switch for one addable type across the whole platform. A type with no row is on."""

    __tablename__ = "integration_type_settings"

    type = Column(String(30), primary_key=True)
    enabled = Column(Boolean, nullable=False, default=True)
    updated_by = Column(UUID(as_uuid=True), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class IntegrationAudit(Base):
    """Who did what to an integration, and when. Never edited. Never holds a secret."""

    __tablename__ = "integration_audit"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    integration_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    action = Column(String(40), nullable=False)
    actor_id = Column(UUID(as_uuid=True), nullable=True)
    details = Column(JSONB)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
