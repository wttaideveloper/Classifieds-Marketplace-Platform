"""Individual physician onboarding: the application a physician files, the review trail, and the per-country registration rules.

A physician is NOT an Enterprise until a Super Admin approves the application. Approval creates a one-person Enterprise (business_category
'individual_practitioner') so services, bookings, payments, invoices and settlements work unchanged.
"""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, text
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
    requires_personal_id = Column(Boolean, nullable=False, default=False, server_default="false")
    id_types = Column(JSONB)                                          # the personal IDs accepted (app/services/personal_id.py); empty = built-in suggestions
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
    domain = Column(String(100))                                       # option values chosen on the onboarding form; no lookup table
    pillar = Column(String(100))
    form_configuration_version_id = Column(UUID(as_uuid=True))        # the onboarding form version the applicant filled in
    custom_values = Column(JSONB)                                      # {stable_key: value} for the form's custom fields

    linkedin_url = Column(String(300))
    # personal ID: the number is encrypted, shown masked, and compared through a keyed hash
    personal_id_type = Column(String(40))
    personal_id_number_enc = Column(Text)
    personal_id_masked = Column(String(40))
    personal_id_hash = Column(String(64))
    personal_id_expires_on = Column(Date)
    # certification (professions without a licence)
    certification_name = Column(String(255))
    issuing_organization = Column(String(255))
    certification_issued_on = Column(Date)
    certification_expires_on = Column(Date)
    # private documents (provider_documents.id); the *_url columns above are the older public uploads
    license_document_id = Column(UUID(as_uuid=True))
    identity_document_id = Column(UUID(as_uuid=True))
    personal_id_document_id = Column(UUID(as_uuid=True))
    certificate_document_id = Column(UUID(as_uuid=True))

    identity_verified_at = Column(DateTime)                            # a Super Admin has checked the identity document (KYC)
    credentials_verified_at = Column(DateTime)                         # ... and the registration / certificate
    verified_by = Column(UUID(as_uuid=True))
    tenant_id = Column(UUID(as_uuid=True), index=True)                 # set on approval
    enterprise_id = Column(UUID(as_uuid=True), index=True)
    # Enterprise Admin access in the identity service (provider_portal_access); no status = never set up
    portal_access_status = Column(String(20), index=True)             # pending | invited | active | failed
    portal_access_error = Column(String(500))                         # for Super Admins
    portal_access_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    portal_access_checked_at = Column(DateTime)
    portal_access_next_attempt_at = Column(DateTime)
    portal_access_locked_until = Column(DateTime)
    identity_tenant_id = Column(UUID(as_uuid=True))                   # set once tenant_id is known to the identity service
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
        Index("uq_physician_one_live_personal_id", "personal_id_hash", unique=True,
              postgresql_where=text("status <> 'rejected' AND personal_id_hash IS NOT NULL"),
              sqlite_where=text("status <> 'rejected' AND personal_id_hash IS NOT NULL")),
    )

    @property
    def portal_access(self):
        """What to show: an approved provider nobody has set up says so, rather than saying nothing."""
        if self.portal_access_status:
            return self.portal_access_status
        return "not_set_up" if self.status in ("approved", "suspended") else None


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


class ProviderNotificationAttempt(Base):
    """One attempt to deliver one notification about an application, on one channel, and its result. Rows are only ever added."""

    __tablename__ = "provider_notification_attempts"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    application_id = Column(UUID(as_uuid=True), ForeignKey("physician_applications.id", ondelete="CASCADE"), nullable=False)
    delivery_key = Column(String(255), nullable=False)          # the notification's once-only key; retries share it
    event_type = Column(String(60), nullable=False)
    channel = Column(String(20), nullable=False)                # email | in_app | push
    recipient_user_id = Column(UUID(as_uuid=True))
    recipient_email = Column(String(255))
    actor_id = Column(UUID(as_uuid=True))                       # whose action caused it; empty = the platform
    actor_role = Column(String(20))
    attempt = Column(Integer, nullable=False, default=1)
    result = Column(String(20), nullable=False)                 # sent | failed | skipped
    error = Column(String(255))
    subject = Column(String(200))
    message = Column(Text)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        Index("ix_provider_notification_attempts_application", "application_id", "created_at"),
        Index("ix_provider_notification_attempts_delivery", "delivery_key", "recipient_email"),
    )


