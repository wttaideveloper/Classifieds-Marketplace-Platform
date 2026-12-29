"""Service booking request / response shapes. The contract is explained in docs/service-bookings.md."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.common_schema import AvailabilityScheduleEntry
from app.schemas.meeting_schema import CapacityCheck
from app.schemas.service_schema import BlockedPeriod, CancellationRules, DeliveryMode

BookingStatus = Literal["pending", "confirmed", "in_progress", "completed", "cancellation_requested", "cancelled", "no_show", "expired"]
PaymentStatus = Literal["not_required", "unpaid", "paid", "refunded", "partially_refunded"]     # refunded / partially_refunded: only rows from before refund_status existed
RefundStatus = Literal["pending", "processing", "completed", "failed"]
BookingStage = Literal["pending_payment", "legacy_pending_approval", "confirmed", "in_progress", "completed", "cancellation_requested", "cancelled", "no_show", "expired"]


# ---------------------------------------------------------------- requests

class BookingCreate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "service_id": "550e8400-e29b-41d4-a716-446655440001", "starts_at": "2026-11-20T09:00:00+05:30", "delivery_mode": "in_person", "participants": 1}})

    service_id: UUID
    starts_at: str = Field(..., description="ISO-8601 with a UTC offset (or Z), exactly the `starts_at` of a slot from available-slots. A time without an offset is a 422.")
    delivery_mode: DeliveryMode | None = Field(None, description="Required when the service offers more than one way to attend.")
    provider_id: UUID | None = Field(None, description="Optional. Must be the service's provider.")
    participants: int = Field(1, ge=1, le=100, description="Seats taken in the slot (default 1).")
    notes: str | None = Field(None, max_length=1000)
    # Enterprise staff booking for a customer (a customer sending these gets 403 unless customer_user_id is their own):
    customer_user_id: UUID | None = None
    customer_name: str | None = Field(None, max_length=255)
    customer_email: str | None = Field(None, max_length=255)
    customer_phone: str | None = Field(None, max_length=40)
    paid: bool = Field(False, description="Staff only: the customer already paid, so the booking is confirmed straight away.")


class CancelBody(BaseModel):
    reason: str | None = Field(None, max_length=500, description="Optional for an instant cancellation; at least 3 characters when the cancellation is a request.")
    refund_percent: int | None = Field(None, ge=0, le=100, description="Staff only: how much of a paid booking is refunded (default 100).")


class StatusBody(BaseModel):
    status: Literal["confirmed", "in_progress", "completed", "no_show", "cancelled"]
    reason: str | None = Field(None, max_length=500, description="Required for `cancelled`.")
    refund_percent: int | None = Field(None, ge=0, le=100, description="With `cancelled`: how much of a paid booking is refunded (default 100).")


class DecisionBody(BaseModel):
    reason: str | None = Field(None, max_length=500, description="Required to reject; optional note when approving.")
    refund_percent: int | None = Field(None, ge=0, le=100, description="When approving: overrides the service's refund_percent_after.")


class PaymentBody(BaseModel):
    reference: str | None = Field(None, max_length=120, description="A receipt or transaction note, kept in the history.")


# ---------------------------------------------------------------- responses

class CustomerInfo(BaseModel):
    user_id: UUID | None = None
    name: str | None = None
    email: str | None = None
    phone: str | None = None


class BookingListItem(BaseModel):
    id: UUID
    reference: str | None = Field(None, description='The booking reference people see and can search, e.g. "SB-1A2B3C4D5E".')
    status: BookingStatus
    stage: BookingStage = Field(..., description="What the booking is waiting for: `pending` is split into pending_payment and legacy_pending_approval (made before approval was retired); otherwise the status.")
    source: Literal["customer", "manual"] = Field(..., description="customer: booked in the app; manual: booked by the clinic for the customer.")
    payment_status: PaymentStatus
    free_consultation: bool = Field(False, description="One of the patient's free consultations with this physician: nothing to pay")
    free_consultation_number: int | None = Field(None, description="Which one of the allowance: 1, 2")
    refund_status: RefundStatus | None = Field(None, description="Independent of the booking and payment status. null: no refund owed. pending: owed, not yet processed by the payment "
                                                               "gateway. completed only after the gateway confirms it. A cancelled booking stays cancelled whatever the refund does.")
    service_id: UUID
    service_name: str
    provider_id: UUID | None = None
    provider_name: str | None = None
    enterprise_id: UUID
    enterprise_name: str | None = None
    delivery_mode: DeliveryMode
    starts_at: str = Field(..., description="ISO-8601 with the service's UTC offset.")
    ends_at: str
    timezone: str
    participants: int
    amount: float
    currency: str | None = None
    can_cancel: bool
    cancel_mode: Literal["instant", "request"] | None = Field(None, description="Customer: their own policy (cancel at once, or ask the clinic). Staff: what THEY "
                                                                              "may do (an Enterprise Admin cancels at once with a reason; providers and Super Admins cannot).")
    can_reschedule: bool = Field(False, description="The caller may start a reschedule now: the customer a request, the Enterprise Admin a proposal.")
    reschedule_blocked_reason: str | None = Field(None, description="Why not, when the caller could otherwise reschedule (too late, limit reached, one already open, not confirmed)")
    reschedule_count: int = Field(0, description="Accepted reschedules so far (limit SERVICE_BOOKING_RESCHEDULE_MAX_ACCEPTED)")
    active_reschedule: dict | None = Field(None, description="The pending request / proposal (see GET /{id}/reschedules for its fields), else null")
    can_join: bool
    can_check_in: bool = Field(False, description="Not used: attendance actions are in `allowed_statuses`.")
    customer: CustomerInfo
    created_at: str | None = None


class BookingListResponse(BaseModel):
    items: list[BookingListItem]
    total: int
    page: int
    page_size: int


class HistoryItem(BaseModel):
    action: str
    from_status: str | None = None
    to_status: str | None = None
    actor_role: str | None = None
    actor_name: str | None = Field(None, description="Staff only.")
    reason: str | None = None
    at: str | None = None


class BookingDetail(BookingListItem):
    duration_minutes: int
    venue: dict | None = Field(None, description="in_person and hybrid: name, line1, line2, city, state, postal_code, country, lat, lng, phone, instructions.")
    meeting: dict | None = Field(None, description="virtual and hybrid: provider, joins_at, available, link_source (generated | manual | none), and url / passcode / "
                                                   "instructions once the link opens (staff always; staff also get status, last_error, attempts, dial_in, needs_attention).")
    cancel_blocked_reason: str | None = None
    join_blocked_reason: str | None = None
    calendar_ics_path: str | None = Field(None, description="GET it for an .ics file (Add to calendar); the same entry is updated on reschedule / cancellation")
    cancellation_policy_summary: str
    cancellation_policy: str | None = None
    hold_expires_at: str | None = Field(None, description="An unpaid booking holds its slot until then.")
    cancellation: dict
    payment_id: UUID | None = Field(None, description="Always null: payment is a status on the booking for now.")
    qr_payload: str | None = None
    notes: str | None = None
    history: list[HistoryItem] = Field(default_factory=list)
    allowed_statuses: list[str] | None = Field(None, description="Staff only, authoritative: what the caller may move it to RIGHT NOW (role, status, clock "
                                                                "and payment). Empty for a Super Admin (read only).")
    created_by_role: str | None = None


class SlotItem(BaseModel):
    starts_at: str = Field(..., description="Send this exact value as `starts_at` when booking.")
    ends_at: str
    starts_at_display: str | None = Field(None, description="The same instant in the `timezone` you asked for.")
    available: bool
    available_seats: int
    capacity: int
    reason: Literal["blocked", "full", "provider_busy", "too_soon", "too_far"] | None = None


class SlotDay(BaseModel):
    date: str
    slots: list[SlotItem]


class SlotsResponse(BaseModel):
    service_id: UUID
    service_name: str
    time_zone: str
    duration_minutes: int
    capacity: int
    delivery_modes: list[DeliveryMode]
    provider_id: UUID | None = None
    provider_name: str | None = None
    bookable: bool
    reason: str | None = Field(None, description="Why the service cannot be booked at all, when `bookable` is false.")
    hold_minutes: int
    days: list[SlotDay]


class BookingSettings(BaseModel):
    """Staff only: everything the booking needs from the service, including the meeting link."""

    service_id: UUID
    booking_enabled: bool
    requires_approval: bool = Field(..., description="Retired: has no effect on new bookings.")
    time_zone: str
    delivery_modes: list[DeliveryMode]
    cancellation_rules: CancellationRules
    cancellation_policy: str | None = None
    venue_instructions: str | None = None
    meeting_url: str | None = None
    meeting_provider: str | None = None
    meeting_passcode: str | None = None
    meeting_instructions: str | None = None
    max_participants: int | None = None
    min_notice_minutes: int | None = Field(None, description="Null: the platform default.")
    max_advance_days: int | None = Field(None, description="Null: the platform default.")
    blocked_periods: list[dict] | None = None
    duration_minutes: int
    provider_user_id: UUID | None = None
    provider_name: str | None = None


class BookingSummary(BaseModel):
    upcoming: int = Field(..., description="Confirmed (or in progress, or with a cancellation request) and not started yet.")
    pending_payment: int
    change_requests: int = Field(..., description="Cancellation requests waiting for a decision.")
    legacy_pending_approval: int = Field(..., description="Bookings made before approval was retired that still wait for an admin. Confirm (PATCH status confirmed) or cancel each; nothing changes them automatically.")
    by_status: dict[str, int]


class AvailabilityChange(BaseModel):
    """A planned change, to see which existing bookings it touches before saving it. Send only what changes."""

    availability: list[AvailabilityScheduleEntry] | None = Field(None, description="The new weekly schedule.")
    blocked_periods: list[BlockedPeriod] | None = Field(None, description="The full new list of blocked dates / time ranges.")
    max_participants: int | None = Field(None, ge=1)
    duration_minutes: int | None = Field(None, ge=1)


class AffectedBooking(BaseModel):
    id: UUID
    reference: str
    status: str
    stage: str
    starts_at: str
    customer_name: str | None = None
    participants: int
    payment_status: str
    reasons: list[Literal["blocked", "outside_schedule", "over_capacity"]]


class AvailabilityImpact(BaseModel):
    affected_count: int
    bookings: list[AffectedBooking]
    note: str



class AssignedBooking(BookingListItem):
    """A Provider's appointment: the list fields plus what the session needs (venue or meeting, duration, the actions the Provider may take)."""

    duration_minutes: int
    venue: dict | None = None
    meeting: dict | None = Field(None, description="virtual and hybrid: the meeting link, passcode and instructions (the assigned Provider always sees them).")
    allowed_statuses: list[str] | None = Field(None, description="What the Provider may move it to now: in_progress, completed, no_show.")
    notes: str | None = None


