from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator

from app.schemas.common_schema import (
    BusinessHoursEntry,
    EntityStatus,
    EnterpriseStatusLabel,
    PaginatedResponse,
)


_ENTERPRISE_CREATE_EXAMPLE = {
    "business_short_name": "Spin Health",
    "business_legal_name": "Spin Health Co Pvt Ltd",
    "business_description": "We provide Top-Class fitness programs for kids",
    "business_email": "contact@spinhealth.com",
    "business_phone": "+1-555-0100",
    "website": "https://spinhealth.com",
    "banner_url": "https://cdn.example.com/banner.png",
    "status": "draft",
}


class EnterpriseCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"example": _ENTERPRISE_CREATE_EXAMPLE},
    )

    tenant_id: UUID | None = Field(
        None,
        description="Tenant identifier for multi-tenant support.",
    )
    business_short_name: str = Field(
        ...,
        description="Short display name for the business.",
        examples=["Spin Health"],
    )
    business_legal_name: str | None = Field(
        None,
        description=(
            "Registered legal business name. "
            "Defaults to business_short_name when omitted."
        ),
        examples=["Spin Health Co Pvt Ltd"],
    )
    business_description: str | None = Field(
        None,
        description="Optional description of the business.",
    )
    business_email: EmailStr = Field(
        ...,
        description="Primary contact email for the business.",
    )
    business_phone: str | None = None
    registered_address: str | None = None
    business_address: str | None = None
    communication_address: str | None = None
    website: str | None = Field(None, description="Public website URL.")
    logo_url: str | None = None
    banner_url: str | None = None
    status: EntityStatus = Field("draft", description="Enterprise lifecycle status.")
    suite_unit: str | None = Field(
        None,
        description="Suite or unit number for the business address.",
    )
    business_images: str | None = None
    registration_number: str | None = Field(
        None,
        description="Government or business registration number.",
    )
    business_category: str | None = Field(
        None,
        description="Business category or industry.",
        examples=["Fitness"],
    )
    website_url: str | None = Field(
        None,
        description="Deprecated alias for website.",
    )
    year_founded: int | None = Field(
        None,
        description="Year the business was founded.",
        examples=[2018],
    )
    primary_contact_name: str | None = None
    primary_contact_title: str | None = None
    secondary_email: EmailStr | None = None
    secondary_phone: str | None = None
    brand_color: str | None = Field(
        None,
        description="Brand color hex code.",
        examples=["#1A73E8"],
    )
    tagline: str | None = None
    base_currency: str | None = Field(
        None,
        min_length=3,
        max_length=3,
        description="Ask at onboarding: the currency the business works in. A bank account in it is needed to sell products.",
        examples=["INR"],
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_aliases(cls, data):
        if not isinstance(data, dict):
            return data

        normalized = dict(data)

        if "name" in normalized and "business_short_name" not in normalized:
            normalized["business_short_name"] = normalized.pop("name")

        if "description" in normalized and "business_description" not in normalized:
            normalized["business_description"] = normalized.pop("description")

        if normalized.get("website_url") and not normalized.get("website"):
            normalized["website"] = normalized["website_url"]

        if normalized.get("business_images") and not normalized.get("banner_url"):
            normalized["banner_url"] = normalized["business_images"]

        if "status" in normalized and isinstance(normalized["status"], bool):
            normalized["status"] = "active" if normalized["status"] else "inactive"

        return normalized

    @model_validator(mode="after")
    def apply_defaults(self):
        if not self.business_legal_name:
            self.business_legal_name = self.business_short_name
        if not self.website and self.website_url:
            self.website = self.website_url
        if not self.banner_url and self.business_images:
            self.banner_url = self.business_images
        return self


class EnterpriseUpdate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "business_category": "Fitness",
                "website": "https://spinhealth.com",
                "status": "active",
            }
        }
    )

    tenant_id: UUID | None = None
    business_short_name: str | None = None
    business_legal_name: str | None = None
    business_description: str | None = None
    business_email: EmailStr | None = None
    business_phone: str | None = None
    registered_address: str | None = None
    business_address: str | None = None
    communication_address: str | None = None
    website: str | None = None
    logo_url: str | None = None
    banner_url: str | None = None
    status: EntityStatus | None = None
    suite_unit: str | None = None
    business_images: str | None = None
    registration_number: str | None = None
    business_category: str | None = None
    website_url: str | None = None
    year_founded: int | None = None
    primary_contact_name: str | None = None
    primary_contact_title: str | None = None
    secondary_email: EmailStr | None = None
    secondary_phone: str | None = None
    brand_color: str | None = None
    tagline: str | None = None
    base_currency: str | None = Field(None, min_length=3, max_length=3, description="The currency the business works in, e.g. INR")

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_aliases(cls, data):
        if not isinstance(data, dict):
            return data
        normalized = dict(data)
        if normalized.get("website_url") and not normalized.get("website"):
            normalized["website"] = normalized["website_url"]
        if normalized.get("business_images") and not normalized.get("banner_url"):
            normalized["banner_url"] = normalized["business_images"]
        if "status" in normalized and isinstance(normalized["status"], bool):
            normalized["status"] = "active" if normalized["status"] else "inactive"
        return normalized


class EnterpriseResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID | None = None
    business_short_name: str
    business_legal_name: str
    business_description: str | None = None
    business_email: str
    business_phone: str | None = None
    registered_address: str | None = None
    business_address: str | None = None
    communication_address: str | None = None
    website: str | None = None
    logo_url: str | None = None
    banner_url: str | None = None
    status: EntityStatus
    suite_unit: str | None = None
    business_images: str | None = None
    registration_number: str | None = None
    business_category: str | None = None
    website_url: str | None = None
    year_founded: int | None = None
    primary_contact_name: str | None = None
    primary_contact_title: str | None = None
    secondary_email: str | None = None
    secondary_phone: str | None = None
    brand_color: str | None = None
    tagline: str | None = None
    base_currency: str | None = None
    created_at: datetime | None = None


class EnterpriseListItemResponse(EnterpriseResponse):
    category: str | None = Field(
        None,
        description="Business category (alias of business_category).",
    )
    status_label: EnterpriseStatusLabel = Field(
        ...,
        description="Display status: active, inactive, draft, or pending.",
    )
    members_count: int = Field(
        0,
        description="Computed member count (not yet tracked in database).",
    )
    revenue: float = Field(
        0,
        description="Computed revenue (not yet tracked in database).",
    )
    joined_date: date | None = Field(
        None,
        description="Date the enterprise joined, derived from created_at.",
    )
    rating: float = Field(
        0,
        description="Computed rating (not yet tracked in database).",
    )
    reviews_count: int = Field(0, description="Total number of reviews for this enterprise.")
    distance_miles: float | None = Field(
        None,
        description="Distance in miles to the nearest enterprise location (requires latitude/longitude).",
    )
    is_online: bool = Field(
        False,
        description="Whether the enterprise is currently open based on aggregated service hours.",
    )


class EnterpriseDetailResponse(EnterpriseResponse):
    category: str | None = Field(
        None,
        description="Business category (alias of business_category).",
    )
    status_label: EnterpriseStatusLabel = Field(
        ...,
        description="Display status: active, inactive, draft, or pending.",
    )
    members_count: int = Field(
        0,
        description="Computed member count (not yet tracked in database).",
    )
    revenue: float = Field(
        0,
        description="Computed revenue (not yet tracked in database).",
    )
    rating: float = Field(
        0,
        description="Computed rating (not yet tracked in database).",
    )
    reviews_count: int = Field(0, description="Total number of reviews for this enterprise.")
    distance_miles: float | None = Field(
        None,
        description="Distance in miles to the nearest enterprise location (requires latitude/longitude).",
    )
    is_online: bool = Field(
        False,
        description="Whether the enterprise is currently open based on aggregated service hours.",
    )
    business_hours: list[BusinessHoursEntry] = Field(
        default_factory=list,
        description="Aggregated weekly business hours derived from active service schedules.",
    )
    email_address: str | None = Field(
        None,
        description="Primary contact email (alias of business_email).",
    )


