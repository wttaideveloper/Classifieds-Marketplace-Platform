from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

EventKey = Field(..., pattern="^[a-z][a-z0-9_]{1,39}$", description="Lower case letters, digits and underscores, e.g. appointment_completed")


class RuleBody(BaseModel):
    label: str = Field(..., min_length=3, max_length=120)
    points: int = Field(..., ge=0, le=10000, description="0 earns nothing (same as switching it off)")
    daily_limit: int | None = Field(None, ge=1, le=1000, description="Most awards one person gets for it per day; empty = no limit")
    active: bool = True


class RuleOut(BaseModel):
    event_key: str
    label: str
    points: int
    daily_limit: int | None = None
    active: bool
    custom: bool = Field(description="false = the built-in default is in force")


class BadgeBody(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    description: str | None = Field(None, max_length=255)
    metric: Literal["count", "points"] = Field("count", description="count = how many times event_key was awarded; points = total points")
    event_key: str | None = Field(None, max_length=40)
    threshold: int = Field(..., ge=1, le=1000000)
    active: bool = True


class BadgeOut(BaseModel):
    model_config = ConfigDict(extra="allow")

    code: str
    name: str
    description: str | None = None
    metric: str
    event_key: str | None = None
    threshold: int
    active: bool
    custom: bool = False
    earned: bool | None = None
    awarded_at: datetime | None = None


class SettingsBody(BaseModel):
    show_on_leaderboard: bool


class EventBody(BaseModel):
    user_id: UUID
    event_key: str = Field(..., max_length=40)
    source_id: str | None = Field(None, max_length=64, description="What earned it. Reporting the same source twice counts once. Empty = always counts")
    display_name: str | None = Field(None, max_length=120)


class MyGamification(BaseModel):
    enabled: bool
    total_points: int
    level: int
    points_into_level: int
    points_to_next_level: int
    show_on_leaderboard: bool
    rank: int | None = Field(None, description="Among people on the leaderboard; null when I have opted out or have no points")
    badges: list[BadgeOut]
    next_badges: list[BadgeOut] = Field(description="Badges still to earn")


class PointEntry(BaseModel):
    event_key: str
    label: str
    points: int
    source_id: str
    created_at: datetime


class PointsPage(BaseModel):
    items: list[PointEntry]
    total: int
    page: int
    page_size: int


class LeaderboardEntry(BaseModel):
    rank: int
    display_name: str
    points: int
    is_me: bool


class Leaderboard(BaseModel):
    period: str
    entries: list[LeaderboardEntry]


class EventResult(BaseModel):
    awarded: bool
    result: dict | None = Field(None, description="What was awarded; null when nothing was (already counted, rule inactive, daily limit)")
