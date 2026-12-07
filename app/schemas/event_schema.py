import enum
import uuid
from typing import Annotated, Literal
from datetime import date, datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, computed_field, field_validator, model_validator

from app.schemas.common_schema import EventStatus, PaginatedResponse
from app.schemas.event_form_config_schema import EventCustomValueInput
from app.schemas.event_accommodation_schema import (
    AccommodationId,
    EventAccommodation,
    EventAccommodationInput,
    reject_duplicate_accommodation_selections,
)
from app.schemas.event_meal_schema import EventMeals, EventMealsInput, MAX_SELECTIONS, MealId, reject_duplicate_selections
from app.utils.event_utils import (
    DEFAULT_EVENT_TIME_ZONE,
    EVENT_DATETIME_FIELDS,
    get_event_timezone,
    is_valid_time_zone,
    to_event_local_naive,
)
from app.utils.event_modules import EVENT_MODULE_KEYS, EVENT_TYPE_KEY_MAX_LENGTH, EVENT_TYPE_KEY_PATTERN

DeliveryMode = str  # in_person|online|hybrid
# A backend Event Type key (see /api/v1/event-types) — no longer a hardcoded enum. Malformed keys are
# rejected here (cheap, no DB); whether the key actually names an existing, active Event Type is a
# service-layer 422 (needs the database — see event_service._resolve_event_type_or_422).
EventTypeInput = Annotated[
    str, StringConstraints(min_length=1, max_length=EVENT_TYPE_KEY_MAX_LENGTH, pattern=EVENT_TYPE_KEY_PATTERN.pattern)
]
MeetingProvider = str  # zoom|google_meet|teams|other


class EventTicketType(BaseModel):
    id: str | None = Field(None, description="Ticket type ID (auto-generated if missing)")
    name: str = Field(..., description="Ticket name e.g. Early Bird, Standard")
    price: str = Field(..., description="Standard price")
    currency: str | None = Field(None, description="Optional currency; omitted ticket currency inherits Event.currency")
    capacity: int | None = Field(None, description="Capacity for this ticket type")
    early_bird_price: str | None = Field(None, description="Early-bird price")
    early_bird_until: datetime | None = Field(None, description="Early-bird deadline")
    promo_price: str | None = Field(None, description="Promotional price")
    description: str | None = None


class EventCheckoutRequest(BaseModel):
    participant_name: str = Field(..., description="Buyer name")
    participant_email: str = Field(..., description="Buyer email")
    ticket_type_id: str = Field(..., description="Ticket type ID")
    quantity: int = Field(1, ge=1, description="Quantity")
    payment_provider: str | None = Field("marketplace", description="marketplace|merchant")
    waitlist_id: UUID | None = Field(None, description="Provide if checking out from waitlist payment offer")
    meal_selections: list[MealId] | None = Field(
        None, max_length=MAX_SELECTIONS,
        description="Meal option ids from the event's meals configuration (Phase 2.8). Priced server-side and "
                    "added to the order total; only allowed when the event has meals enabled.",
    )
    accommodation_selections: list[AccommodationId] | None = Field(
        None, max_length=MAX_SELECTIONS,
        description="Accommodation option ids from the event's accommodation configuration (Phase 2.8). Priced "
                    "server-side and added to the order total; only allowed when accommodation is enabled.",
    )

    @field_validator("meal_selections")
    @classmethod
    def _no_duplicate_meals_checkout(cls, values):
        return reject_duplicate_selections(values)

    @field_validator("accommodation_selections")
    @classmethod
    def _no_duplicate_accommodation_checkout(cls, values):
        return reject_duplicate_accommodation_selections(values)


class EventCheckoutQuoteRequest(BaseModel):
    """What checkout would cost — same ticket/option ids as EventCheckoutRequest, minus buyer identity and
    payment provider (a quote creates nothing). The client sends ids only; every price is resolved server-side."""

    ticket_type_id: str = Field(..., description="Ticket type ID")
    quantity: int = Field(1, ge=1, description="Quantity")
    meal_selections: list[MealId] | None = Field(None, max_length=MAX_SELECTIONS, description="Meal option ids to price.")
    accommodation_selections: list[AccommodationId] | None = Field(
        None, max_length=MAX_SELECTIONS, description="Accommodation option ids to price."
    )

    @field_validator("meal_selections")
    @classmethod
    def _no_duplicate_meals_quote(cls, values):
        return reject_duplicate_selections(values)

    @field_validator("accommodation_selections")
    @classmethod
    def _no_duplicate_accommodation_quote(cls, values):
        return reject_duplicate_accommodation_selections(values)


class EventCheckoutQuoteLine(BaseModel):
    option_type: str = Field(..., description="'meal' | 'accommodation'")
    option_id: str
    name: str
    unit_price: float
    quantity: int
    line_total: float
    currency: str


class EventCheckoutQuoteResponse(BaseModel):
    """The authoritative price breakdown checkout would charge — a preview, nothing is written or reserved."""

    ticket_subtotal: float
    meal_subtotal: float
    accommodation_subtotal: float
    discount: float = Field(0, description="No discount/coupon concept exists yet — always 0.")
    tax: float = Field(0, description="No tax concept exists yet — always 0.")
    grand_total: float
    currency: str
    items: list[EventCheckoutQuoteLine] = Field(default_factory=list)


class EventOrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    event_id: UUID
    participant_name: str
    participant_email: str
    ticket_type_id: str | None = None
    quantity: int
    amount: str
    currency: str
    payment_status: str
    status: str
    created_at: datetime | None = None


class MyWaitlistResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    event_id: UUID
    event_title: str | None = None
    event_status: str | None = None
    event_start_date: datetime | None = None
    event_time_zone: str | None = Field(None, description="IANA zone that event_start_date (naive wall-clock) is expressed in")
    participant_name: str
    participant_email: str
    status: str
    registration_id: UUID | None = None
    payment_offer_expires_at: datetime | None = None
    created_at: datetime