class EnterprisePaginatedResponse(PaginatedResponse[EnterpriseListItemResponse]):
    pass


# --- self-service setup (GET /enterprises/me, POST /enterprises/me/setup) ---------------------------------------------------------------

class EnterpriseSetupRequest(BaseModel):
    """What the tenant owner confirms on the one-time setup screen. The tenant is NEVER taken from here: it comes from the owner's session."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "business_short_name": "Tester Shop",
                "business_legal_name": "Tester Shop Pvt Ltd",
                "business_email": "owner@testershop.com",
                "base_currency": "INR",
            }
        },
    )

    business_short_name: str = Field(..., min_length=1, max_length=100, description="Short display name.")
    business_legal_name: str = Field(..., min_length=1, max_length=255, description="Registered legal name.")
    business_email: EmailStr = Field(..., description="Primary contact email. Must not belong to another Enterprise.")
    base_currency: str | None = Field(None, min_length=3, max_length=3, description="Optional now; can be set later. Must be an enabled currency.")
    business_phone: str | None = Field(None, max_length=30)
    business_category: str | None = Field(None, max_length=100)
    business_description: str | None = None
    website: str | None = None


class EnterpriseSetupPrefill(BaseModel):
    business_short_name: str | None = None
    business_legal_name: str | None = None
    business_email: str | None = None
    primary_contact_name: str | None = None


class EnterpriseSetupTenant(BaseModel):
    id: UUID
    name: str | None = None
    status: str | None = Field(None, description="The tenant's status as Auth reports it.")


class EnterpriseSetupState(BaseModel):
    """Where the signed-in owner's business stands.

    state: ready (exactly one Enterprise: use `enterprise`) | setup_required (show the setup screen) |
    awaiting_form_assignment (the platform has not chosen this business's setup form yet) |
    tenant_not_active (Auth has not approved/activated the tenant: nothing to set up yet) | multiple (several Enterprises: `enterprises` lists them,
    the API never picks one) | deactivated (the business's only Enterprise was deactivated: contact support).
    """

    state: str
    form_type: Literal["basic", "form"] | None = Field(None, description="While setup_required: basic = POST /enterprises/me/setup still works; "
                                                                        "form = use GET and POST /enterprises/me/setup-form")
    setup_allowed: bool = Field(False, description="True only when state is setup_required and the caller is the tenant owner.")
    reason: str | None = Field(None, description="A short code explaining why setup is not allowed, when it is not.")
    tenant: EnterpriseSetupTenant | None = None
    enterprise: EnterpriseResponse | None = None
    enterprises: list[EnterpriseResponse] = Field(default_factory=list)
    prefill: EnterpriseSetupPrefill | None = None


class EnterpriseSetupResult(BaseModel):
    created: bool = Field(..., description="False when the business already had its Enterprise (returned unchanged; nothing in the request was applied).")
    enterprise: EnterpriseResponse


class EligibleProvider(BaseModel):
    user_id: UUID = Field(description="Send this as the Service's provider_user_id")
    name: str | None = None
    eligibility: Literal["individual_provider", "team_member"]


class EligibleProvidersResponse(BaseModel):
    enterprise_id: UUID
    tenant_id: UUID
    business_type: Literal["individual_provider", "organisation"]
    providers: list[EligibleProvider]
    ineligible_reason: Literal["PROVIDER_SUSPENDED", "PROVIDER_NOT_APPROVED", "ENTERPRISE_INACTIVE"] | None = None
    team_members_checked: bool = Field(True, description="False: the member list could not be read, so only the individual provider is listed")
