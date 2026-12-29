"""Individual physician onboarding: the application, the per-country rules, the review actions and the free-consultation allowance."""
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.individual_form_schema import CustomValueIn, CustomValueOut


class ExtraField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(..., pattern=r"^[a-z][a-z0-9_]{0,39}$")
    label: str = Field(..., min_length=1, max_length=120)
    required: bool = True


class IdTypeRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(..., pattern=r"^[a-z][a-z0-9_]{1,39}$", description="e.g. pan, passport")
    label: str = Field(..., min_length=1, max_length=120)
    pattern: str | None = Field(None, max_length=200, description="Regular expression for the number, upper case without spaces or hyphens")
    example: str | None = Field(None, max_length=60)
    requires_expiry: bool = False
    document_required: bool = True


class PersonalIdTypes(BaseModel):
    country: str
    required: bool = Field(..., description="Whether an application for this country must include a personal ID")
    normalisation: str = "Upper case; spaces, dots and hyphens removed before matching the pattern"
    id_types: list[IdTypeRule]


class DocumentMeta(BaseModel):
    id: UUID
    kind: str
    name: str
    content_type: str
    size: int
    uploaded_at: datetime


class DocumentLink(BaseModel):
    url: str = Field(..., description="Relative to the API's address. Works without a token until expires_at")
    expires_at: datetime


class DocumentAccessEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    actor_id: UUID | None = None
    actor_role: str | None = None
    action: str
    ip_address: str | None = None
    created_at: datetime


class CountryRuleIn(BaseModel):
    """What a physician must give to register in this country. A Super Admin configures it: it is not a statement of any country's law."""
    model_config = ConfigDict(extra="forbid")
    country_name: str = Field(..., min_length=1, max_length=100)
    authority_label: str = Field(..., min_length=1, max_length=120, description="What the form calls the issuing body, e.g. 'Medical Council'")
    number_label: str = Field("Registration number", min_length=1, max_length=80)
    number_pattern: str | None = Field(None, max_length=200, description="Optional regular expression the whole number must match")
    requires_expiry: bool = False
    requires_license_document: bool = True
    requires_identity_document: bool = False
    extra_fields: list[ExtraField] = Field(default_factory=list, max_length=10)
    requires_personal_id: bool = Field(False, description="Ask every applicant for a personal ID (type, number, document)")
    id_types: list[IdTypeRule] = Field(default_factory=list, max_length=15, description="Accepted personal IDs; empty = built-in suggestions")
    active: bool = True

    @field_validator("id_types", mode="before")
    @classmethod
    def _none_is_empty(cls, value):
        return value or []


class CountryRuleResponse(CountryRuleIn):
    model_config = ConfigDict(from_attributes=True)
    country: str


