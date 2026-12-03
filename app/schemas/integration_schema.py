"""GET /api/v1/integrations/readiness: platform setup of the calendar and meeting integrations."""
from typing import Literal

from pydantic import BaseModel, Field


class IntegrationItem(BaseModel):
    key: Literal["google_calendar", "outlook_calendar", "zoom", "google_meet", "teams"]
    label: str
    feature: Literal["calendar", "meeting"]
    provider: str = Field(..., description="The provider key used in the connect endpoints: google | microsoft | zoom | google_meet | teams")
    configured: bool = Field(..., description="The platform's OAuth client id and secret are present (not a proof that the provider console is right)")
    credential_source: Literal["own", "meeting_app", "none"] = Field(..., description="own = this integration's own app; meeting_app = a calendar sharing the meeting app; none")
    platform_enabled: bool | None = Field(None, description="Meetings: the Super Admin switch. null for calendars (no switch)")
    can_connect: bool = Field(..., description="What the Enterprise Admin screen can do now: configured (and, for meetings, switched on)")
    missing_settings: list[str] = Field(default_factory=list, description="Names of the server settings to add. Never their values")
    redirect_uri: str = Field(..., description="Register EXACTLY this address in the provider's console as an authorised redirect URI")
    redirect_base_source: str = Field(..., description="Which setting the address base came from; `request` = guessed, so not pinned")
    scopes: list[str]
    connections: int = Field(0, description="Businesses connected")
    warnings: list[str] = Field(default_factory=list)


class IntegrationShared(BaseModel):
    token_encryption_key: Literal["dedicated", "derived_from_SECRET_KEY"]
    frontend_url: str
    frontend_url_is_local: bool
    invitation_sender: str | None = None
    smtp_configured: bool
    smtp_host: str
    missing_tables: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class IntegrationReadiness(BaseModel):
    items: list[IntegrationItem]
    shared: IntegrationShared
    note: str
