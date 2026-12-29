"""Virtual meeting providers (Zoom, Google Meet, Microsoft Teams): platform switches, merchant connections, links.

The platform only creates and shares meeting links. Nothing here runs a call, records it or tracks who joined.
The transcript tables are storage only; nothing fills them yet.
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.database import Base


class MeetingProviderSetting(Base):
    """The Super Admin's switch for one provider across the whole platform. A provider with no row is on."""

    __tablename__ = "meeting_provider_settings"

    provider = Column(String(20), primary_key=True)
    enabled = Column(Boolean, nullable=False, default=True)
    updated_by = Column(UUID(as_uuid=True), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class MeetingConnection(Base):
    """A business's connected account at one provider. Tokens are stored encrypted. One account per provider per business."""

    __tablename__ = "meeting_connections"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    provider = Column(String(20), nullable=False)
    status = Column(String(20), nullable=False, default="connected")           # connected | reconnect_needed
    account_id = Column(String(255))
    account_email = Column(String(255))
    account_name = Column(String(255))
    access_token = Column(Text)                                                # encrypted
    refresh_token = Column(Text)                                               # encrypted
    token_expires_at = Column(DateTime)
    scope = Column(Text)
    connected_by = Column(UUID(as_uuid=True), nullable=True)
    last_error = Column(String(255))
    capabilities = Column(JSONB)                                               # participant_limit, webinar_supported, webinar_limit, error
    capabilities_checked_at = Column(DateTime)                                 # the last time the provider answered with them
    connected_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (UniqueConstraint("tenant_id", "provider", name="uq_meeting_connection_tenant_provider"),)


class MeetingMerchantSettings(Base):
    __tablename__ = "meeting_merchant_settings"

    tenant_id = Column(UUID(as_uuid=True), primary_key=True)
    default_provider = Column(String(20))
    auto_generate = Column(Boolean, nullable=False, default=True)
    updated_by = Column(UUID(as_uuid=True), nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class MeetingLink(Base):
    """The meeting settings and state of one listing: an event, one session of an event, or one live session of a training. A pasted link takes priority over a generated one."""

    __tablename__ = "meeting_links"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    resource_type = Column(String(30), nullable=False)                         # event | event_session | training_session | service | service_booking | service_slot
    resource_id = Column(UUID(as_uuid=True), nullable=False)                   # the event, the training's live session, the service, or the service booking
    scope = Column(String(100), nullable=False, default="")                    # the session id for one session of an event; the slot start for a shared service slot; "" otherwise
    provider = Column(String(20))                                              # the provider chosen for this listing
    auto_generate = Column(Boolean, nullable=True)                              # null = follow the business default
    manual_link = Column(Text)
    status = Column(String(12), nullable=False, default="none")                # none | created | failed
    external_id = Column(String(255))
    join_url = Column(Text)
    passcode = Column(String(100))
    dial_in = Column(JSONB)
    connection_id = Column(UUID(as_uuid=True), nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    last_error = Column(String(500))
    generated_at = Column(DateTime)
    schedule_key = Column(String(64))                                          # curriculum Live lessons: what the meeting was last scheduled for
    claimed_at = Column(DateTime)                                              # someone is creating the meeting right now
    create_key = Column(String(64))                                            # sent to the provider so a repeated create gives the same meeting
    create_uncertain = Column(Boolean)                                         # the last create may have worked: only a person may try again
    participant_limit = Column(Integer)                                        # one session's own head count; null = the event's / training's capacity
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("resource_type", "resource_id", "scope", name="uq_meeting_link_resource"),
        Index("ix_meeting_links_status", "status", "attempts"),
    )


class MeetingTranscript(Base):
    """What was said in one meeting. Storage only: nothing fetches, writes or returns it yet, so nobody can read one."""

    __tablename__ = "meeting_transcripts"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    resource_type = Column(String(30), nullable=False)                         # as in meeting_links
    resource_id = Column(UUID(as_uuid=True), nullable=False)
    scope = Column(String(100), nullable=False, default="")
    provider = Column(String(20), nullable=False)
    provider_meeting_id = Column(String(255), nullable=False)                  # one place can hold several meetings over time
    language = Column(String(20))
    started_at = Column(DateTime)
    ended_at = Column(DateTime)
    status = Column(String(12), nullable=False, default="pending")             # pending | available | unavailable | failed
    consent_reference = Column(String(100))                                    # the consent that allows it to be kept
    fetched_at = Column(DateTime)
    delete_after = Column(DateTime, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("provider", "provider_meeting_id", "started_at", name="uq_meeting_transcript_meeting"),
        Index("ix_meeting_transcripts_resource", "resource_type", "resource_id", "scope"),
    )


class MeetingTranscriptSegment(Base):
    """One thing one person said. Name and words are stored encrypted (see meeting_crypto)."""

    __tablename__ = "meeting_transcript_segments"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    transcript_id = Column(UUID(as_uuid=True), ForeignKey("meeting_transcripts.id", ondelete="CASCADE"), nullable=False)
    position = Column(Integer, nullable=False)
    speaker_label = Column(Text)                                               # encrypted
    user_id = Column(UUID(as_uuid=True), nullable=True)                        # the matched IHP user, when known
    start_ms = Column(Integer)
    end_ms = Column(Integer)
    text = Column(Text, nullable=False)                                        # encrypted

    __table_args__ = (UniqueConstraint("transcript_id", "position", name="uq_meeting_transcript_segment_position"),)


class MeetingAudit(Base):
    """Who connected, disconnected or changed a link, and when. Never edited. Never holds a token."""

    __tablename__ = "meeting_audit"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    resource_type = Column(String(30))
    resource_id = Column(UUID(as_uuid=True))
    provider = Column(String(20))
    action = Column(String(40), nullable=False)
    actor_id = Column(UUID(as_uuid=True), nullable=True)
    details = Column(JSONB)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
