"""Feedback, suggestions and defect reports from the people who use the platform, and what the team did about each (docs/feedback-and-defect-reports.md)."""
import uuid
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID

from app.db.database import Base

KINDS = ("feedback", "suggestion", "defect")
SEVERITIES = ("low", "medium", "high", "critical")
OPEN = ("new", "triaged", "in_progress")
CLOSED = ("resolved", "closed", "wont_fix", "duplicate")
STATUSES = OPEN + CLOSED


class FeedbackItem(Base):
    __tablename__ = "feedback_items"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    reference = Column(String(16), nullable=False, unique=True)                  # "FB-1A2B3C4D": what people quote
    kind = Column(String(12), nullable=False, index=True)                        # feedback | suggestion | defect
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=False)
    category = Column(String(60))                                                # the part of the platform: "bookings", "payments", ...
    severity = Column(String(10))                                                # defects only: low | medium | high | critical
    rating = Column(Integer)                                                     # feedback only: 1 to 5
    status = Column(String(14), nullable=False, default="new", index=True)       # new | triaged | in_progress | resolved | closed | wont_fix | duplicate
    steps_to_reproduce = Column(Text)
    expected_result = Column(Text)
    actual_result = Column(Text)
    context = Column(JSONB)                                                      # {"platform": "web", "app_version": "...", "device": "...", "page_url": "..."}
    attachments = Column(JSONB)                                                  # uploaded file urls
    related_type = Column(String(40))                                            # e.g. "service_booking": what it is about
    related_id = Column(String(64))

    submitted_by = Column(UUID(as_uuid=True), nullable=False, index=True)
    submitter_name = Column(String(255))
    submitter_email = Column(String(255))
    submitter_role = Column(String(20))
    tenant_id = Column(UUID(as_uuid=True), nullable=True, index=True)

    assignee = Column(String(255))                                               # who on the team has it
    duplicate_of = Column(UUID(as_uuid=True), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    resolved_at = Column(DateTime)

    __table_args__ = (Index("ix_feedback_kind_status", "kind", "status"),)


class FeedbackEvent(Base):
    """Everything that happened to an item. `visible_to_submitter` false = an internal note or change the person who reported it never sees."""

    __tablename__ = "feedback_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    item_id = Column(UUID(as_uuid=True), ForeignKey("feedback_items.id", ondelete="CASCADE"), nullable=False, index=True)
    action = Column(String(20), nullable=False)                                  # created | status | severity | assignee | duplicate | comment | note
    actor_id = Column(UUID(as_uuid=True))
    actor_role = Column(String(20))
    actor_name = Column(String(255))
    from_value = Column(String(60))
    to_value = Column(String(60))
    message = Column(Text)
    visible_to_submitter = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class FeedbackTemplate(Base):
    """A short feedback form a Super Admin configures: one question answered with one tap, or a questionnaire of up to three. The questions use the form-builder field model
    (app/form_builder/fields.py), so they are validated the same way as every other form. The app asks for it when its `trigger` happens (docs/feedback-loop.md)."""

    __tablename__ = "feedback_templates"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    key = Column(String(40), nullable=False, unique=True)
    title = Column(String(120), nullable=False)
    intro = Column(String(300))
    kind = Column(String(14), nullable=False, default="quick")                   # quick (one question, one tap) | questionnaire (2 or 3 questions)
    trigger = Column(String(40), nullable=False, index=True)                     # after_appointment | after_event | after_course | after_checkout | app_open | manual ...
    questions = Column(JSONB, nullable=False)                                    # [form-builder field, ...]
    active = Column(Boolean, nullable=False, default=True)
    cooldown_days = Column(Integer, nullable=False, default=30)                  # ask again about the same thing no sooner than this (when it is not tied to one booking, event ...)
    max_dismissals = Column(Integer, nullable=False, default=3)                  # after this many "not now" it is never shown to that person again
    starts_at = Column(DateTime)
    ends_at = Column(DateTime)
    created_by = Column(UUID(as_uuid=True))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)


class FeedbackResponse(Base):
    __tablename__ = "feedback_responses"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    template_id = Column(UUID(as_uuid=True), ForeignKey("feedback_templates.id", ondelete="CASCADE"), nullable=False, index=True)
    template_key = Column(String(40), nullable=False, index=True)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    tenant_id = Column(UUID(as_uuid=True), nullable=True)
    answers = Column(JSONB, nullable=False)                                      # {question key: value}
    related_type = Column(String(40))
    related_id = Column(String(64))
    platform = Column(String(20))
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class FeedbackPromptEvent(Base):
    """Every time a prompt was shown or dismissed: what stops the app nagging."""

    __tablename__ = "feedback_prompt_events"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    template_id = Column(UUID(as_uuid=True), nullable=False, index=True)
    related_key = Column(String(110), nullable=False, default="")                # "service_booking:<id>", or "" when it is not about one thing
    action = Column(String(10), nullable=False)                                  # shown | dismissed
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)

    __table_args__ = (Index("ix_feedback_prompt_user_template", "user_id", "template_id"),)