class EventRefundRequest(BaseModel):
    reason: str | None = Field(None, description="Reason for refund")
    amount: str | None = Field(None, description="Partial amount if partial refund")


class EventVenue(BaseModel):
    name: str | None = Field(None, description="Venue name; required at submission when configured by the Event Form")
    address: str | None = Field(None, description="Street address")
    city: str | None = None
    state: str | None = None
    country: str | None = None
    postal_code: str | None = None
    latitude: float | None = Field(None, description="Map latitude")
    longitude: float | None = Field(None, description="Map longitude")
    instructions: str | None = Field(None, description="Venue instructions / how to reach")
    map_url: str | None = Field(None, description="Map link")


class EventModulesInput(BaseModel):
    """Module overrides accepted on Event create/update.

    Partial by design: only the modules that are sent are applied; the rest keep their value (defaults
    from ``event_type`` on create, the current configuration on update). Unknown module names and
    non-boolean values (including null) are rejected.
    """

    model_config = ConfigDict(extra="forbid", json_schema_extra={"example": {"meals": False, "online_meeting": True}})

    registration: StrictBool | None = Field(None, description="Participants can register for the event.")
    tickets: StrictBool | None = Field(None, description="Ticket types / paid tickets. Cannot be disabled for a paid event.")
    sessions: StrictBool | None = Field(None, description="Agenda sessions. Disabling never deletes existing session data.")
    check_in: StrictBool | None = Field(None, description="On-site check-in of registered participants.")
    online_meeting: StrictBool | None = Field(None, description="Online meeting link. Requires delivery_mode 'online' or 'hybrid'.")
    custom_questions: StrictBool | None = Field(None, description="Custom registration questions.")
    meals: StrictBool | None = Field(None, description="Meal options (configuration only for now).")
    accommodation: StrictBool | None = Field(None, description="Accommodation details (configuration only for now).")

    @model_validator(mode="after")
    def reject_explicit_nulls(self):
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"module '{name}' must be true or false, not null")
        return self

    def overrides(self) -> dict[str, bool]:
        """The modules the client actually set."""
        return {name: getattr(self, name) for name in EVENT_MODULE_KEYS if name in self.model_fields_set}


class EventModules(BaseModel):
    """An Event's effective module configuration — always all eight modules.

    Also reused, unchanged, as the input type for an Event Type's default_modules/allowed_modules/
    required_modules (app/schemas/event_type_schema.py) — extra="forbid" matters there (an unknown key
    must be a 422, not silently dropped); it is a no-op for every existing response use, which always
    constructs this from an already-exactly-eight-key dict.
    """

    model_config = ConfigDict(extra="forbid")

    registration: bool
    tickets: bool
    sessions: bool
    check_in: bool
    online_meeting: bool
    custom_questions: bool
    meals: bool
    accommodation: bool


class EventCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "tenant_id": "550e8400-e29b-41d4-a716-446655440000",
                "enterprise_id": "550e8400-e29b-41d4-a716-446655440001",
                "location_id": "550e8400-e29b-41d4-a716-446655440002",
                "title": "Wellness Summit 2026",
                "description": "Annual wellness event",
                "category": "Fitness & Wellness",
                "status": "draft",
            }
        }
    )

    tenant_id: UUID | None = Field(None, description="Tenant identifier.")
    enterprise_id: UUID | None = Field(None, description="Enterprise ID. If omitted, event is owned by the authenticated tenant.")
    location_id: UUID | None = Field(None, description="Enterprise location ID")
    title: str = Field(..., description="Event title")
    description: str | None = Field(None, description="Event description")
    category: str = Field(..., description="Event category")
    subcategory: str | None = Field(None, description="Event subcategory")
    tags: list[str] | None = Field(None, description="Event tags")
    organiser_name: str | None = Field(None, description="Organiser name")
    organiser_contact: str | None = Field(None, description="Organiser contact")
    start_date: datetime = Field(..., description="Event start date")
    end_date: datetime = Field(..., description="Event end date")
    duration_type: str = Field("custom", description="one_day|half_day|custom")
    time_zone: str | None = Field("Asia/Kolkata", description="Time zone")
    registration_cutoff: datetime | None = Field(None, description="Registration cutoff")
    primary_image: str | None = Field(None, description="Cover image: the `url` returned by POST /events/media (field=primary_image), or a pasted https:// link (no IP addresses, localhost or credentials). One value. null/\"\" clears it.")
    gallery_images: list | None = Field(None, description="Gallery: list of `url`s from POST /events/media (field=gallery_images) or pasted https:// links — the two may be mixed in one list. Max 10 in total. Replaces the whole list; [] clears it.")
    videos: list | None = Field(None, description="Videos: list of `url`s from POST /events/media (field=videos) or pasted links (e.g. YouTube) — the two may be mixed in one list. Max 3 in total. Replaces the whole list; [] clears it.")
    documents: list | None = Field(None, description="Documents: list of objects `{id,url,name,size,type}` (the upload response) or pasted links as a bare url or `{url, name}` — uploads and links may be mixed in one list. Max 10 in total. Links are stored as `{url, name}`. Hosted files are stored with name/size/type taken from our record, not from the request. Replaces the whole list; [] clears it.")
    delivery_mode: DeliveryMode = Field("in_person", description="in_person|online|hybrid — display as In Person/Online/Hybrid")
    venue: EventVenue | dict | None = Field(None, description="Venue: name, address, city, latitude, longitude, instructions, map_url")
    meeting_link: str | None = Field(None, description="Manual meeting link (auto-generated if delivery_mode online/hybrid and meeting_provider set)")
    meeting_provider: MeetingProvider | None = Field(None, description="zoom|google_meet|teams|other")
    pricing_type: str = Field("free", description="free|paid")
    price: str | None = Field(None, description="Price")
    currency: str | None = Field(None, description="ISO 4217 code of any currency enabled on the platform. Omitted = the platform base currency")
    tax_class: str | None = Field(None, max_length=50, description="Tax class (GET /tax/classes): standard_product, reduced_product, professional_service, event_ticket, digital_service, tax_exempt, zero_rated")
    ticket_types: list[EventTicketType] | list | None = Field(None, description="Ticket types with price/capacity/early-bird/promo")
    capacity: str | None = Field(None, description="Capacity")
    min_participants: str | None = None
    max_participants: str | None = None
    registration_open_at: datetime | None = None
    registration_close_at: datetime | None = None
    custom_fields: list | None = None
    form_configuration_version_id: UUID | None = Field(
        None,
        description="Published form configuration version ID. If omitted, server resolves active form for tenant.",
    )
    custom_values: list[EventCustomValueInput] | list | None = Field(
        None,
        description="Super Admin custom Event field values (separate from registration custom_fields)",
    )
    sessions: list | None = Field(None, description="Agenda sessions. Each may carry `speaker` (name) and `speaker_user_id`, the speaker's global user id, which must belong to an active provider, staff member or admin of this business.")
    event_type: EventTypeInput | None = Field(
        None,
        description="Event Type key (see GET /api/v1/event-types). Must name an existing, active Event Type. "
                    "Supplies the DEFAULT modules when 'modules' is omitted. Omit both to keep the previous "
                    "(legacy) behaviour.",
    )
    modules: EventModulesInput | None = Field(
        None,
        description="Module overrides. Applied on top of the event_type defaults (or, with no event_type, on top "
                    "of the event's behaviour-based modules). Only supported module names with boolean values.",
    )
    meals: EventMealsInput | None = Field(
        None,
        description="Meal options (Phase 2.6). Only allowed when modules.meals is on (from the event_type default or an "
                    "explicit override); otherwise the request is rejected rather than silently enabling meals.",
    )
    accommodation: EventAccommodationInput | None = Field(
        None,
        description="Accommodation options (Phase 2.7). Only allowed when modules.accommodation is on (from the event_type "
                    "default or an explicit override); otherwise the request is rejected rather than silently enabling accommodation.",
    )
    status: EventStatus = Field("draft", description="Event status.")

    @field_validator("time_zone", mode="before")
    @classmethod
    def validate_time_zone(cls, value):
        # Omitted / null / blank -> the platform default (explicitly, not via a DB default that null can bypass).
        if value is None or (isinstance(value, str) and not value.strip()):
            return DEFAULT_EVENT_TIME_ZONE
        if not is_valid_time_zone(value):
            raise ValueError(f"time_zone '{value}' is not a valid IANA time zone (e.g. 'America/New_York').")
        return value.strip()

    @model_validator(mode="after")
    def normalize_offset_datetimes_to_event_zone(self):
        # Naive values are already event-local wall-clock. A value with an explicit offset/Z is converted once,
        # here, so the stored naive column still means "wall-clock in time_zone" and the instant is preserved.
        tz = get_event_timezone(self)
        for name in EVENT_DATETIME_FIELDS:
            setattr(self, name, to_event_local_naive(getattr(self, name, None), tz))
        return self

    @model_validator(mode="after")
    def validate_pricing(self):
        if self.pricing_type == "free":
            self.price = None
            self.ticket_types = []
        elif self.pricing_type == "paid":
            if not self.price and not self.ticket_types:
                raise ValueError("Paid events require a price or ticket_types.")
        return self

    @model_validator(mode="after")
    def validate_capacity_bounds(self):
        # capacity/min_participants/max_participants are stored as free-form strings
        # (matches Event model columns); runtime enforcement elsewhere (event_service.py
        # registration/checkout) already parses them with this same best-effort
        # int(float(str(x))) pattern and silently skips values that don't parse, so we
        # mirror that leniency here rather than newly rejecting non-numeric input.
        def _as_int(value):
            if value is None or str(value).strip() == "":
                return None
            try:
                return int(float(str(value).strip()))
            except (TypeError, ValueError):
                return None

        cap = _as_int(self.capacity)
        min_p = _as_int(self.min_participants)
        max_p = _as_int(self.max_participants)

        for label, value in (("capacity", cap), ("min_participants", min_p), ("max_participants", max_p)):
            if value is not None and value < 0:
                raise ValueError(f"{label} must not be negative.")
        if min_p is not None and max_p is not None and min_p > max_p:
            raise ValueError("min_participants must not exceed max_participants.")
        if max_p is not None and cap is not None and max_p > cap:
            raise ValueError("max_participants must not exceed capacity.")
        return self

    def _normalize_ticket_types(self) -> list:
        normalized: list[dict] = []
        for raw in self.ticket_types or []:
            if isinstance(raw, EventTicketType):
                d = raw.model_dump()
            elif isinstance(raw, dict):
                d = dict(raw)
            else:
                continue
            if not d.get("id"):
                d["id"] = str(uuid.uuid4())
            # coerce capacity to int if possible, keep as is
            normalized.append(d)
        return normalized

    def _normalize_sessions(self) -> list:
        # Ensure each embedded session has id and session_date string, sorted by (session_date, start_time)
        normalized: list[dict] = []
        for raw in self.sessions or []:
            s = dict(raw) if isinstance(raw, dict) else {}
            # generate id if missing
            if not s.get("id"):
                s["id"] = str(uuid.uuid4())
            # normalize session_date date -> ISO string
            sd = s.get("session_date")
            if hasattr(sd, "isoformat"):
                s["session_date"] = sd.isoformat()
            elif sd is not None:
                s["session_date"] = str(sd)
            normalized.append(s)
        # sort by (session_date, start_time) for consistency with dedicated add_session_service
        def _key(x):
            return (str(x.get("session_date") or ""), str(x.get("start_time") or ""))
        return sorted(normalized, key=_key)

    def _venue_dict(self):
        if isinstance(self.venue, EventVenue):
            return self.venue.model_dump(exclude_none=True)
        return self.venue

    def to_model_data(self) -> dict:
        return {
            "tenant_id": self.tenant_id,
            "enterprise_id": self.enterprise_id,
            "location_id": self.location_id,
            "title": self.title,
            "description": self.description,
            "category": self.category,
            "subcategory": self.subcategory,
            "tags": self.tags or [],
            "organiser_name": self.organiser_name,
            "organiser_contact": self.organiser_contact,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "duration_type": self.duration_type,
            "time_zone": self.time_zone,
            "registration_cutoff": self.registration_cutoff,
            "primary_image": self.primary_image,
            "gallery_images": self.gallery_images or [],
            "videos": self.videos or [],
            "documents": self.documents or [],
            "delivery_mode": self.delivery_mode,
            "venue": self._venue_dict(),
            "meeting_link": self.meeting_link,
            "meeting_provider": self.meeting_provider,
            "pricing_type": self.pricing_type,
            "price": self.price,
            "currency": self.currency,
            "tax_class": self.tax_class,
            "ticket_types": self._normalize_ticket_types(),
            "capacity": self.capacity,
            "min_participants": self.min_participants,
            "max_participants": self.max_participants,
            "registration_open_at": self.registration_open_at,
            "registration_close_at": self.registration_close_at,
            "custom_fields": self.custom_fields or [],
            "sessions": self._normalize_sessions(),
            "event_type": self.event_type,
            # "modules" is deliberately NOT computed here: resolving an Event Type's defaults needs a
            # database lookup (does the key exist, is it active, what does it allow/require), which a
            # Pydantic model cannot do. create_event_service sets payload["modules"] right after calling
            # this, exactly like it already does for "meals"/"accommodation".
            "status": self.status,
        }
        # form_configuration_* and custom_values applied by service layer after validation