class ApplicationDraft(BaseModel):
    """Every field is optional so a physician can save a draft part-way. Documents are the `url` returned by POST /api/v1/uploads/."""
    model_config = ConfigDict(extra="forbid")
    profession: str | None = Field(None, max_length=30, description="From GET /physicians/professions: physician, dietitian, coach ... Default physician")
    country: str | None = Field(None, min_length=2, max_length=2, description="ISO 3166-1 alpha-2, e.g. IN")
    full_name: str | None = Field(None, max_length=255)
    email: str | None = Field(None, max_length=255)
    phone: str | None = Field(None, max_length=40)
    specialty: str | None = Field(None, max_length=150)
    qualification: str | None = Field(None, max_length=255)
    years_experience: int | None = Field(None, ge=0, le=80)
    bio: str | None = Field(None, max_length=4000)
    registration_authority: str | None = Field(None, max_length=200)
    registration_number: str | None = Field(None, max_length=100)
    registration_issued_on: date | None = None
    registration_expires_on: date | None = None
    license_document_url: str | None = None
    identity_document_url: str | None = None
    extra: dict[str, str] | None = Field(None, description="The country's extra fields, by key")
    linkedin_url: str | None = Field(None, max_length=300, description="Optional LinkedIn profile, e.g. https://www.linkedin.com/in/name")
    personal_id_type: str | None = Field(None, max_length=40, description="A code from GET /physicians/id-types")
    personal_id_number: str | None = Field(None, max_length=60, description="Write only: responses carry personal_id_number_masked")
    personal_id_expires_on: date | None = None
    certification_name: str | None = Field(None, max_length=255)
    issuing_organization: str | None = Field(None, max_length=255)
    certification_issued_on: date | None = None
    certification_expires_on: date | None = None
    license_document_id: UUID | None = Field(None, description="From POST /physicians/documents with kind=license")
    identity_document_id: UUID | None = Field(None, description="kind=identity")
    personal_id_document_id: UUID | None = Field(None, description="kind=personal_id")
    certificate_document_id: UUID | None = Field(None, description="kind=certificate")
    domain: str | None = Field(None, max_length=100, description="An option value of the form's domain field")
    pillar: str | None = Field(None, max_length=100, description="An option value of the form's pillar field")
    form_configuration_version_id: UUID | None = Field(None, description="version_id from GET /physicians/form-configuration/active")
    custom_values: list[CustomValueIn] | None = Field(None, max_length=200, description="The answers to the form's custom fields. Replaces the saved set")

    @field_validator("linkedin_url")
    @classmethod
    def _linkedin(cls, value):
        value = (value or "").strip()
        if not value:
            return None
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if (parts.scheme not in ("http", "https") or parts.username or not (host == "linkedin.com" or host.endswith(".linkedin.com"))
                or not parts.path.strip("/") or any(c.isspace() for c in value)):
            raise ValueError("Enter a LinkedIn profile address, e.g. https://www.linkedin.com/in/your-name")
        return value

    @field_validator("country")
    @classmethod
    def _upper(cls, value):
        return value.upper() if value else value


class ApplicationEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    action: str
    from_status: str | None = None
    to_status: str | None = None
    actor_role: str | None = None
    note: str | None = None
    created_at: datetime


class ProviderAuditEntry(BaseModel):
    at: datetime
    source: Literal["application", "document", "payment", "notification"]
    action: str
    actor_id: UUID | None = None
    actor_role: str | None = None
    reason: str | None = None
    details: dict = Field(default_factory=dict)


class ProviderAuditPage(BaseModel):
    application_id: UUID
    items: list[ProviderAuditEntry]
    total: int
    page: int
    page_size: int


class VerificationFeeSettings(BaseModel):
    """The applicant verification fee, set by a Super Admin."""
    enabled: bool = Field(False, description="Off by default. When on, an application cannot be submitted (or approved, see collect_before) until the fee is paid or waived")
    amount: Decimal = Field(Decimal(0), ge=0, description="In `currency`, before tax unless prices_include_tax")
    currency: str | None = Field(None, min_length=3, max_length=3, description="Empty = the platform base currency")
    prices_include_tax: bool = False
    collect_before: Literal["submit", "approval"] = Field("submit", description="submit: pay before sending the application. approval: send it, but a Super Admin cannot approve until it is paid")
    waived_countries: list[str] = Field(default_factory=list, description="ISO country codes whose applicants pay nothing")
    waived_professions: list[str] = Field(default_factory=list, description="Profession codes whose applicants pay nothing")
    description: str = Field("Application verification fee", min_length=3, max_length=120, description="The line on the invoice")


class VerificationFee(BaseModel):
    """What an applicant owes for their application. Pay it with POST /payments using `checkout`."""
    enabled: bool
    required: bool = Field(..., description="true while the fee is owed")
    state: Literal["not_required", "unpaid", "paid", "waived", "refunded"]
    amount: Decimal
    currency: str
    prices_include_tax: bool
    collect_before: str
    description: str
    can_pay: bool
    checkout: dict | None = Field(None, description="{purchase_type: provider_verification, purchase_id, currency}: send these to POST /payments/quote and POST /payments")
    payment_id: UUID | None = None
    paid_at: datetime | None = None
    waived_reason: str | None = None


class WaiveBody(BaseModel):
    reason: str = Field(..., min_length=3, max_length=255)


