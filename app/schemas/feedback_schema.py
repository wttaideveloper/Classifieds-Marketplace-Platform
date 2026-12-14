from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Kind = Literal["feedback", "suggestion", "defect"]
Severity = Literal["low", "medium", "high", "critical"]
Status = Literal["new", "triaged", "in_progress", "resolved", "closed", "wont_fix", "duplicate"]


class FeedbackCreate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "kind": "defect", "title": "Cannot reschedule an appointment", "description": "Tapping Reschedule does nothing.", "category": "bookings",
        "severity": "high", "steps_to_reproduce": "Open a confirmed booking, tap Reschedule", "expected_result": "A list of new times", "actual_result": "Nothing happens",
        "context": {"platform": "android", "app_version": "2.4.1", "device": "Pixel 8"}, "related_type": "service_booking", "related_id": "SB-1A2B3C4D5E"}})

    kind: Kind
    title: str = Field(..., min_length=3, max_length=200)
    description: str = Field(..., min_length=5, max_length=5000)
    category: str | None = Field(None, max_length=60, description="The part of the platform, e.g. bookings, payments, chat")
    severity: Severity | None = Field(None, description="Defects only. Omitted = medium")
    rating: int | None = Field(None, ge=1, le=5, description="Feedback only: 1 to 5")
    steps_to_reproduce: str | None = Field(None, max_length=3000, description="Defects")
    expected_result: str | None = Field(None, max_length=1000, description="Defects")
    actual_result: str | None = Field(None, max_length=1000, description="Defects")
    context: dict | None = Field(None, description="Where it happened: platform, app_version, device, browser, page_url, locale. At most 20 keys")
    attachments: list[str] | None = Field(None, max_length=5, description="Screenshots or files uploaded with POST /uploads: their urls")
    related_type: str | None = Field(None, max_length=40)
    related_id: str | None = Field(None, max_length=64)

    @field_validator("title", "description", "category", "steps_to_reproduce", "expected_result", "actual_result", mode="before")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("context")
    @classmethod
    def _small(cls, value):
        if value is not None and (len(value) > 20 or len(str(value)) > 4000):
            raise ValueError("context is too big: at most 20 short entries")
        return value

    @field_validator("attachments")
    @classmethod
    def _links(cls, value):
        for url in value or []:
            if not isinstance(url, str) or not url.startswith(("/", "https://", "http://")) or len(url) > 500:
                raise ValueError("attachments must be the urls of uploaded files")
        return value

    @model_validator(mode="after")
    def _kind_fields(self):
        if self.kind != "defect" and self.severity:
            raise ValueError("severity is only for defects")
        if self.kind != "feedback" and self.rating is not None:
            raise ValueError("rating is only for feedback")
        return self


class CommentBody(BaseModel):
    message: str = Field(..., min_length=1, max_length=3000)
    internal: bool = Field(False, description="Team only: a note the person who reported it never sees. A reply to them is internal=false")

    @field_validator("message", mode="before")
    @classmethod
    def _strip(cls, value):
        return value.strip() if isinstance(value, str) else value


class FeedbackUpdate(BaseModel):
    status: Status | None = None
    severity: Severity | None = None
    assignee: str | None = Field(None, max_length=255, description="Who on the team has it. Empty text clears it")
    category: str | None = Field(None, max_length=60)
    duplicate_of: UUID | None = Field(None, description="Needed with status duplicate: the item this repeats")
    note: str | None = Field(None, max_length=3000, description="Why: kept in the history as an internal note")
    reply: str | None = Field(None, max_length=3000, description="Sent to the person who reported it, with the change")


class FeedbackEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    action: str
    actor_role: str | None = None
    actor_name: str | None = None
    from_value: str | None = None
    to_value: str | None = None
    message: str | None = None
    visible_to_submitter: bool
    created_at: datetime


class FeedbackOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    reference: str
    kind: str
    title: str
    description: str
    category: str | None = None
    severity: str | None = None
    rating: int | None = None
    status: str
    steps_to_reproduce: str | None = None
    expected_result: str | None = None
    actual_result: str | None = None
    context: dict | None = None
    attachments: list[str] = Field(default_factory=list)
    related_type: str | None = None
    related_id: str | None = None
    submitted_by: UUID
    submitter_name: str | None = None
    submitter_email: str | None = None
    submitter_role: str | None = None
    tenant_id: UUID | None = None
    assignee: str | None = Field(None, description="Team only; not shown to the person who reported it")
    duplicate_of: UUID | None = None
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None = None
    last_reply: str | None = Field(None, description="The team's latest reply to the person who reported it")
    history: list[FeedbackEventOut] = Field(default_factory=list, description="Only on one item. The person who reported it sees only what is visible to them")