class AssignedBookingList(BaseModel):
    items: list[AssignedBooking]
    total: int
    page: int
    page_size: int


class PlatformSummary(BaseModel):
    total: int
    by_stage: dict[str, int] = Field(..., description="pending_payment, legacy_pending_approval, confirmed, in_progress, completed, cancellation_requested, cancelled, no_show, expired.")
    refunds: dict[str, int] = Field(..., description="Bookings per refund_status (pending, processing, completed, failed).")
    exceptions: dict[str, int] = Field(..., description="refund_pending, refund_failed, legacy_pending_approval.")


class ServiceCount(BaseModel):
    service_id: UUID
    total: int
    by_stage: dict[str, int]


class ServiceCountList(BaseModel):
    items: list[ServiceCount]



class RescheduleCreate(BaseModel):
    new_starts_at: str = Field(..., description="ISO-8601 with a UTC offset: the `starts_at` of a free slot of the same service (from available-slots)")
    reason: str | None = Field(None, max_length=500, description="Required (3+ characters) for an Enterprise Admin proposal")


class RescheduleDecision(BaseModel):
    reason: str | None = Field(None, max_length=500)


class RescheduleOut(BaseModel):
    id: UUID
    booking_id: UUID
    kind: Literal["customer_request", "admin_proposal"]
    status: Literal["pending", "accepted", "declined", "withdrawn", "expired", "closed"]
    old_starts_at: str
    old_ends_at: str
    new_starts_at: str
    new_ends_at: str
    reason: str | None = None
    decision_reason: str | None = None
    requested_by_role: str | None = None
    decided_by_role: str | None = None
    hold_expires_at: str = Field(..., description="The new slot is held until then: 24 h for a request, 30 min for a proposal, never past the original start")
    created_at: str
    decided_at: str | None = None



