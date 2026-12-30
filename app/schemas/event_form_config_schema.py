from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_serializer


class FieldConfigurableFlags(BaseModel):
    label: bool = True
    section: bool = True
    position: bool = True
    required: bool = True
    renderer: bool = True
    placeholder: bool = True
    help_text: bool = True
    validation: bool = True
    composite_config: bool = True


class FieldOption(BaseModel):
    value: str
    label: str
    position: int = 1


class FieldValidation(BaseModel):
    # the form builder has more rules than these (decimals, format, allowed_types, not_in_past ...): saving a whole form must keep them
    model_config = ConfigDict(extra="allow")

    min_length: int | None = None
    max_length: int | None = None
    min: float | None = None
    max: float | None = None
    pattern: str | None = None

    @model_serializer(mode="wrap")
    def only_rules_that_are_set(self, handler):
        return {k: v for k, v in handler(self).items() if v is not None}


class CompositeSubfieldDefinition(BaseModel):
    key: str
    label: str
    required_by_default: bool = False


class CompositeFieldConfig(BaseModel):
    """Configure which sub-fields/features are available for composite Event core fields."""

    enabled_fields: list[str] = Field(default_factory=list)
    required_fields: list[str] = Field(default_factory=list)


class FieldRegistryEntry(BaseModel):
    key: str
    display_name: str
    value_type: str
    allowed_renderers: list[str]
    default_renderer: str
    required_by_domain: bool
    removable: bool
    hideable: bool
    configurable: FieldConfigurableFlags
    supports_composite_config: bool = False
    composite_subfields: list[CompositeSubfieldDefinition] = Field(default_factory=list)
    default_composite_config: CompositeFieldConfig | None = None
    options: list[FieldOption] | None = Field(
        None, description="Static value/label options for this field, when value_source is a fixed list (e.g. currency, time_zone, duration_type, delivery_mode)."
    )
    value_source: str | None = Field(
        None,
        description="Where this field's valid values come from: 'static' (see options), 'event_categories', "
        "'enterprise_locations', or 'event_types' (see source_endpoint). Null when the field has no "
        "constrained value set (free text).",
    )
    source_endpoint: str | None = Field(
        None, description="For non-static value_source fields, the authoritative endpoint to fetch live options from."
    )
    depends_on: str | None = Field(
        None, description="Key of another core field this one's options depend on, e.g. subcategory depends_on category."
    )


class FormFieldInput(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str | None = None
    source: str = Field(..., description="core|custom")
    core_key: str | None = None
    stable_key: str | None = None
    label: str
    renderer: str
    value_type: str | None = None
    required: bool = False
    is_enabled: bool = True
    position: int = 1
    placeholder: str | None = None
    help_text: str | None = None
    options: list[FieldOption | dict] = Field(default_factory=list)
    validation: FieldValidation | dict = Field(default_factory=dict)
    composite_config: CompositeFieldConfig | dict | None = Field(
        None,
        description="Sub-field configuration for composite renderers (ticket_types, sessions, venue, etc.)",
    )


class FormSectionInput(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str | None = None
    stable_key: str
    label: str
    description: str | None = None
    position: int = 1
    is_enabled: bool = True
    fields: list[FormFieldInput] = Field(default_factory=list)


class FormFieldResponse(BaseModel):
    id: str
    source: str
    core_key: str | None = None
    stable_key: str | None = None
    label: str
    renderer: str
    value_type: str
    required: bool
    is_enabled: bool
    position: int
    placeholder: str | None = None
    help_text: str | None = None
    options: list[dict] = Field(default_factory=list)
    validation: dict = Field(default_factory=dict)
    composite_config: CompositeFieldConfig | None = None


class FormSectionResponse(BaseModel):
    id: str
    stable_key: str
    label: str
    description: str | None = None
    position: int
    is_enabled: bool = True
    fields: list[FormFieldResponse] = Field(default_factory=list)


class ConfigurationVersionResponse(BaseModel):
    id: UUID
    configuration_id: UUID
    version: int
    status: str
    sections: list[FormSectionResponse]
    created_by: str | None = None
    created_at: datetime | None = None
    published_at: datetime | None = None


class EventFormConfigurationCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    description: str | None = None
    scope: str = Field("global", description="global|selective")
    sections: list[FormSectionInput] = Field(default_factory=list)


class EventFormConfigurationUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    sections: list[FormSectionInput] | None = None


class EventFormConfigurationSummary(BaseModel):
    id: UUID
    name: str
    description: str | None = None
    scope: str
    status: str
    is_active: bool
    current_version: int
    created_by: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    published_at: datetime | None = None


class EventFormConfigurationDetail(EventFormConfigurationSummary):
    draft_version: ConfigurationVersionResponse | None = None
    published_version: ConfigurationVersionResponse | None = None


class EventFormConfigurationCreateResponse(EventFormConfigurationSummary):
    draft_version: ConfigurationVersionResponse


class PublishConfigurationResponse(BaseModel):
    configuration_id: UUID
    version_id: UUID
    version: int
    status: str
    published_at: datetime


class ActivationResponse(BaseModel):
    id: UUID
    is_active: bool
    status: str


class AssignmentItem(BaseModel):
    tenant_id: UUID
    enterprise_id: UUID | None = None


class AssignmentPutRequest(BaseModel):
    tenant_ids: list[UUID] | None = Field(None, description="Canonical tenant UUIDs")
    tenant_slugs: list[str] | None = Field(
        None,
        description="Tenant slugs (e.g. tester-shop) — resolved server-side to tenant UUIDs",
    )
    enterprise_ids: list[UUID] | None = None
    assignments: list[AssignmentItem] | None = None


class AssignmentResponse(BaseModel):
    configuration_id: UUID
    assignments: list[AssignmentItem]


class ActiveFormConfigurationResponse(BaseModel):
    configuration_id: UUID
    version_id: UUID
    name: str
    scope: str
    version: int
    sections: list[FormSectionResponse]
    configuration_version: str | None = Field(None, description="Version header for caching — format: {config_id}:{version}")


class EventFormAuditEntry(BaseModel):
    id: UUID
    configuration_id: UUID | None = None
    version_id: UUID | None = None
    actor_id: str | None = None
    action: str
    before: dict | None = None
    after: dict | None = None
    created_at: datetime


class EventCustomValueInput(BaseModel):
    field_id: str = Field(..., description="Custom field instance ID from form configuration")
    value: str | int | float | bool | list | dict | None = None


class EventCustomValueResponse(BaseModel):
    field_id: str
    value: str | int | float | bool | list | dict | None = None
