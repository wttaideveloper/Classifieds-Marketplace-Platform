from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

EventType = Literal["screen_view", "tap", "feature_used", "search", "error"]


class UsageEventIn(BaseModel):
    event_type: EventType
    screen: str | None = Field(None, max_length=120, description="The app's own screen name, e.g. bookings/list")
    target: str | None = Field(None, max_length=120, description="What was tapped or used, e.g. book_button. Never text the person typed")
    properties: dict | None = Field(None, description="Up to 10 short values (text up to 100 characters, numbers, true/false). Keys that look personal (email, phone, name, password, token ...) are dropped")
    occurred_at: datetime | None = Field(None, description="When it happened on the device, UTC. Empty = now. Outside +-24 hours of the server's clock it is replaced by now")

    @field_validator("screen", "target", mode="before")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) and value.strip() else None


class UsageBatch(BaseModel):
    session_id: str = Field(..., min_length=8, max_length=64, description="Random per app launch. Not the user id")
    platform: Literal["web", "android", "ios"] | None = None
    app_version: str | None = Field(None, max_length=30)
    events: list[UsageEventIn] = Field(..., min_length=1, max_length=50)


class UsageAccepted(BaseModel):
    accepted: int
    dropped: int = Field(description="Events not stored: collection is off, or the person has opted out")
    enabled: bool


class ConsentBody(BaseModel):
    allowed: bool


class ConsentOut(BaseModel):
    allowed: bool
    collection_enabled: bool = Field(description="false = the platform has switched usage collection off")


class ErasedOut(BaseModel):
    deleted: int


class PurgedOut(BaseModel):
    deleted: int
    older_than_days: int


class CountItem(BaseModel):
    name: str | None
    events: int
    users: int


class DayItem(BaseModel):
    date: str
    events: int
    users: int


class UsageSummary(BaseModel):
    days: int
    events: int
    users: int
    sessions: int
    errors: int
    screens_per_session: float | None
    top_screens: list[CountItem]
    top_features: list[CountItem]
    platforms: list[CountItem]
    per_day: list[DayItem]


class Transition(BaseModel):
    from_screen: str
    to_screen: str
    count: int


class Navigation(BaseModel):
    days: int
    sessions: int
    transitions: list[Transition]
    entry_screens: list[CountItem]
    exit_screens: list[CountItem]