class EventUpdate(BaseModel):
    tenant_id: UUID | None = None
    location_id: UUID | None = None
    title: str | None = None
    description: str | None = None
    category: str | None = None
    subcategory: str | None = None
    tags: list[str] | None = None
    organiser_name: str | None = None
    organiser_contact: str | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None
    duration_type: str | None = None
    time_zone: str | None = None
    registration_cutoff: datetime | None = None
    primary_image: str | None = Field(None, description="Cover image: the `url` returned by POST /events/media (field=primary_image), or a pasted https:// link (no IP addresses, localhost or credentials). One value. null/\"\" clears it. Omit to leave unchanged.")
    gallery_images: list | None = Field(None, description="Gallery: list of `url`s from POST /events/media (field=gallery_images) or pasted https:// links — the two may be mixed in one list. Max 10 in total. Replaces the whole list; [] clears it. Omit to leave unchanged.")
    videos: list | None = Field(None, description="Videos: list of `url`s from POST /events/media (field=videos) or pasted links (e.g. YouTube) — the two may be mixed in one list. Max 3 in total. Replaces the whole list; [] clears it. Omit to leave unchanged.")
    documents: list | None = Field(None, description="Documents: list of objects `{id,url,name,size,type}` (the upload response) or pasted links as a bare url or `{url, name}` — uploads and links may be mixed in one list. Max 10 in total. Links are stored as `{url, name}`. Hosted files are stored with name/size/type taken from our record, not from the request. Replaces the whole list; [] clears it. Omit to leave unchanged.")
    delivery_mode: DeliveryMode | None = None
    venue: EventVenue | dict | None = None
    meeting_link: str | None = None
    meeting_provider: MeetingProvider | None = None
    pricing_type: str | None = None
    price: str | None = None
    currency: str | None = None
    tax_class: str | None = Field(None, max_length=50, description="Tax class (GET /tax/classes): standard_product, reduced_product, professional_service, event_ticket, digital_service, tax_exempt, zero_rated")
    ticket_types: list | None = None
    capacity: str | None = None
    min_participants: str | None = None
    max_participants: str | None = None
    registration_open_at: datetime | None = None
    registration_close_at: datetime | None = None
    custom_fields: list | None = None
    custom_values: list[EventCustomValueInput] | list | None = Field(
        None,
        description="Update Super Admin custom Event field values",
    )
    sessions: list | None = Field(None, description="Replaces the whole agenda. Per session: `speaker_user_id` links the speaker's account; null removes the link; omitted keeps it while `speaker` is unchanged.")
    event_type: EventTypeInput | None = Field(
        None,
        description="Change the Event Type (see GET /api/v1/event-types; must be an existing, active key). Never "
                    "rewrites an already-configured 'modules' unless the persisted modules are incompatible with "
                    "the new type (422 in that case); null/omitted = no change.",
    )
    modules: EventModulesInput | None = Field(
        None,
        description="Module overrides, merged over the current configuration (unsent modules keep their value). "
                    "null/omitted = no change.",
    )
    meals: EventMealsInput | None = Field(
        None,
        description="Meal options. 'options' is the desired set of ACTIVE options: ids of retained options are kept, options "
                    "no longer listed are retired (active=false, never deleted). null/omitted = no change; unrelated updates "
                    "and modules updates never touch it.",
    )
    accommodation: EventAccommodationInput | None = Field(
        None,
        description="Accommodation options (Phase 2.7). 'options' is the desired set of ACTIVE options: ids of retained options "
                    "are kept, options no longer listed are retired (active=false, never deleted). null/omitted = no change; "
                    "unrelated updates and modules updates never touch it.",
    )
    status: EventStatus | None = None

    @field_validator("time_zone", mode="before")
    @classmethod
    def validate_time_zone(cls, value):
        # null / blank = "no change" (never stored as NULL); anything else must be a real IANA key.
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        if not is_valid_time_zone(value):
            raise ValueError(f"time_zone '{value}' is not a valid IANA time zone (e.g. 'America/New_York').")
        return value.strip()

    @model_validator(mode="after")
    def validate_pricing(self):
        if getattr(self, "pricing_type", None) == "free":
            self.price = None
            self.ticket_types = []
        elif getattr(self, "pricing_type", None) == "paid":
            # For update, we might only be updating partial fields, so we only validate if they are provided in this payload and cleared incorrectly.
            # But usually we'd require one of them if transitioning from free to paid.
            # We'll rely on the service layer to pull the existing DB record and do a full validation if needed,
            # or we enforce it here if price/ticket_types are explicitly set to None.
            pass
        return self

    def to_model_data(self) -> dict:
        data = self.model_dump(exclude_unset=True)
        data.pop("custom_values", None)  # handled by form configuration service
        if data.get("time_zone") is None:
            data.pop("time_zone", None)  # null/blank time_zone never overwrites the stored zone
        # Ownership is immutable through update: tenant_id is accepted in the body for
        # backward compatibility but is never applied to the Event.
        data.pop("tenant_id", None)
        # Configuration has partial-update semantics that need the current event; the service plans it.
        data.pop("event_type", None)
        data.pop("modules", None)
        data.pop("meals", None)  # needs the current event and modules: planned by the service
        data.pop("accommodation", None)  # likewise
        if "ticket_types" in data and data["ticket_types"] is not None:
            normalized_tt: list[dict] = []
            for raw in data["ticket_types"] or []:
                if isinstance(raw, dict):
                    d = dict(raw)
                else:
                    try:
                        d = raw.model_dump() if hasattr(raw, "model_dump") else dict(raw)
                    except Exception:
                        continue
                if not d.get("id"):
                    d["id"] = str(uuid.uuid4())
                normalized_tt.append(d)
            data["ticket_types"] = normalized_tt
        if "sessions" in data and data["sessions"] is not None:
            normalized: list[dict] = []
            for raw in data["sessions"] or []:
                s = dict(raw) if isinstance(raw, dict) else {}
                if not s.get("id"):
                    s["id"] = str(uuid.uuid4())
                sd = s.get("session_date")
                if hasattr(sd, "isoformat"):
                    s["session_date"] = sd.isoformat()
                elif sd is not None:
                    s["session_date"] = str(sd)
                normalized.append(s)
            def _key(x):
                return (str(x.get("session_date") or ""), str(x.get("start_time") or ""))
            data["sessions"] = sorted(normalized, key=_key)
        return data


class EventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    tenant_id: UUID | None = None
    enterprise_id: UUID | None = None
    location_id: UUID | None = None
    title: str | None = None
    description: str | None = None
    category: str | None = None
    subcategory: str | None = None
    tags: list | None = None
    organiser_name: str | None = None
    organiser_contact: str | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None
    duration_type: str | None = None
    time_zone: str | None = None
    registration_cutoff: datetime | None = None
    primary_image: str | None = None
    gallery_images: list | None = None
    videos: list | None = None
    documents: list | None = None
    delivery_mode: str | None = None
    delivery_mode_display: str | None = Field(None, description="In Person|Online|Hybrid")
    venue: dict | None = None
    meeting_link: str | None = None
    meeting_provider: str | None = None
    pricing_type: str | None = Field(None, description="Stored Event pricing type: free|paid")
    price: str | None = None
    currency: str | None = None
    tax_class: str | None = None
    ticket_types: list | None = Field(None, description=(
        "Configured tickets. On GET /events/{id} each also carries read-only inventory: sold_count, "
        "remaining_capacity (configured capacity minus sold; null = unlimited), sold_out (configured remaining is 0) "
        "and available_quantity = min(remaining_capacity, Event seats left) — null only when both are unlimited. "
        "Advisory only; checkout re-validates."
    ))
    default_ticket_type_id: str | None = Field(
        None,
        description=(
            "Backend-generated id to send as ticket_type_id (quote / checkout / walk-in) for a Base-Price-only "
            "Event. Present only while the Event can sell it (positive price, valid currency, no configured "
            "ticket types); null otherwise. Never invent one client-side."
        ),
    )
    capacity: str | None = None
    min_participants: str | None = None
    max_participants: str | None = None
    registration_open_at: datetime | None = None
    registration_close_at: datetime | None = None
    custom_fields: list | None = None
    custom_values: list | None = None
    form_configuration_id: UUID | None = None
    form_configuration_version_id: UUID | None = None
    sessions: list | None = None
    event_type: str | None = Field(
        None, description="Event Type key (see GET /api/v1/event-types). Events created before Phase 2.2 "
                          "(no stored type) resolve to 'other'."
    )
    modules: EventModules | None = Field(
        None,
        description="Effective module configuration: the stored modules, or — for events created before Phase 2.2 — "
                    "derived from what the event already does (never written back).",
    )
    meals: EventMeals | None = Field(
        None,
        description="Meal configuration (Phase 2.6). enabled mirrors modules.meals; options carry stable ids and an active flag "
                    "(retired options stay for history). Events with no meals resolve to enabled=false, options=[].",
    )
    accommodation: EventAccommodation | None = Field(
        None,
        description="Accommodation configuration (Phase 2.7). enabled mirrors modules.accommodation; options carry stable ids and "
                    "an active flag (retired options stay for history). Events with no accommodation resolve to enabled=false, options=[].",
    )
    status: str
    lifecycle_state: Literal["upcoming", "ongoing", "finished"] | None = Field(
        None, description="Backend-derived lifecycle state based on the event's start/end date and time zone. This does not modify the workflow status."
    )
    is_deleted: bool | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    requires_reapproval: bool | None = Field(None, description="Whether event needs re-approval after restoration")
    last_admin_notes: str | None = Field(None, description="Super Admin's latest reject/request-changes message")
    available_seats: int | None = Field(None, description="Available seats (capacity - confirmed)")
    is_full: bool | None = Field(None, description="Whether event is at capacity")
    registration_open: bool | None = Field(None, description="Whether registration window is open")

    @model_validator(mode="after")
    def mask_meeting_links(self):
        if self.meeting_link:
            self.meeting_link = "protected"
        
        if self.sessions:
            masked_sessions = []
            for s in self.sessions:
                s_dict = dict(s) if isinstance(s, dict) else s.model_dump() if hasattr(s, "model_dump") else s
                if s_dict.get("meeting_link"):
                    s_dict["meeting_link"] = "protected"
                masked_sessions.append(s_dict)
            self.sessions = masked_sessions
            
        return self


