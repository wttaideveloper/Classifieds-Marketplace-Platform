"""Individual physician onboarding: the application a physician files, the review trail, and the per-country registration rules.

A physician is NOT an Enterprise until a Super Admin approves the application. Approval creates a one-person Enterprise (business_category
'individual_practitioner') so services, bookings, payments, invoices and settlements work unchanged.
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.database import Base

PHYSICIAN_CATEGORY = "individual_practitioner"
# draft -> submitted -> approved | rejected | changes_requested (-> submitted again);  approved <-> suspended
EDITABLE = ("draft", "changes_requested")
LIVE = ("draft", "submitted", "changes_requested", "approved", "suspended")      # everything except rejected: one per user, and one per licence


class PhysicianCountryRule(Base):
    """What a physician must give to register in one country. Configured by a Super Admin: nothing here is a statement of any country's law."""

    __tablename__ = "physician_country_rules"

    country = Column(String(2), primary_key=True)                     # ISO 3166-1 alpha-2, upper case
    country_name = Column(String(100), nullable=False)
    authority_label = Column(String(120), nullable=False)             # e.g. "Medical Council" (what the form calls the issuing body)
    number_label = Column(String(80), nullable=False, default="Registration number")
    number_pattern = Column(String(200))                              # optional regular expression the whole number must match
    requires_expiry = Column(Boolean, nullable=False, default=False)
    requires_license_document = Column(Boolean, nullable=False, default=True)
    requires_identity_document = Column(Boolean, nullable=False, default=False)
    extra_fields = Column(JSONB)                                      # [{"key": "state_council", "label": "State council", "required": true}]
    active = Column(Boolean, nullable=False, default=True)
    updated_by = Column(String(100))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class ProviderProfession(Base):
    """A kind of individual provider (physician, coach, dietitian ...). A row overrides the built-in default with the same code
    (app/services/provider_professions.py). A profession that does not require credentials has no licence to show: it is identified by an identity document instead."""

    __tablename__ = "provider_professions"

    code = Column(String(30), primary_key=True)
    label = Column(String(80), nullable=False)
    requires_credentials = Column(Boolean, nullable=False, default=True)
    active = Column(Boolean, nullable=False, default=True)
    updated_by = Column(UUID(as_uuid=True))
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class PhysicianApplication(Base):
    __tablename__ = "physician_applications"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    status = Column(String(20), nullable=False, default="draft", index=True)

    profession = Column(String(30), nullable=False, default="physician", server_default="physician", index=True)
    country = Column(String(2), index=True)
    full_name = Column(String(255))
    email = Column(String(255))
    phone = Column(String(40))
    specialty = Column(String(150))
    qualification = Column(String(255))
    years_experience = Column(Integer)
    bio = Column(Text)

    registration_authority = Column(String(200))
    registration_number = Column(String(100))
    registration_number_key = Column(String(100))                      # upper case letters and digits only: how two spellings of one number are recognised
    registration_issued_on = Column(Date)
    registration_expires_on = Column(Date)
    license_document_url = Column(Text)                                # a POST /uploads/ file
    identity_document_url = Column(Text)
    extra = Column(JSONB)                                              # the country's extra fields

    identity_verified_at = Column(DateTime)                            # a Super Admin has checked the identity document (KYC)
    credentials_verified_at = Column(DateTime)                         # ... and the registration / certificate
    verified_by = Column(UUID(as_uuid=True))
    tenant_id = Column(UUID(as_uuid=True), index=True)                 # set on approval
    enterprise_id = Column(UUID(as_uuid=True), index=True)
    submitted_at = Column(DateTime)
    reviewed_by = Column(UUID(as_uuid=True))
    reviewed_at = Column(DateTime)
    review_note = Column(Text)                                         # the reason for a rejection / change request / suspension, or an approval note
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    __table_args__ = (
        Index("uq_physician_one_live_application_per_user", "user_id", unique=True,
              postgresql_where=text("status <> 'rejected'"), sqlite_where=text("status <> 'rejected'")),
        Index("uq_physician_one_live_licence", "country", "registration_number_key", unique=True,
              postgresql_where=text("status <> 'rejected' AND registration_number_key IS NOT NULL"),
              sqlite_where=text("status <> 'rejected' AND registration_number_key IS NOT NULL")),
    )


class PhysicianApplicationEvent(Base):
    """One line of an application's history: who did what, when, and why."""

    __tablename__ = "physician_application_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    application_id = Column(UUID(as_uuid=True), ForeignKey("physician_applications.id", ondelete="CASCADE"), nullable=False, index=True)
    action = Column(String(30), nullable=False)
    from_status = Column(String(20))
    to_status = Column(String(20))
    actor_id = Column(UUID(as_uuid=True))
    actor_role = Column(String(20))
    note = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
