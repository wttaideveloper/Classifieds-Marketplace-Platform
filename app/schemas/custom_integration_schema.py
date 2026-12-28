"""Integrations a business adds itself: request and response shapes. See docs/custom-calendar-integrations.md."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CustomIntegrationCreate(_Body):
    type: str = Field(..., description="From GET /integrations/provider-types, e.g. caldav")
    name: str
    preset: str | None = Field(None, description="icloud | other (default)")
    config: dict = Field(default_factory=dict, description="server_url (preset icloud fills it) and username")
    secrets: dict = Field(default_factory=dict, description="password. Write only: never returned")


class CustomIntegrationUpdate(_Body):
    name: str | None = None
    config: dict | None = Field(None, description="Changing server_url or username also needs secrets.password")
    secrets: dict | None = None
    enabled: bool | None = None


class CustomIntegrationTest(_Body):
    secrets: dict | None = Field(None, description="Test another password without saving it; omit to test the saved one")


class CustomIntegrationConnect(_Body):
    secrets: dict | None = Field(None, description="Needed after a disconnect (the saved password was wiped)")
    replace_current: bool = Field(False, description="true: switch from the calendar that is connected now to this one")


class ProviderTypeSwitch(_Body):
    enabled: bool


class ProviderType(BaseModel):
    type: str
    kind: Literal["calendar", "meeting"]
    label: str
    connect: Literal["credentials", "oauth"]
    enabled: bool
    presets: list[dict]
    fields: list[dict]
    capabilities: dict


class ProviderTypeList(BaseModel):
    items: list[ProviderType]


class ProviderTypeState(BaseModel):
    type: str
    enabled: bool


class CustomIntegration(BaseModel):
    integration_id: str
    type: str
    kind: str
    provider: str = Field(..., description="The value used on the calendar connection and sync items")
    name: str
    preset: str | None = None
    status: Literal["connected", "reconnect_needed", "not_connected"]
    enabled: bool
    type_enabled: bool
    secret_set: bool
    config: dict
    account_email: str | None = None
    account_name: str | None = None
    calendar_id: str | None = None
    calendar_name: str | None = None
    connected_at: datetime | None = None
    last_tested_at: datetime | None = None
    last_error: str | None = None


class CustomIntegrationList(BaseModel):
    items: list[CustomIntegration]


class CustomIntegrationTestResult(BaseModel):
    ok: bool
    code: str | None = None
    message: str
    retryable: bool
    calendars_found: int = 0
    tested_at: datetime
    diagnostics: dict | None = Field(None, description="Only when the test failed: password_source (saved | request), username_is_email, password_is_app_specific_format "
                                                       "(iCloud), and, when a server answered, step (sign_in | find_calendar_home | list_calendars), host, http_status")


class CustomIntegrationDeleted(BaseModel):
    integration_id: str
    deleted: bool


class CustomIntegrationActivity(BaseModel):
    action: str
    actor_id: str | None = None
    details: dict
    created_at: datetime


class CustomIntegrationActivityList(BaseModel):
    items: list[CustomIntegrationActivity]
    total: int
