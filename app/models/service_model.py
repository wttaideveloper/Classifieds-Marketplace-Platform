import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import relationship

from app.db.database import Base


class Service(Base):
    __tablename__ = "services"

    id = Column(
        UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    tenant_id = Column(UUID(as_uuid=True), nullable=True, index=True)

    enterprise_id = Column(
        UUID(as_uuid=True),
        ForeignKey("enterprises.id"),
        nullable=False,
        index=True,
    )

    location_id = Column(
        UUID(as_uuid=True),
        ForeignKey("enterprise_locations.id"),
        nullable=True,
        index=True,
    )

    service_name = Column(String(255), nullable=False, index=True)

    service_description = Column(Text)

    service_category = Column(String(100), nullable=False, index=True)

    service_type = Column(String(100))

    banner_image = Column(Text)

    service_price = Column(Float, nullable=False)

    duration = Column(Integer, nullable=False)

    availability_status = Column(Boolean, default=True)

    availability_schedule = Column(JSONB)

    service_status = Column(Boolean, default=True)

    # a medical consultation: the first N with a physician are free for a patient (see app/services/physician_consultations.py)
    is_consultation = Column(Boolean, nullable=False, default=False, server_default="false")

    status = Column(String(20), default="draft", nullable=False, index=True)

    is_deleted = Column(Boolean, default=False, nullable=False)

    max_participants = Column(Integer)

    provider_name = Column(String(255))

    provider_user_id = Column(UUID(as_uuid=True), nullable=True, index=True)

    instructor_name = Column(String(255))

    delivery_format = Column(String(100))

    package_price = Column(Float)

    currency = Column(String(3), default="USD")
    tax_class = Column(String(50))                     # standard_product | professional_service | event_ticket ... (GET /tax/classes)

    cancellation_policy = Column(Text)

    # --- booking (docs/service-bookings.md) ---
    delivery_modes = Column(JSONB)                          # ["in_person"] | ["virtual"] | ["hybrid"] | ["in_person", "virtual"]; null = worked out from delivery_format
    booking_enabled = Column(Boolean, default=True, nullable=False, server_default="true")
    # Retired: new bookings never wait for approval (revised Booking & Scheduling document). Kept so old rows and clients that still send it keep working.
    requires_approval = Column(Boolean, default=False, nullable=False, server_default="false")
    time_zone = Column(String(64), default="Asia/Kolkata")  # IANA zone the weekly schedule is written in
    # {"free_cancellation_hours": 24, "refund_percent_before": 100, "refund_percent_after": 0, "allow_request_after_window": true}
    cancellation_rules = Column(JSONB)
    venue_instructions = Column(Text)                       # arrival / check-in instructions (the address is the service's location)
    meeting_url = Column(Text)                              # a pasted link (Zoom, Google Meet, ...)
    meeting_provider = Column(String(30))
    meeting_passcode = Column(String(100))
    meeting_instructions = Column(Text)
    # availability beyond the weekly schedule; null = the platform defaults (SERVICE_BOOKING_MIN_NOTICE_MINUTES / SERVICE_BOOKING_MAX_ADVANCE_DAYS)
    min_notice_minutes = Column(Integer)
    max_advance_days = Column(Integer)
    # [{"start_date": "2026-12-25", "end_date": "2026-12-25", "start_time": null, "end_time": null, "reason": "Holiday"}]: whole days, or a time range on those days
    blocked_periods = Column(JSONB)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    enterprise = relationship("Enterprise", backref="services")
    location = relationship("EnterpriseLocation", backref="services")

    __table_args__ = (
        Index("ix_services_tenant_enterprise", "tenant_id", "enterprise_id"),
        Index("ix_services_enterprise_location", "enterprise_id", "location_id"),
    )


class ServiceReview(Base):
    __tablename__ = "service_reviews"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    service_id = Column(UUID(as_uuid=True), ForeignKey("services.id"), nullable=False, index=True)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    reviewer_name = Column(String(255))
    rating = Column(String(10), nullable=False)
    comment = Column(Text)
    is_verified_purchase = Column(Boolean, default=False, nullable=False)  # always False today — no Service booking/order system exists to verify against
    moderation_status = Column(String(20), default="pending", nullable=False, index=True)  # pending|approved|rejected|deleted
    moderation_reason = Column(String(500), nullable=True)  # why a Super Admin rejected, held back or deleted it; shown to its author
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    service = relationship("Service", backref="reviews")

    __table_args__ = (
        Index("ix_service_reviews_service_user", "service_id", "user_id", unique=True),
    )


class ServiceWishlistItem(Base):
    """A service a signed-in user saved for later (same pattern as EventWishlistItem)."""

    __tablename__ = "service_wishlist_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    service_id = Column(UUID(as_uuid=True), ForeignKey("services.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (UniqueConstraint("user_id", "service_id", name="uq_service_wishlist_user_service"),)