class EventListItemResponse(EventResponse):
    approved_reviews: int = Field(0, description="Number of approved reviews of this event (the ones in GET /events/{id}/reviews). 0 when there are none.")
    average_rating: float | None = Field(None, description="Mean of the approved reviews' ratings, rounded to 2 decimals. null when there are none - show \"No ratings yet\", never 0.0.")
    registration_status: bool = Field(False, description="True while the signed-in caller has a live registration (confirmed or attended) for this event. Always false for an anonymous request. (On the event detail, `registration_status` is the status text.)")
    is_wishlisted: bool = Field(False, description="True while the signed-in caller has saved this event to their wishlist. Always false for an anonymous request.")


class EventDetailResponse(EventResponse):
    enterprise_name: str | None = Field(None, description="Owning enterprise short name.")
    is_registered: bool = Field(False, description="True while the signed-in caller has a live registration (confirmed or attended). Always false for an anonymous request.")
    registration_status: str | None = Field(None, description="The signed-in caller's own registration status: confirmed|cancelled|attended|no_show|null (never registered, or anonymous request).")
    is_wishlisted: bool = Field(False, description="True while the signed-in caller has saved this event to their wishlist. Always false for an anonymous request.")

    model_config = ConfigDict(from_attributes=True)


class EventPaginatedResponse(PaginatedResponse[EventListItemResponse]):
    pass


class EventWishlistItemResponse(BaseModel):
    id: str = Field(..., description="The wishlist entry id.")
    event_id: str
    title: str | None = None
    primary_image: str | None = None
    price: str | None = Field(None, description="As stored on the event, for example \"100.00\". null when the event has no price.")
    currency: str | None = None
    pricing_type: str | None = Field(None, description="free | paid ...")
    start_at: str | None = Field(None, description="The event's start as a UTC instant, e.g. 2026-10-21T07:00:00Z. Show it in `time_zone` if you want the event's own clock.")
    end_at: str | None = Field(None, description="The event's end as a UTC instant.")
    time_zone: str | None = Field(None, description="The event's IANA time zone, e.g. Asia/Kolkata.")
    delivery_mode: str | None = None
    enterprise_name: str | None = None
    location: str | None = Field(None, description="The venue city (or venue name, or the business location); null for an online event with none.")
    average_rating: float | None = Field(None, description="Mean of the approved reviews, 2 decimals. null when there are none.")
    reviews_count: int = 0
    added_at: str = Field(..., description="When it was saved, UTC with a Z.")
    status: str | None = Field(None, description="The event's status. The list only holds events the caller can still see.")


class EventStatusUpdate(BaseModel):
    status: EventStatus = Field(..., description="Target status")
    reason: str | None = Field(None, description="Reason for status change")


class EventRegistrationCreate(BaseModel):
    participant_name: str = Field(..., description="Participant name")
    participant_email: str = Field(..., description="Participant email")
    custom_fields: dict | None = Field(None, description="Custom fields / participant questions")
    ticket_type_id: str | None = None
    group_size: int | None = Field(None, ge=1, description="Group size for group registration (1=individual)")
    group_members: list[dict] | None = Field(None, description="List of {name, email} for group members")
    meal_selections: list[MealId] | None = Field(
        None, max_length=MAX_SELECTIONS,
        description="Meal option ids from the event's meals configuration (Phase 2.6). Optional; only allowed when the event "
                    "has meals enabled. Applies to the registrant (not to group members).",
    )

    accommodation_selections: list[AccommodationId] | None = Field(
        None, max_length=MAX_SELECTIONS,
        description="Accommodation option ids from the event's accommodation configuration (Phase 2.7). Optional; only allowed "
                    "when the event has accommodation enabled. Applies to the registrant (not to group members).",
    )

    @field_validator("meal_selections")
    @classmethod
    def _no_duplicate_meals(cls, values):
        return reject_duplicate_selections(values)

    @field_validator("accommodation_selections")
    @classmethod
    def _no_duplicate_accommodation(cls, values):
        return reject_duplicate_accommodation_selections(values)


SPEAKER_USER_ID = "The speaker's global user id (`userId` from the tenant member list, not the membership `id`). Must be an active provider, staff member or admin of the business that owns the event."


class EventSessionCreate(BaseModel):
    session_date: date = Field(..., description="Session date (YYYY-MM-DD), must be within Event start_date..end_date", examples=["2026-09-02"])
    title: str
    description: str | None = Field(None, description="Session description / agenda information")
    speaker: str | None = Field(None, description="Speaker name shown to people. Filled from the account when speaker_user_id is sent without it.")
    speaker_user_id: UUID | None = Field(None, description=SPEAKER_USER_ID)
    speaker_bio: str | None = Field(None, description="Short information about the speaker")
    start_time: str | None = None
    end_time: str | None = None
    location: str | None = None
    meeting_link: str | None = None


class EventSessionUpdate(BaseModel):
    session_date: date | None = Field(None, description="Session date (YYYY-MM-DD)")
    title: str | None = None
    description: str | None = Field(None, description="Session description / agenda information")
    speaker: str | None = Field(None, description="Speaker name. A different name sent without speaker_user_id removes the account link.")
    speaker_user_id: UUID | None = Field(None, description=SPEAKER_USER_ID + " null removes the link; omit to leave it.")
    speaker_bio: str | None = Field(None, description="Short information about the speaker")
    start_time: str | None = None
    end_time: str | None = None
    location: str | None = None
    meeting_link: str | None = None


class EventSessionResponse(BaseModel):
    id: str
    session_date: date | None = None
    title: str
    description: str | None = None
    speaker: str | None = None
    speaker_user_id: str | None = None
    speaker_bio: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    location: str | None = None
    meeting_link: str | None = None

    @model_validator(mode="after")
    def mask_meeting_link(self):
        if self.meeting_link:
            self.meeting_link = "protected"
        return self


class EventSessionMeetingLinkResponse(BaseModel):
    event_id: str
    session_id: str
    meeting_provider: str | None = None
    meeting_link: str | None = None


