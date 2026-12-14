"""App usage and navigation insights (docs/usage-analytics.md): what screens and features people use, without recording what they typed."""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Index, String
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.database import Base

EVENT_TYPES = ("screen_view", "tap", "feature_used", "search", "error")


class UsageEvent(Base):
    __tablename__ = "usage_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    tenant_id = Column(UUID(as_uuid=True), nullable=True)
    session_id = Column(String(64), nullable=False)
    event_type = Column(String(20), nullable=False)
    screen = Column(String(120))                                   # the app's own screen name: "bookings/list"
    target = Column(String(120))                                   # what was tapped or used: "book_button", "filter_price"
    properties = Column(JSONB)                                     # a few short, non-personal values
    platform = Column(String(20))
    app_version = Column(String(30))
    occurred_at = Column(DateTime, nullable=False)                 # when it happened on the device (kept within a day of the server's clock)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (Index("ix_usage_events_type_time", "event_type", "occurred_at"), Index("ix_usage_events_session", "session_id", "occurred_at"),
                      Index("ix_usage_events_screen", "screen"))


class UsageConsent(Base):
    """A person's choice. No row = allowed (while ANALYTICS_ENABLED is on)."""

    __tablename__ = "usage_consent"

    user_id = Column(UUID(as_uuid=True), primary_key=True)
    allowed = Column(Boolean, nullable=False, default=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
