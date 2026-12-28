"""Merchant calendar sync (Google / Outlook) and customer calendar invitations: request and response shapes."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

CalendarProviderKey = Literal["google", "microsoft"]


class CalendarProviderAvailability(BaseModel):
    provider: CalendarProviderKey
    label: str
    available: bool = Field(..., description="false until the platform team adds the provider's app credentials on the server")


class CalendarSyncStatus(BaseModel):
    connected: bool
    provider: str | None = Field(None, description="google, microsoft, or caldav for a calendar the business added itself")
    provider_label: str | None = None
    integration_id: str | None = Field(None, description="The saved integration, when the connected calendar is one the business added")
    status: Literal["connected", "reconnect_needed", "not_connected"]
    account_email: str | None = None
    account_name: str | None = None
    calendar_id: str | None = Field(None, description="The chosen calendar; null = the account's primary calendar")
    calendar_name: str | None = None
    last_error: str | None = None
    connected_at: datetime | None = None
    customer_invitations: bool = Field(..., description="Whether customers get calendar invitations by e-mail")
    providers: list[CalendarProviderAvailability]
    synced: int = 0
    failed: int = Field(0, description="Entries that could not be written (retried automatically; see GET /calendar-sync/items?status=failed)")
    missing_externally: int = Field(0, description="Entries deleted in the external calendar (flagged; recreate with POST /calendar-sync/items/{id}/retry)")


class CalendarConnectResponse(BaseModel):
    provider: CalendarProviderKey
    authorization_url: str = Field(..., description="Open it in the browser: the provider asks the admin to sign in and allow access")
    expires_in_seconds: int


class CalendarChoice(BaseModel):
    id: str
    name: str | None = None
    primary: bool
    selected: bool


class CalendarSyncSettingsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calendar_id: str | None = Field(None, description="A calendar from GET /calendar-sync/calendars; null = the account's primary calendar")
    customer_invitations: bool | None = Field(None, description="Send customers calendar invitations by e-mail; null = the platform default")


class CalendarSyncItemOut(BaseModel):
    id: str
    resource_type: Literal["service_booking", "service_slot", "event", "event_session", "training_session", "training_lesson"]
    resource_id: str
    scope: str | None = None
    title: str | None = None
    starts_at: datetime | None = None
    provider: str | None = None
    external_id: str | None = Field(None, description="The event id in Google / Outlook")
    status: Literal["pending", "synced", "failed", "removed", "missing_externally"]
    attempts: int = 0
    last_error: str | None = None
    synced_at: datetime | None = None
    updated_at: datetime | None = None


class CalendarSyncItemList(BaseModel):
    items: list[CalendarSyncItemOut]
    total: int
    page: int
    page_size: int


class CalendarSyncRetryResult(BaseModel):
    item: CalendarSyncItemOut
    result: dict


class CalendarResyncResult(BaseModel):
    created: int = 0
    updated: int = 0
    removed: int = 0
    failed: int = 0
    skipped: int = 0


class CalendarInviteOut(BaseModel):
    id: str
    recipient_email: str
    method: Literal["REQUEST", "CANCEL"]
    sequence: int
    resource_type: str
    resource_id: str
    scope: str | None = None
    status: Literal["pending", "sent", "failed"]
    attempts: int = 0
    last_error: str | None = None
    sent_at: datetime | None = None
    created_at: datetime


class CalendarInviteList(BaseModel):
    items: list[CalendarInviteOut]
    total: int
    page: int
    page_size: int


class CalendarPlatformOverview(BaseModel):
    connections: int
    reconnect_needed: int
    failed_items: int
    businesses: list[dict]