class FeedbackPage(BaseModel):
    items: list[FeedbackOut]
    total: int
    page: int
    page_size: int


class FeedbackSummary(BaseModel):
    total: int
    open: int
    by_kind: dict[str, int]
    by_status: dict[str, int]
    open_defects_by_severity: dict[str, int]
    average_rating: float | None = Field(None, description="Of the feedback that has a rating; null when there is none")
    created_last_7_days: int
    resolved_last_7_days: int
    oldest_open_days: int | None = Field(None, description="Age in days of the oldest item still open; null when none is open")


# ---------------------------------------------------------------- the feedback loop: templates, prompts and answers

class TemplateBody(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "title": "How was your appointment?", "intro": "One tap is enough", "kind": "quick", "trigger": "after_appointment", "cooldown_days": 30, "max_dismissals": 3,
        "questions": [{"key": "experience", "label": "How was it?", "type": "radio", "required": True,
                       "options": [{"value": "great", "label": "Great"}, {"value": "ok", "label": "Okay"}, {"value": "poor", "label": "Poor"}]}]}})

    title: str = Field(..., min_length=3, max_length=120)
    intro: str | None = Field(None, max_length=300)
    kind: Literal["quick", "questionnaire"] = Field("quick", description="quick = one question answered with one tap (radio, dropdown or a number rating); questionnaire = 1 to 3 questions of any type")
    trigger: str = Field(..., pattern="^[a-z][a-z0-9_]{1,39}$", description="When the app asks: after_appointment, after_event, after_course, after_checkout, app_open, manual ... The app sends it to POST /feedback/prompts/next")
    questions: list[dict] = Field(..., min_length=1, max_length=3, description="Form-builder fields (docs/form-builder-api.md): key, label, type, required, options, validation. Types: radio, dropdown, checkbox, number, short_text, long_text")
    active: bool = True
    cooldown_days: int = Field(30, ge=0, le=365, description="Ask again about the same thing no sooner than this (templates not tied to one booking or event)")
    max_dismissals: int = Field(3, ge=1, le=20, description="After this many 'not now' it is not shown to that person again")
    starts_at: datetime | None = None
    ends_at: datetime | None = None


class TemplateOut(BaseModel):
    key: str
    title: str
    intro: str | None = None
    kind: str
    trigger: str
    questions: list[dict]
    active: bool
    cooldown_days: int
    max_dismissals: int
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    related_type: str | None = None
    related_id: str | None = None


class NextPromptBody(BaseModel):
    trigger: str = Field(..., pattern="^[a-z][a-z0-9_]{1,39}$", description="What just happened in the app, e.g. after_appointment")
    related_type: str | None = Field(None, max_length=40, description="What it was about, e.g. service_booking. With related_id, the person is asked once per thing")
    related_id: str | None = Field(None, max_length=64)


class NextPromptOut(BaseModel):
    prompt: TemplateOut | None = Field(None, description="The form to show now, or null: show nothing")


class RespondBody(BaseModel):
    answers: dict = Field(..., description="{question key: value}. One tap = one entry")
    related_type: str | None = Field(None, max_length=40)
    related_id: str | None = Field(None, max_length=64)
    platform: Literal["web", "android", "ios"] | None = None


class RespondOut(BaseModel):
    saved: bool
    points_awarded: int = Field(description="Gamification points for answering; 0 when none")
    new_badges: list[str] = Field(default_factory=list)


class DismissBody(BaseModel):
    related_type: str | None = Field(None, max_length=40)
    related_id: str | None = Field(None, max_length=64)


class DismissOut(BaseModel):
    dismissed: bool


class QuestionResult(BaseModel):
    model_config = ConfigDict(extra="allow")

    key: str
    label: str
    type: str
    answered: int


class TemplateResults(BaseModel):
    key: str
    title: str
    responses: int
    shown: int
    dismissed: int
    response_rate: float | None = Field(None, description="responses / times shown; null before it was shown")
    questions: list[QuestionResult]
