"""Merchant calendar sync (Google Calendar / Microsoft Outlook) and customer calendar invitations."""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID

from app.db.database import Base


class CalendarConnection(Base):
    """A business's connected calendar account. One per business (the recommended initial limit). Tokens are encrypted, never returned."""

    __tablename__ = "calendar_connections"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False, unique=True)
    provider = Column(String(20), nullable=False)                              # google | microsoft
    status = Column(String(20), nullable=False, default="connected")           # connected | reconnect_needed
    account_email = Column(String(255))
    account_name = Column(String(255))
    access_token = Column(Text)                                                # encrypted
    refresh_token = Column(Text)                                               # encrypted
    token_expires_at = Column(DateTime)
    scope = Column(Text)
    calendar_id = Column(String(255))                                          # the chosen calendar; null = the account's primary calendar
    calendar_name = Column(String(255))
    connected_by = Column(UUID(as_uuid=True), nullable=True)
    last_error = Column(String(500))
    connected_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class CalendarSettings(Base):
    """A business's calendar preferences."""

    __tablename__ = "calendar_settings"

    tenant_id = Column(UUID(as_uuid=True), primary_key=True)
    customer_invitations = Column(Boolean, nullable=True)                      # null = the platform default (CALENDAR_INVITES_DEFAULT)
    updated_by = Column(UUID(as_uuid=True), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class CalendarSyncItem(Base):
    """One appointment or session written to a business's external calendar, with its external id and sync state (the integration log)."""

    __tablename__ = "calendar_sync_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    connection_id = Column(UUID(as_uuid=True), nullable=True)
    provider = Column(String(20))
    resource_type = Column(String(30), nullable=False)                         # service_booking | service_slot | event | event_session | training_session
    resource_id = Column(UUID(as_uuid=True), nullable=False)
    scope = Column(String(100), nullable=False, default="")                    # event session id / slot start; "" otherwise
    title = Column(String(255))
    starts_at = Column(DateTime)                                               # UTC, as last written
    external_id = Column(String(255))                                          # the event id in Google / Outlook, the file name in CalDAV
    calendar_id = Column(String(255))                                          # the calendar it was written to; "" = primary, null = not recorded
    status = Column(String(20), nullable=False, default="pending")            # pending | synced | failed | removed | missing_externally
    fingerprint = Column(String(64))                                           # what was last written: a change means an update is due
    meeting_hosted = Column(Boolean, nullable=False, default=False)             # external_id is the Google Meet event itself (one entry, not two)
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(String(500))
    synced_at = Column(DateTime)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("tenant_id", "resource_type", "resource_id", "scope", name="uq_calendar_sync_item"),
        Index("ix_calendar_sync_items_status", "status", "attempts"),
    )


class CalendarInvite(Base):
    """One calendar invitation e-mail (REQUEST or CANCEL) sent, or tried, to a customer. The latest row per (uid, recipient) is its state."""

    __tablename__ = "calendar_invites"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    uid = Column(String(255), nullable=False)                                  # the iCalendar UID: the same entry in the customer's calendar
    recipient_email = Column(String(255), nullable=False)
    resource_type = Column(String(30), nullable=False)
    resource_id = Column(UUID(as_uuid=True), nullable=False)
    scope = Column(String(100), nullable=False, default="")
    method = Column(String(10), nullable=False)                                # REQUEST | CANCEL
    sequence = Column(Integer, nullable=False, default=0)
    fingerprint = Column(String(64))
    title = Column(String(255))                                                # as sent, to cancel an entry that no longer exists
    starts_at = Column(DateTime)
    status = Column(String(10), nullable=False, default="pending")            # pending | sent | failed
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(String(500))
    sent_at = Column(DateTime)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)

    __table_args__ = (Index("ix_calendar_invites_uid_recipient", "uid", "recipient_email"),)