class ProviderDocument(Base):
    """One privately stored, encrypted file an applicant uploaded. The bytes are on disk under UPLOAD_DIR/private."""

    __tablename__ = "provider_documents"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    kind = Column(String(20), nullable=False)
    original_name = Column(String(200), nullable=False)
    content_type = Column(String(100), nullable=False)
    size = Column(Integer, nullable=False)
    sha256 = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ProviderDocumentAccess(Base):
    """Audit: who uploaded, asked for a link to, viewed or downloaded a document."""

    __tablename__ = "provider_document_access"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    document_id = Column(UUID(as_uuid=True), ForeignKey("provider_documents.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_id = Column(UUID(as_uuid=True))
    actor_role = Column(String(20))
    action = Column(String(20), nullable=False)
    ip_address = Column(String(64))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class ProviderConsent(Base):
    """What an applicant agreed to, kept as a record: one row per purpose and application, never deleted (a withdrawal sets revoked_at)."""

    __tablename__ = "provider_consents"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    application_id = Column(UUID(as_uuid=True), ForeignKey("physician_applications.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    purpose = Column(String(30), nullable=False)               # ai_document_review | credential_verification | online_verification
    notice_version = Column(String(40), nullable=False)        # the wording they saw (PROVIDER_CONSENT_VERSION)
    granted_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    revoked_at = Column(DateTime)
    ip_address = Column(String(64))

    __table_args__ = (UniqueConstraint("application_id", "purpose", name="uq_provider_consent_purpose"),)


class ProviderVerificationCheck(Base):
    """One run of a check on an application: an AI document review, a third-party credential check or an online check. Advisory: a reviewer decides."""

    __tablename__ = "provider_verification_checks"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    application_id = Column(UUID(as_uuid=True), ForeignKey("physician_applications.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(20), nullable=False)                  # document_ai | credential (recorded by hand) | vendor_check (automated) | online
    status = Column(String(20), nullable=False, default="pending")   # pending | completed | unavailable | verified | not_verified | inconclusive | unable_to_verify | error
    provider = Column(String(40))                              # the AI model, or the registry / service that answered
    reference_id = Column(String(120))                         # the outside reference of a third-party check
    confidence = Column(Numeric(4, 2))                         # 0 - 1
    result = Column(JSONB)                                     # what the check found (see provider_verification)
    error = Column(String(255))                                # why it is "unavailable"
    requested_by = Column(UUID(as_uuid=True))                  # null = started by the system
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    completed_at = Column(DateTime)
    credential_type = Column(String(30))                       # licence | qualification | certification | registration
    credential_track = Column(String(60))
    mode = Column(String(12))                                  # test | production (vendor checks)
    idempotency_key = Column(String(80))
    retry_of = Column(UUID(as_uuid=True))
    attempt = Column(Integer)

    __table_args__ = (
        Index("uq_provider_check_idempotency", "application_id", "idempotency_key", unique=True,
              postgresql_where=text("idempotency_key IS NOT NULL"), sqlite_where=text("idempotency_key IS NOT NULL")),
        Index("uq_provider_check_pending", "application_id", "provider", "credential_type", unique=True,
              postgresql_where=text("kind = 'vendor_check' AND status = 'pending'"), sqlite_where=text("kind = 'vendor_check' AND status = 'pending'")),
    )


class VerificationVendor(Base):
    """A verification service the Super Admin configured. Which applications it covers, its settings and its encrypted credentials."""

    __tablename__ = "verification_vendors"

    key = Column(String(40), primary_key=True)
    label = Column(String(120), nullable=False)
    kind = Column(String(20), nullable=False)                  # licence | education | identity
    adapter = Column(String(30), nullable=False, default="none")   # the code that talks to it; "none" = no integration yet
    enabled = Column(Boolean, nullable=False, default=False)
    mode = Column(String(12), nullable=False, default="test")
    countries = Column(JSONB, nullable=False, default=list)        # empty = any
    professions = Column(JSONB, nullable=False, default=list)
    credential_types = Column(JSONB, nullable=False, default=list)
    credential_tracks = Column(JSONB, nullable=False, default=list)
    config = Column(JSONB, nullable=False, default=dict)           # not secret
    secrets = Column(Text)                                         # encrypted JSON
    limitations = Column(Text)
    cost_note = Column(Text)
    last_tested_at = Column(DateTime)
    last_test_ok = Column(Boolean)
    last_test_message = Column(String(255))
    updated_by = Column(UUID(as_uuid=True))
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class VerificationVendorAudit(Base):
    """Who changed or tested a vendor's settings. Never edited, never holds a secret."""

    __tablename__ = "verification_vendor_audit"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    vendor = Column(String(40), nullable=False, index=True)
    action = Column(String(40), nullable=False)
    actor_id = Column(UUID(as_uuid=True))
    details = Column(JSONB)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)


class ProviderVerificationCharge(Base):
    """The one verification fee of an application. One row per application, however often it is sent back and resubmitted: a paid fee is never charged again."""

    __tablename__ = "provider_verification_charges"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    application_id = Column(UUID(as_uuid=True), ForeignKey("physician_applications.id", ondelete="CASCADE"), nullable=False, unique=True)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    status = Column(String(12), nullable=False, default="unpaid")    # unpaid | paid | waived | refunded
    amount = Column(Numeric(14, 4))                            # what was paid, in `currency`
    currency = Column(String(3))
    payment_id = Column(UUID(as_uuid=True))
    paid_at = Column(DateTime)
    waived_reason = Column(String(255))
    waived_by = Column(UUID(as_uuid=True))                     # null = waived by a rule
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