class CalendarEntry(BaseModel):
    module: Literal["service"] = "service"
    id: UUID
    reference: str
    title: str = Field(..., description="The service name")
    service_id: UUID
    starts_at: str = Field(..., description="ISO-8601 in the requested `timezone`")
    ends_at: str
    timezone: str
    service_timezone: str | None = None
    status: BookingStatus
    stage: BookingStage
    payment_status: PaymentStatus
    provider_id: UUID | None = None
    provider_name: str | None = None
    customer_name: str | None = None
    participants: int
    delivery_mode: DeliveryMode
    source: Literal["customer", "manual"]
    rescheduled: bool = Field(..., description="It was moved at least once (the times are the current ones)")
    allowed_statuses: list[str] = Field(default_factory=list, description="What the caller may do right now")
    detail_path: str = Field(..., description="GET this for the booking detail")


class CalendarFeed(BaseModel):
    items: list[CalendarEntry]
    total: int = Field(..., description="Always equal to len(items): the feed is complete, never paged")
    date_from: str
    date_to: str
    timezone: str
    range_starts_at: str
    range_ends_at: str


class ServiceBookingMeeting(BaseModel):
    """GET /service-bookings/{id}/meeting: the Enterprise Admin, the assigned Provider and the Super Admin (read). Never the customer: the customer
    sees the link in the booking detail (`meeting`) during the joining window."""
    booking_id: str
    virtual: bool = Field(..., description="false for an in-person appointment (everything else empty, status not_applicable)")
    status: Literal["created", "failed", "manual", "none", "not_applicable"] = Field(
        ..., description="created = generated meeting; failed = generation failed (see last_error; the pasted link is used if there is one); "
                         "manual = the Service's pasted link is used; none = no link yet")
    link_source: Literal["generated", "manual", "none"]
    meeting_link: str | None = Field(None, description="The actual link customers join")
    provider: str | None = Field(None, description="zoom | google_meet | teams (or the pasted link's provider label)")
    provider_label: str | None = None
    passcode: str | None = Field(None, description="Where the provider gives one (Zoom)")
    dial_in: dict | list | None = None
    instructions: str | None = Field(None, description="The Service's meeting instructions")
    auto_generate: bool = Field(..., description="Whether links are created automatically for this Service")
    shared_with_slot: bool = Field(..., description="true: one meeting for every participant of the slot (the Service takes more than one per slot)")
    connection_status: str | None = Field(None, description="connected | reconnect_needed | not_connected for the chosen provider")
    last_error: str | None = Field(None, description="Why the last attempt failed (no secrets)")
    attempts: int = 0
    needs_attention: bool = Field(..., description="Generation failed: show \"Meeting link not created\" with Retry, or ask for a pasted link")
    generated_at: datetime | None = None
    manual_fallback: str | None = Field(None, description="The Service's pasted link, used whenever there is no generated meeting")
    capacity: CapacityCheck | None = Field(None, description="Whether the connected account can hold a full slot; null for an in-person appointment")
    in_progress: bool = False