class ConsentBody(BaseModel):
    purposes: list[str] = Field(..., min_length=1, description="ai_document_review, credential_verification, online_verification")


class ConsentState(BaseModel):
    purpose: str
    granted: bool
    granted_at: datetime | None = None
    revoked_at: datetime | None = None
    notice_version: str | None = None


class ConsentPurpose(BaseModel):
    code: str
    label: str
    description: str


class ConsentNotice(BaseModel):
    version: str = Field(..., description="The wording version; consents are stored with it")
    purposes: list[ConsentPurpose]


class CredentialCheckBody(BaseModel):
    status: Literal["pending", "verified", "not_verified", "inconclusive"]
    reference_id: str | None = Field(None, max_length=120, description="The registry / service's own reference for this check")
    source: str | None = Field(None, max_length=40, description="Who answered, e.g. WES or the medical council")
    note: str | None = Field(None, max_length=500)
    credential_type: Literal["licence", "qualification", "certification", "registration"] | None = None
    credential_track: str | None = Field(None, max_length=60)


class VerificationCheck(BaseModel):
    id: UUID
    kind: Literal["document_ai", "credential", "online"]
    status: str = Field(..., description="completed | unavailable (AI) / pending | verified | not_verified | inconclusive (credential)")
    provider: str | None = None
    reference_id: str | None = None
    confidence: float | None = Field(None, description="0 - 1. Advisory only")
    result: dict | None = Field(None, description="document_ai: {advice: ok|review|concern, documents: [{kind, flags, matches, confidence}]}. online: {summary, findings, sources, risk_flags}")
    error: str | None = Field(None, description="Why a check is unavailable")
    requested_by: UUID | None = None
    created_at: datetime
    completed_at: datetime | None = None


CredentialType = Literal["licence", "qualification", "certification", "registration"]
CheckStatus = Literal["not_configured", "pending", "verified", "not_verified", "unable_to_verify", "error"]


class VendorField(BaseModel):
    key: str
    label: str
    secret: bool
    required: bool
    choices: list[str] | None = None


class VendorAdapterInfo(BaseModel):
    adapter: str
    label: str
    modes: list[Literal["test", "production"]]
    fields: list[VendorField]
    shared_fields: list[str] = Field(..., description="The application fields sent to the vendor")


class Vendor(BaseModel):
    vendor: str
    label: str
    kind: Literal["licence", "education", "identity"]
    adapter: str = Field(..., description="The integration behind it; none = not connected, record results by hand")
    status: Literal["ready", "disabled", "not_configured"]
    enabled: bool
    mode: Literal["test", "production"]
    countries: list[str]
    professions: list[str]
    credential_types: list[str]
    credential_tracks: list[str]
    config: dict
    secrets_set: list[str] = Field(..., description="Names of the stored credentials; their values are never returned")
    fields: list[VendorField]
    shared_fields: list[str]
    limitations: str | None = None
    cost_note: str | None = None
    last_tested_at: datetime | None = None
    last_test_ok: bool | None = None
    last_test_message: str | None = None
    updated_at: datetime | None = None


class VendorCatalog(BaseModel):
    items: list[Vendor]
    adapters: list[VendorAdapterInfo]


class VendorSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str | None = Field(None, min_length=1, max_length=120)
    kind: Literal["licence", "education", "identity"] | None = None
    adapter: str | None = Field(None, max_length=30)
    enabled: bool | None = None
    mode: Literal["test", "production"] | None = None
    countries: list[str] | None = Field(None, max_length=250, description="ISO 3166-1 alpha-2")
    professions: list[str] | None = Field(None, max_length=100)
    credential_types: list[CredentialType] | None = None
    credential_tracks: list[str] | None = Field(None, max_length=50)
    config: dict | None = None
    secrets: dict[str, str | None] | None = None
    limitations: str | None = Field(None, max_length=2000)
    cost_note: str | None = Field(None, max_length=1000)


class VendorTestResult(BaseModel):
    vendor: str
    ok: bool
    message: str
    mode: Literal["test", "production"]
    checked_at: datetime


