"""Request and response shapes of the individual onboarding form builder and of the form an applicant fills in."""
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field


class FieldOptionIn(BaseModel):
    value: str
    label: str | None = None
    position: int | None = None


class FieldValidationIn(BaseModel):
    """text / textarea / rich_text / url: min_length, max_length, pattern. number: min, max. checkbox, multiselect, tags, image, file, video:
    min / max are how many items. tags: min_length / max_length are per tag."""
    model_config = ConfigDict(extra="forbid")
    min_length: int | None = Field(None, ge=0)
    max_length: int | None = Field(None, ge=1)
    min: float | None = None
    max: float | None = None
    pattern: str | None = Field(None, max_length=200)


class FieldIn(BaseModel):
    id: str | None = Field(None, description="Send the id back on updates; it stays the same across versions")
    source: Literal["core", "custom"]
    core_key: str | None = Field(None, description="Built-in provider field. See GET /onboarding-forms/core-fields")
    stable_key: str | None = Field(None, description="Custom field: the name its value is stored under (made from the label when left out)")
    label: str | None = Field(None, max_length=255)
    renderer: str | None = Field(None, description="One of GET /onboarding-forms/field-types")
    value_type: str | None = Field(None, description="Ignored: the server derives it from the renderer")
    required: bool = False
    is_enabled: bool = True
    position: int | None = Field(None, validation_alias=AliasChoices("position", "order"))
    placeholder: str | None = Field(None, max_length=255)
    help_text: str | None = Field(None, max_length=1000)
    options: list[FieldOptionIn | str] = Field(default_factory=list)
    validation: FieldValidationIn | None = None
    composite_config: dict[str, Any] | None = Field(None, description="{frontend_settings: {visibility, upload, input_mode, content_visibility, tooltip, step}}")


class SectionIn(BaseModel):
    id: str | None = None
    stable_key: str | None = None
    label: str = Field(..., min_length=1, max_length=255, validation_alias=AliasChoices("label", "title"))
    description: str | None = None
    position: int | None = Field(None, validation_alias=AliasChoices("position", "order"))
    is_enabled: bool = True
    fields: list[FieldIn] = Field(default_factory=list)


class AssignmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profession_codes: list[str] = Field(default_factory=list, description="Codes from GET /physicians/professions")
    specialty_codes: list[str] = Field(default_factory=list)
    domain_codes: list[str] = Field(default_factory=list)
    pillar_codes: list[str] = Field(default_factory=list)
    country_codes: list[str] = Field(default_factory=list, description="ISO 3166-1 alpha-2; empty = every country")


class IndividualFormWrite(BaseModel):
    """Create or update an individual onboarding form. On update, `sections` and `assignment` left out are kept as they are."""
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = None
    registration_type: Literal["individual"]
    entity_type: Literal["enterprise", "individual"] = "enterprise"
    enterprise_type: str | None = Field(None, max_length=100)
    scope: Literal["global", "selective"] | None = None
    status: Literal["draft", "in_review", "published"] = "draft"
    assignment: AssignmentIn | None = None
    sections: list[SectionIn] | None = Field(None, max_length=30)


class VersionResponse(BaseModel):
    id: UUID
    configuration_id: UUID
    version: int
    status: str = Field(..., description="draft | in_review | published | superseded")
    sections: list[dict]
    created_by: str | None = None
    created_at: datetime | None = None
    published_at: datetime | None = None


class IndividualFormDetail(BaseModel):
    id: UUID
    name: str
    description: str | None = None
    entity_type: str
    enterprise_type: str | None = None
    registration_type: Literal["individual"]
    scope: Literal["global", "selective"]
    status: str = Field(..., description="draft | in_review | published | retired | archived")
    lifecycle: str = Field(..., description="draft | in_review | active | inactive | retired | archived")
    is_active: bool
    current_version: int = Field(..., description="The latest published version; 0 before the first publish")
    has_unpublished_changes: bool
    available_actions: list[str]
    assignment: dict | None = None
    sections: list[dict] = Field(default_factory=list, description="The draft being edited, or the published sections when there is no draft")
    draft_version: VersionResponse | None = None
    published_version: VersionResponse | None = None
    created_by: str | None = None
    created_at: datetime
    updated_at: datetime
    published_at: datetime | None = None


class AssignmentResponse(BaseModel):
    configuration_id: UUID
    scope: str
    assignment: dict


class FormAuditEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    configuration_id: UUID
    version_id: UUID | None = None
    actor_id: str | None = None
    action: str
    before: dict | None = None
    after: dict | None = None
    created_at: datetime


class RuntimeFormResponse(BaseModel):
    """The form to draw. `source` is "default" (and configuration_id / version_id are null) when nothing is published for the applicant."""
    source: Literal["published", "default"]
    configuration_id: UUID | None = None
    version_id: UUID | None = None
    form_configuration_version_id: UUID | None = None
    version: int = 0
    name: str
    scope: str | None = None
    profession: str | None = None
    country: str | None = None
    sections: list[dict]
    platform_required: list[str] = Field(default_factory=list, description="core_keys the profession and country rules require whatever the form says")


class CustomValueIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field_id: str | None = None
    stable_key: str | None = None
    value: bool | int | float | str | list[str] | None = None


class CustomValueOut(BaseModel):
    field_id: str | None = None
    stable_key: str
    value: Any = None