class EventCheckInRequest(BaseModel):
    registration_id: UUID | None = Field(None, description="Registration ID to check in")
    qr_code: str | None = Field(None, description="QR code scanned from participant badge")
    session_id: str | None = Field(None, description="Optional: specific session ID for per-session attendance")
    method: str | None = Field("manual", description="Check-in method: manual, qr_code, nfc")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "registration_id": "550e8400-e29b-41d4-a716-446655440000",
                "qr_code": None,
                "session_id": "session_123",
                "method": "manual"
            }
        }
    )


class EventCheckInResponse(BaseModel):
    message: str
    registration_id: UUID
    participant_name: str | None = None
    participant_email: str | None = None
    status: str
    checked_in_at: str | None = None
    session_id: str | None = None


class EventAttendanceItem(BaseModel):
    registration_id: UUID
    participant_name: str
    participant_email: str
    status: str
    checked_in_at: str | None = None
    checked_in_by: UUID | None = None
    checked_out_at: str | None = None
    session_id: str | None = None
    ticket_type_id: str | None = None


class EventAttendanceResponse(BaseModel):
    event_id: UUID
    total_registered: int
    total_attended: int
    total_no_show: int
    attendance_by_session: dict[str, dict] | None = None
    participants: list[EventAttendanceItem]


class EventUncheckInRequest(BaseModel):
    registration_id: UUID | None = Field(None, description="Registration ID to uncheck")
    qr_code: str | None = Field(None, description="QR code of registration to uncheck")
    reason: str | None = Field(None, description="Reason for undoing check-in")


class EventUncheckInResponse(BaseModel):
    message: str
    registration_id: UUID
    participant_name: str | None = None
    participant_email: str | None = None
    status: str
    restored_to: str


class EventCheckOutRequest(BaseModel):
    registration_id: UUID | None = Field(None, description="Registration ID to check out")
    qr_code: str | None = Field(None, description="QR code of registration to check out")
    session_id: str | None = Field(None, description="Optional: specific session ID for per-session check-out")


class EventCheckOutResponse(BaseModel):
    message: str
    registration_id: UUID
    participant_name: str | None = None
    participant_email: str | None = None
    status: str
    checked_in_at: str | None = None
    checked_out_at: str | None = None
    session_id: str | None = None


class EventQRValidateResponse(BaseModel):
    valid: bool
    registration_id: UUID | None = None
    participant_name: str | None = None
    participant_email: str | None = None
    status: str | None = None
    event_id: UUID | None = None
    event_title: str | None = None
    ticket_type_id: str | None = None
    message: str


class EventAnnouncementCreate(BaseModel):
    title: str | None = None
    message: str = Field(..., description="Announcement message")
    recipient_type: str = Field("all", description="all|registered|specific")
    channels: list[str] | None = Field(
        None,
        description="in_app|push|email|sms. Leave it out to send in the app AND by email (walk-in attendees usually "
                    "have no app account, so email is how they are reached). Only the channels you list are used.",
    )
    metadata: dict | None = Field(None, description="Additional metadata")


class EventAnnouncementResponse(BaseModel):
    id: str
    event_id: UUID
    sent_by: str | None = None
    recipient_count: int
    sent_count: int | None = Field(None, description="People reached by at least one channel (an email the mail server accepted, or an app account found)")
    delivery_summary: str | None = Field(None, description="One sentence saying what really happened")
    channels: list[str] | None = None
    email_requested: bool | None = None
    emailed: int | None = Field(None, description="Emails the mail server accepted")
    failed: int | None = None
    skipped: int | None = Field(None, description="Registrations with no valid email address")
    by_source: dict | None = Field(None, description="The same counts split into online and walk_in")
    failures: list[dict] | None = Field(None, description="Who was not emailed and why")
    smtp_configured: bool | None = None
    created_at: str
    title: str | None = None
    message: str


class EventReportType(str, enum.Enum):
    registration = "registration"
    attendance = "attendance"
    feedback = "feedback"
    revenue = "revenue"


class EventReportResponse(BaseModel):
    event_id: UUID
    type: EventReportType
    data: dict


class EventSummaryResponse(BaseModel):
    total_events: int
    by_status: dict[str, int]
    by_category: dict[str, int]
    by_delivery_mode: dict[str, int]
    upcoming_events: int
    past_events: int
    total_registrations: int
    total_attended: int
    average_rating: float | None = None


# --- EventCategory CRUD schemas ---

class EventCategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100, description="Category name")
    parent_id: UUID | None = Field(None, description="Parent category ID (for subcategories)")
    description: str | None = Field(None, description="Category description")


class EventCategoryUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100, description="Category name")
    description: str | None = Field(None, description="Category description")


class EventCategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    parent_id: UUID | None = None
    description: str | None = None
    created_at: datetime | None = None


# --- Waitlist / Feedback / Announcement standardised schemas ---

class EventWaitlistResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event_id: UUID
    participant_name: str
    participant_email: str
    created_at: datetime | None = None


class EventFeedbackResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    event_id: UUID
    participant_email: str | None = None
    form_id: str | None = None
    answers: dict | None = None
    rating: str | None = None
    comment: str | None = None
    is_review: bool = False
    moderation_status: str = "pending"
    created_at: datetime | None = None

    moderation_reason: str | None = Field(None, exclude=True)

    @computed_field(description="The same as moderation_status: approved | pending | rejected | deleted")
    @property
    def status(self) -> str:
        return self.moderation_status or "pending"

    @computed_field(description="Why a Super Admin rejected, held back (pending) or deleted this review. null otherwise")
    @property
    def reason(self) -> str | None:
        from app.services.review_common import shown_reason

        return shown_reason(self.moderation_status, self.moderation_reason)

    @computed_field(description="What the customer sees: Approved | Waiting for Approval | Not Approved | Deleted")
    @property
    def status_label(self) -> str:
        from app.services.review_common import status_label

        return status_label(self.moderation_status)

    @computed_field(description="True only for an approved review")
    @property
    def is_public(self) -> bool:
        return self.moderation_status == "approved"

    @computed_field(description="The edit form's button: Resubmit Review for a rejected review, else Save Changes")
    @property
    def edit_label(self) -> str:
        from app.services.review_common import edit_label

        return edit_label(self.moderation_status)


