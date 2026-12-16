"""Individual physician onboarding: the application, the per-country rules, the review actions and the free-consultation allowance."""
from datetime import date, datetime
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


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
    documents: list[DocumentMeta] = Field(default_factory=list, description="The private documents attached to this application")
    enterprise_id: UUID | None = Field(None, description="Set when approved: the physician's own (one-person) business")
    submitted_at: datetime | None = None
    reviewed_at: datetime | None = None
    review_note: str | None = Field(None, description="Why it was rejected / needs changes / was suspended")
    can_edit: bool = False
    can_submit: bool = False
    missing: list[dict] = Field(default_factory=list, description="What a submit would still refuse: [{field, message}]")
    history: list[ApplicationEventResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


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
