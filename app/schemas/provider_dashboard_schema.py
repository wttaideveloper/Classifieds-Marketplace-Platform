from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class NextAppointment(BaseModel):
    id: UUID
    reference: str | None = None
    service_name: str | None = None
    customer_name: str | None = None
    starts_at: datetime
    ends_at: datetime
    delivery_mode: str
    status: str
    free_consultation: bool = False


class Appointments(BaseModel):
    today: int
    next_7_days: int
    waiting_for_payment: int
    cancellation_requests: int
    reschedule_requests: int
    next: list[NextAppointment]


class Earned(BaseModel):
    currency: str
    amount: float


class Last30Days(BaseModel):
    booked: int
    completed: int
    cancelled: int
    no_show: int
    earned_by_currency: list[Earned] = Field(description="Paid bookings, one row per currency; currencies are never added together")


class ServiceCounts(BaseModel):
    active: int
    total: int


class ReviewCounts(BaseModel):
    average_rating: float | None = None
    approved: int
    awaiting_moderation: int


class MessageCounts(BaseModel):
    open_conversations: int
    unread_notifications: int


class ProviderDashboard(BaseModel):
    scope: str = Field(description="provider = my own work; enterprise = the whole business")
    time_zone: str
    generated_at: datetime
    appointments: Appointments
    last_30_days: Last30Days
    services: ServiceCounts
    reviews: ReviewCounts
    messages: MessageCounts


# ---------------------------------------------------------------- patient insights

class PatientCounts(BaseModel):
    total: int = Field(description="Different people with a booking in the period (cancelled and expired ones left out)")
    new: int = Field(description="Their first appointment with this provider is in the period")
    returning: int
    without_account: int = Field(description="Bookings made for someone with no account: counted separately, not in the totals above")


class AppointmentCounts(BaseModel):
    booked: int
    completed: int
    no_show: int
    cancelled: int
    completion_rate: float | None = Field(None, description="completed / (completed + no-show); null when none ended")
    no_show_rate: float | None = None
    free_consultations: int


class RepeatCounts(BaseModel):
    with_a_completed_visit: int
    with_two_or_more: int
    repeat_rate: float | None = None


class PatientRow(BaseModel):
    patient_id: UUID
    name: str | None = None
    completed: int
    upcoming: int
    no_show: int
    cancelled: int
    first_visit: datetime | None = None
    last_visit: datetime | None = None
    next_appointment: datetime | None = None
    free_consultations: int
    paid_by_currency: list[Earned]


class PatientPage(BaseModel):
    items: list[PatientRow]
    total: int
    page: int
    page_size: int


class PatientAppointment(BaseModel):
    id: UUID
    reference: str | None = None
    service: str | None = None
    starts_at: datetime
    status: str
    payment_status: str
    amount: float
    currency: str | None = None
    delivery_mode: str
    free_consultation: bool


class PatientHistory(PatientRow):
    appointments: list[PatientAppointment]


class ProviderInsights(BaseModel):
    level: str = Field(description="summary | standard | detailed: what is included")
    days: int
    time_zone: str
    generated_at: datetime
    patients: PatientCounts
    appointments: AppointmentCounts
    repeat_patients: RepeatCounts
    by_status: dict[str, int] | None = Field(None, description="standard and detailed")
    by_service: list[dict] | None = Field(None, description="standard and detailed: completed appointments per service, top 10")
    by_weekday: list[dict] | None = Field(None, description="standard and detailed: appointments per weekday in `time_zone`")
    by_hour: list[dict] | None = Field(None, description="standard and detailed: appointments per hour of day in `time_zone`")
    trend: dict | None = Field(None, description="standard and detailed: `{bucket: day|week, points: [{start, booked, completed}]}`; weekly when days > 31")
    earned_by_currency: list[Earned] | None = Field(None, description="standard and detailed: never added across currencies")
    top_patients: list[PatientRow] | None = Field(None, description="detailed only: the 10 patients seen most often")