# --- Batch Check-in ---

class EventBatchCheckInItem(BaseModel):
    registration_id: UUID | None = Field(None, description="Registration ID")
    qr_code: str | None = Field(None, description="QR code")
    session_id: str | None = Field(None, description="Optional session ID")


class EventBatchCheckInRequest(BaseModel):
    participants: list[EventBatchCheckInItem] = Field(..., min_length=1, description="List of participants to check in")


class EventBatchCheckInPreviewItem(BaseModel):
    registration_id: UUID = Field(..., description="Registration ID")
    participant_name: str = Field(..., description="Participant full name")
    participant_email: str = Field(..., description="Participant email")
    status: str = Field(..., description="Current registration status: confirmed|attended|cancelled|no_show")
    qr_code: str | None = Field(None, description="QR code for scanning")
    session_id: str | None = Field(None, description="Session ID if attendance is per-session")
    ticket_type_id: str | None = Field(None, description="Ticket type ID")
    checked_in_at: str | None = Field(None, description="ISO datetime when checked in, null if not yet")
    checked_out_at: str | None = Field(None, description="ISO datetime when checked out, if any")
    can_check_in: bool = Field(..., description="Eligibility: true if status==confirmed and not yet attended/cancelled")
    eligibility_reason: str = Field(..., description="Human-readable reason for eligibility, e.g. 'Ready to check in' or 'Already attended'")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "registration_id": "668fc81f-1f86-4f7e-bfb7-179082b88e3a",
                "participant_name": "Attendance Test Participant",
                "participant_email": "attendance-test-participant@example.com",
                "status": "confirmed",
                "qr_code": "5B652615",
                "session_id": None,
                "ticket_type_id": "asdsda",
                "checked_in_at": None,
                "checked_out_at": None,
                "can_check_in": True,
                "eligibility_reason": "Ready to check in",
            }
        }
    )


class EventBatchCheckInResultItem(BaseModel):
    registration_id: UUID
    participant_name: str | None = None
    participant_email: str | None = None
    status: str
    checked_in_at: str | None = None
    message: str


class EventBatchCheckInResponse(BaseModel):
    total: int
    succeeded: int
    failed: int
    results: list[EventBatchCheckInResultItem]


# --- Event Templates (explicit schemas for OpenAPI) ---
class EventTemplateUpdateRequest(BaseModel):
    configuration_id: UUID | None = None
    configuration_version_id: UUID | None = None
    name: str | None = Field(None, min_length=1, max_length=255, description="New template name")
    template_data: dict | None = Field(None, description="New template_data (Event draft JSON). enterprise_id is ignored on update.")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {"name": "New Name", "template_data": {"title": "Updated Event", "category": "Fitness & Wellness"}}
        }
    )


class EventTemplateCreateRequest(BaseModel):
    configuration_id: UUID | None = Field(None, description="Source form provenance, never used to select the new Event form")
    configuration_version_id: UUID | None = Field(None, description="Source form version for compatibility mapping")
    tenant_id: UUID | None = Field(None, description="Tenant ID (from /tenant/me). Required when auth token lacks tenant claim; validated against auth user if both present.")
    enterprise_id: UUID | None = Field(None, description="Optional Enterprise ID. If supplied, tenant_id is derived as Enterprise.tenant_id if tenant_id absent.")
    name: str = Field(..., min_length=1, max_length=255, description="Template name")
    template_data: dict = Field(..., description="Reusable values: {core_values: {}, custom_values: [{field_id or stable_key, value}], composites: {}}. Legacy flat Event JSON remains supported. Apply maps to the current active form.")

    model_config = ConfigDict(
        json_schema_extra={
            "example": {"tenant_id": "550e8400-e29b-41d4-a716-446655440000", "name": "Wellness Template", "template_data": {"title": "Wellness Summit 2026", "category": "Fitness & Wellness"}}
        }
    )


class EventTemplateResponse(BaseModel):
    configuration_id: UUID | None = None
    configuration_version_id: UUID | None = None
    id: UUID
    tenant_id: UUID | None = None
    enterprise_id: UUID | None = None
    name: str
    template_data: dict
    created_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)


class EventTemplateApplyRequest(BaseModel):
    tenant_id: UUID | None = Field(None, description="Tenant ID (from /tenant/me). If supplied, must belong to authenticated user; else derived from template or auth.")
    enterprise_id: UUID | None = Field(None, description="Optional Enterprise ID to attach to new Event. If omitted, new Event keeps tenant ownership with enterprise_id=null.")

    model_config = ConfigDict(json_schema_extra={"example": {}})


class EventTemplateDeleteResponse(BaseModel):
    message: str = Field(..., examples=["Template deleted"])


# ---- Event Order Status & Refund Approval ----

class EventOrderStatusUpdate(BaseModel):
    status: str = Field(..., description="New status: confirmed|cancelled|completed")
    reason: str | None = Field(None, description="Reason for status change")

class EventRefundApproveRequest(BaseModel):
    action: str = Field(..., description="approve|reject")
    reason: str | None = Field(None, description="Reason for approval/rejection")


# ---- Super Admin Approval Actions ----

class EventAdminActionRequest(BaseModel):
    """Request body for Super Admin reject / request-changes actions."""
    reason: str = Field(..., min_length=1, max_length=2000, description="Reason or message from Super Admin (required)")
    notes: str | None = Field(None, description="Internal notes (not shown to enterprise)")

    model_config = ConfigDict(json_schema_extra={"example": {"reason": "Please add venue details and seating capacity"}})


class EventAdminActionResponse(BaseModel):
    """Response after Super Admin reject / request-changes."""
    event_id: UUID
    previous_status: str
    new_status: str
    reason: str | None = None
    message: str

    model_config = ConfigDict(from_attributes=True)


class EventAdminNotesResponse(BaseModel):
    """Enterprise-facing response showing Super Admin notes on an event."""
    event_id: UUID
    title: str
    status: str
    last_admin_notes: str | None = None
    admin_notes_updated_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)
