"""The unified calendar (GET /api/v1/calendar): Service appointments, Event sessions and Training live sessions."""
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class CalendarAttendees(BaseModel):
    registered: int = Field(..., description="Confirmed participants (a one-to-one appointment: 1)")
    capacity: int | None = Field(None, description="null = no limit configured")
    pending_payment: int = Field(0, description="Seats / places held for a payment in progress")
    available: int | None = Field(None, description="capacity - registered - pending_payment; null without a capacity")


class CalendarMeetingState(BaseModel):
    online: bool
    link_ready: bool = Field(..., description="Whether a meeting link exists. The link itself is never in the feed: open the entry's detail")
    link_source: Literal["generated", "manual", "none"] | None = None


class UnifiedCalendarEntry(BaseModel):
    id: str = Field(..., description="Stable per entry: service_booking:{id} | service_slot:{service_id}:{start} | event:{id} | event_session:{event_id}:{session_id} | training:{id} (the Training's whole scheduled period) | training_session:{id} (one live session)")
    module: Literal["service", "event", "training"]
    kind: Literal["service_appointment", "service_group_slot", "event", "event_session", "training", "training_session"]
    title: str | None = None
    subtitle: str | None = Field(None, description="The customer (an appointment), the event / training title (a session), or 'N booked' (a group slot)")
    starts_at: str = Field(..., description="ISO-8601 in the requested `timezone`")
    ends_at: str
    timezone: str
    source_timezone: str | None = Field(None, description="The listing's own time zone")
    status: str = Field(..., description="Appointment: pending_payment, confirmed, in_progress, cancellation_requested, completed, no_show, cancelled. "
                                         "Session: scheduled, completed, cancelled")
    color_key: str = Field(..., description="One of the `legend` keys")
    delivery_mode: str | None = None
    enterprise_id: UUID | None = None
    provider_id: UUID | None = Field(None, description="The assigned Provider (appointment), the instructor (training) or the linked speaker (event session)")
    provider_name: str | None = Field(None, description="Provider, instructor, or the event's organiser")
    attendees: CalendarAttendees
    meeting: CalendarMeetingState | None = Field(None, description="null for in-person entries")
    service_id: UUID | None = None
    booking_ids: list[UUID] = Field(default_factory=list, description="The bookings behind a service entry (several for a group slot)")
    reference: str | None = Field(None, description="Booking reference (one-to-one appointment)")
    customer_name: str | None = None
    payment_status: str | None = None
    event_id: UUID | None = None
    session_id: str | None = Field(None, description="The event's session id, or the training's Live lesson id / live session id")
    training_id: UUID | None = None
    detail_path: str = Field(..., description="GET this for the full detail (and the meeting link, for those allowed to see it)")


class CalendarLegendItem(BaseModel):
    key: str
    label: str


class UnifiedCalendarFeed(BaseModel):
    items: list[UnifiedCalendarEntry]
    total: int = Field(..., description="Always len(items): never paged")
    date_from: str
    date_to: str
    timezone: str
    range_starts_at: str
    range_ends_at: str
    modules: list[str]
    scope: Literal["business", "assigned", "platform"] = Field(..., description="business = the Enterprise Admin's business; assigned = only the Provider's own; "
                                                                                "platform = every business (Super Admin)")
    legend: list[CalendarLegendItem]
