"""Request and response contracts of the configurable Enterprise setup forms (docs/enterprise-forms.md)."""
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.training_form_config_schema import FormSectionInput

VALUES_DOC = ("{field key: value}. Keys are the `key` of each field in `definition`. Text, dropdown and radio: a string. number: a number. checkbox and tags: a list. "
              "date: YYYY-MM-DD. toggle: true/false. reference_url: {url, label?}. Files and images: a list of {url, name, size, content_type}.")


class FormConfigurationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {"name": "Clinic onboarding", "scope": "selective"}})

    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = None
    scope: Literal["global", "selective"] = Field("selective", description="global: can be the default form. selective: a specialized one.")
    sections: list[FormSectionInput] | None = Field(None, description="Leave out to start from every built-in field, all switched on (only the three mandatory ones required), then use the builder routes.")


class FormConfigurationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = None
    sections: list[FormSectionInput] | None = Field(None, description="Replaces the draft's sections. On a published form this starts a new draft.")


class FormVersion(BaseModel):
    id: UUID
    configuration_id: UUID
    version: int
    status: Literal["draft", "published"]
    sections: list[dict[str, Any]]
    created_by: str | None = None
    created_at: datetime | None = None
    published_at: datetime | None = None


class FormConfigurationSummary(BaseModel):
    id: UUID
    name: str
    description: str | None = None
    scope: str
    is_default: bool = Field(..., description="The form `default` means when assigning")
    status: Literal["draft", "published", "retired"]
    is_active: bool = Field(..., description="Only an active published form can be newly assigned")
    current_version: int
    published_version_number: int | None = None
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    published_at: datetime | None = None


class FormConfigurationDetail(FormConfigurationSummary):
    draft_version: FormVersion | None = None
    published_version: FormVersion | None = None
    etag: str | None = Field(None, description="Send as If-Match to refuse a change over someone else's")


class FormAuditEntry(BaseModel):
    id: UUID
    version_id: UUID | None = None
    actor_id: str | None = None
    action: str
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    created_at: datetime


class AssignedForm(BaseModel):
    configuration_id: UUID
    version_id: UUID = Field(..., description="The version this business uses, also after the form is changed, deactivated or retired")
    version: int
    name: str
    status: str
    is_active: bool


class AssignFormRequest(BaseModel):
    """Choose ONE of `form` or `configuration_id`."""

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [{"form": "default", "business_name": "Calm Clinic"}, {"configuration_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6"}]})

    form: Literal["default", "basic"] | None = Field(None, description="default = the active global form. basic = the built-in four fields (setup as it was before).")
    configuration_id: UUID | None = Field(None, description="A specialized form (active and published)")
    use_latest_version: bool = Field(False, description="Only when the business already has this form: move it to the latest published version.")
    business_name: str | None = Field(None, max_length=255, description="Shown in the pending list. Optional.")
    contact_email: str | None = Field(None, max_length=255)

    @model_validator(mode="after")
    def one_choice(self):
        if (self.form is None) == (self.configuration_id is None):
            raise ValueError("Send either form or configuration_id")
        return self


class RegisterBasicRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_ids: list[UUID] = Field(..., min_length=1, max_length=500)


class SkippedTenant(BaseModel):
    tenant_id: UUID
    reason: Literal["SETUP_ALREADY_COMPLETED", "ALREADY_ASSIGNED", "ENTERPRISE_ALREADY_EXISTS"]


class RegisterBasicResult(BaseModel):
    registered: list[UUID]
    skipped: list[SkippedTenant]


class HistoryEntry(BaseModel):
    action: Literal["assigned", "reassigned", "setup", "edited"]
    actor_id: str | None = None
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    created_at: datetime


class Assignment(BaseModel):
    tenant_id: UUID
    status: Literal["awaiting_assignment", "assigned", "completed"]
    form_type: Literal["basic", "form"] | None = Field(None, description="null while awaiting assignment")
    form: AssignedForm | None = None
    enterprise_id: UUID | None = None
    business_name: str | None = None
    contact_email: str | None = None
    requested_at: datetime | None = Field(None, description="When the business first opened setup and was told to wait")
    assigned_by: str | None = None
    assigned_at: datetime | None = None
    completed_at: datetime | None = None


class AssignmentDetail(Assignment):
    history: list[HistoryEntry] = Field(default_factory=list)


class AssignmentPage(BaseModel):
    items: list[Assignment]
    total: int
    page: int
    page_size: int


class SetupForm(BaseModel):
    state: str = Field(..., description="The same words as GET /enterprises/me")
    setup_allowed: bool
    reason: str | None = None
    enterprise_id: UUID | None = Field(None, description="When state is ready: use GET /enterprises/{id}/form-details")
    form: AssignedForm | None = Field(None, description="null = the basic built-in form")
    definition: dict[str, Any] | None = Field(None, description="sections[].fields[] with key, label, type, renderer, required, placeholder, help_text, validation, options, visibility. Only while setup_required.")
    prefill: dict[str, Any] = Field(default_factory=dict)


class SetupSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {"version_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "values": {
        "business_short_name": "Tester Shop", "business_legal_name": "Tester Shop Pvt Ltd", "business_email": "owner@testershop.com", "licence_number": "KA-1234"}}})

    version_id: UUID | None = Field(None, description="`form.version_id` from GET .../setup-form (null for the basic form). 409 FORM_VERSION_MISMATCH if it changed.")
    values: dict[str, Any] = Field(..., description=VALUES_DOC)


class FormDetails(BaseModel):
    enterprise_id: UUID
    tenant_id: UUID | None = None
    form: AssignedForm | None = Field(None, description="null = an Enterprise set up without an assigned form: the built-in fields")
    definition: dict[str, Any]
    values: dict[str, Any]
    updated_at: datetime | None = None


class FormDetailsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {"values": {"business_phone": "+91 98450 00000", "tagline": None}}})

    version_id: UUID | None = Field(None, description="Optional check: 409 FORM_VERSION_MISMATCH if the details use another version")
    values: dict[str, Any] = Field(..., min_length=1, description="Only the fields to change; null clears one. " + VALUES_DOC)