class VendorAuditItem(BaseModel):
    vendor: str
    action: str
    actor_id: UUID | None = None
    details: dict
    created_at: datetime


class VendorAuditPage(BaseModel):
    items: list[VendorAuditItem]
    total: int


class StartCheckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    vendor: str = Field(..., max_length=40)
    credential_type: CredentialType
    credential_track: str | None = Field(None, max_length=60)


class CheckConsent(BaseModel):
    given: bool
    given_at: str | None = None
    notice_version: str | None = None


class CredentialCheckView(BaseModel):
    check_id: UUID
    application_id: UUID
    source: Literal["automated", "manual"]
    vendor: str | None = None
    credential_type: str | None = None
    credential_track: str | None = None
    mode: Literal["test", "production"] | None = None
    test: bool = Field(..., description="true: a test-mode result. Never treat it as a verification")
    status: CheckStatus
    reference_id: str | None = None
    summary: str | None = None
    error: str | None = None
    consent: CheckConsent = Field(..., description="As it was when the check was started or recorded")
    advisory: bool = True
    requested_by: UUID | None = None
    requested_at: datetime
    completed_at: datetime | None = None
    attempt: int = 1
    retry_of: UUID | None = None
    can_retry: bool


class CheckVendor(BaseModel):
    vendor: str
    label: str
    kind: str
    availability: Literal["ready", "disabled", "not_configured"]
    mode: Literal["test", "production"]
    status: CheckStatus | None = Field(None, description="The latest automated check; not_configured when it cannot run; null = ready, never run")
    credential_types: list[str]
    credential_tracks: list[str]


class ApplicationChecks(BaseModel):
    application_id: UUID
    advisory: bool = True
    consent: CheckConsent
    vendors: list[CheckVendor]
    items: list[CredentialCheckView]


class VerificationSummary(BaseModel):
    application_id: UUID
    advisory: bool = True
    ai_enabled: bool = Field(..., description="false: nothing is sent to an AI provider (PROVIDER_AI_ENABLED is off or no key is set)")
    credential_provider: str
    document_ai: VerificationCheck | None = None
    credential: VerificationCheck | None = None
    online: VerificationCheck | None = None
    consents: list[ConsentState]
    fee: VerificationFee
    history: list[VerificationCheck] = Field(default_factory=list)


class ApplicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    user_id: UUID
    status: str = Field(..., description="draft | submitted | changes_requested | approved | rejected | suspended")
    profession: str = "physician"
    profession_label: str | None = None
    identity_verified: bool = Field(False, description="A Super Admin has checked the identity document (KYC)")
    credentials_verified: bool = Field(False, description="A Super Admin has checked the registration or certificate")
    country: str | None = None
    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    specialty: str | None = None
    qualification: str | None = None
    years_experience: int | None = None
    bio: str | None = None
    registration_authority: str | None = None
    registration_number: str | None = None
    registration_issued_on: date | None = None
    registration_expires_on: date | None = None
    license_document_url: str | None = None
    identity_document_url: str | None = None
    extra: dict | None = None
    linkedin_url: str | None = None
    personal_id_type: str | None = None
    personal_id_number_masked: str | None = Field(None, description="Only the last characters; the full number is never returned")
    personal_id_expires_on: date | None = None
    certification_name: str | None = None
    issuing_organization: str | None = None
    certification_issued_on: date | None = None
    certification_expires_on: date | None = None
    license_document_id: UUID | None = None
    identity_document_id: UUID | None = None
    personal_id_document_id: UUID | None = None
    certificate_document_id: UUID | None = None
    domain: str | None = None
    pillar: str | None = None
    form_configuration_id: UUID | None = None
    form_configuration_version_id: UUID | None = Field(None, description="The onboarding form version the application was filled with")
    custom_values: list[CustomValueOut] = Field(default_factory=list)
    documents: list[DocumentMeta] = Field(default_factory=list, description="The private documents attached to this application")
    verification_fee: VerificationFee | None = Field(None, description="What the applicant owes for the verification of this application (state not_required when the fee is off)")
    enterprise_id: UUID | None = Field(None, description="Set when approved: the physician's own (one-person) business")
    portal_access: str | None = Field(None, description="Enterprise Admin access once approved: not_set_up | pending | invited (sign in to finish) | active | failed")
    portal_access_checked_at: datetime | None = None
    portal_access_error: str | None = Field(None, description="Why the last try failed (Super Admin only)")
    submitted_at: datetime | None = None
    reviewed_at: datetime | None = None
    review_note: str | None = Field(None, description="Why it was rejected / needs changes / was suspended")
    can_edit: bool = False
    can_submit: bool = False
    missing: list[dict] = Field(default_factory=list, description="What a submit would still refuse: [{field, message}]")
    history: list[ApplicationEventResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class PortalAccessLink(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity_tenant_id: UUID = Field(..., description="The id of the organisation in the identity service; the applicant must be its tenant_owner")


class ApplicationListItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    user_id: UUID
    status: str
    profession: str = "physician"
    country: str | None = None
    full_name: str | None = None
    email: str | None = None
    specialty: str | None = None
    registration_number: str | None = None
    enterprise_id: UUID | None = None
    portal_access: str | None = None
    submitted_at: datetime | None = None
    reviewed_at: datetime | None = None


class ApplicationPage(BaseModel):
    items: list[ApplicationListItem]
    total: int
    page: int
    page_size: int


class ReviewNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str | None = Field(None, max_length=2000)


class VerifyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    identity_verified: bool | None = Field(None, description="The identity document (KYC) has been checked. false clears it. Omit to leave unchanged")
    credentials_verified: bool | None = Field(None, description="The registration or certificate has been checked. Omit to leave unchanged")
    note: str | None = Field(None, max_length=2000)


class ProfessionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(..., min_length=2, max_length=80)
    requires_credentials: bool = Field(True, description="true = a registration number, issuing authority and certificate are asked for (as the country's rule says). "
                                                         "false (a coach, a trainer) = no licence is asked for and an identity document is always required")
    active: bool = True


class ProfessionResponse(ProfessionIn):
    code: str
    custom: bool = False


class ReviewReason(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(..., min_length=3, max_length=2000, description="Shown to the physician")
    notification_reason: str | None = Field(None, min_length=3, max_length=300, description="Optional wording to include in the e-mail and push message. "
                                            "Refused (422) if it holds an ID or licence number, a link or an e-mail address")


class ConsultationPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    free_consultations: int = Field(..., ge=0, le=2, description="Free consultations a patient gets with each physician before paying. 0 turns it off")


class ConsultationAllowance(BaseModel):
    service_id: UUID
    applies: bool = Field(..., description="The service is a consultation with an individual physician, and the caller is a patient")
    free_allowance: int
    used: int
    remaining: int
    next_is_free: bool
    price: float = Field(..., description="The service's price")
    price_to_pay: float = Field(..., description="0 when the next booking is free")
    currency: str | None = None


class StartingPrice(BaseModel):
    currency: str
    amount: float = Field(description="The lowest active service price in this currency. Currencies are never mixed")


class DirectoryService(BaseModel):
    id: UUID
    name: str
    category: str | None = None
    price: float
    currency: str | None = None
    duration_minutes: int | None = None
    delivery_modes: list[str] = Field(default_factory=list)


class DirectoryProvider(BaseModel):
    enterprise_id: UUID = Field(description="Use it to list the provider's services and book (POST /service-bookings)")
    display_name: str | None = None
    profession: str
    profession_label: str | None = None
    specialty: str | None = None
    qualification: str | None = None
    years_experience: int | None = None
    bio: str | None = None
    country: str | None = None
    verified: bool = Field(description="A Super Admin has recorded the identity or credential check")
    average_rating: float | None = None
    review_count: int
    service_count: int
    starting_prices: list[StartingPrice]
    services: list[DirectoryService] | None = Field(None, description="Only on the detail call")


class DirectoryPage(BaseModel):
    items: list[DirectoryProvider]
    total: int
    page: int
    page_size: int
