"""GET /api/v1/calendar: Service appointments, Event sessions and Training live sessions in one role-scoped feed."""
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest

from app.models.event_aux_models import EventOrder, EventRegistration
from app.models.event_model import Event
from app.models.training_model import Training, TrainingEnrolment, TrainingLiveSession
from tests.test_service_bookings import book, w  # noqa: F401

CAL = "/api/v1/calendar"


@pytest.fixture
def cal(w):  # noqa: F811
    from app.api.v1.endpoints import unified_calendar as endpoint

    for model in (Event, EventRegistration, EventOrder, Training, TrainingEnrolment, TrainingLiveSession):
        model.__table__.create(bind=w.db.get_bind(), checkfirst=True)
    w.client.app.include_router(endpoint.router, prefix=CAL)
    return w


def day_of(iso: str) -> str:
    return iso[:10]


def feed(w, user, day, **params):  # noqa: F811
    return w.as_user(user).get(CAL, params={"date_from": day, "date_to": day, "timezone": "Asia/Kolkata", **params})


def seed(w):  # noqa: F811
    """A one-to-one appointment, a group slot with two bookings, an event with two sessions (one that day), and a training live session."""
    solo = book(w, w.people.priya, w.make_service(name="Physio"), hour=10).json()
    group_service = w.make_service(name="Group Yoga", max_participants=5)
    book(w, w.people.priya, group_service, hour=11)
    book(w, w.people.ravi, group_service, hour=11)
    day = day_of(solo["starts_at"])
    when = datetime.fromisoformat(day)
    event = Event(tenant_id=w.tenant, enterprise_id=w.ent.id, title="Wellness Week", description="", category="Wellness", start_date=when, end_date=when + timedelta(days=2),
                  time_zone="Asia/Kolkata", delivery_mode="in_person", pricing_type="free", ticket_types=[], status="published", capacity="40", organiser_name="Calm Clinic",
                  sessions=[{"id": "s1", "title": "Opening Talk", "session_date": day, "start_time": "14:00", "end_time": "15:00"},
                            {"id": "s2", "title": "Closing", "session_date": (when + timedelta(days=2)).date().isoformat(), "start_time": "14:00", "end_time": "15:00"}])
    other_event = Event(tenant_id=w.other_tenant, enterprise_id=w.other_ent.id, title="Elsewhere", description="", category="x", start_date=when + timedelta(hours=9),
                        end_date=when + timedelta(hours=10), time_zone="Asia/Kolkata", delivery_mode="in_person", pricing_type="free", ticket_types=[],
                        status="published", sessions=[])
    training = Training(tenant_id=w.tenant, enterprise_id=w.ent.id, title="Mindful Leadership", category="Wellness", status="published", capacity="10",
                        delivery_mode="online", time_zone="Asia/Kolkata", instructor_id=UUID(w.people.coach["id"]), instructor_name="Coach Alex",
                        sections=[], assessments=[], assignments=[], moderation_history=[])
    w.db.add_all([event, other_event, training])
    w.db.flush()
    w.db.add_all([EventRegistration(event_id=event.id, participant_name="A", participant_email="a@example.test", status="confirmed", qr_code=uuid4().hex[:12]),
                  EventRegistration(event_id=event.id, participant_name="B", participant_email="b@example.test", status="cancelled", qr_code=uuid4().hex[:12]),
                  TrainingEnrolment(training_id=training.id, participant_name="L", participant_email="l@example.test", status="enrolled", qr_code=uuid4().hex[:12]),
                  TrainingEnrolment(training_id=training.id, participant_name="M", participant_email="m@example.test", status="pending_payment", qr_code=uuid4().hex[:12]),
                  TrainingLiveSession(training_id=training.id, title="Live Q&A", scheduled_at=when + timedelta(hours=17), duration_minutes="45")])
    w.db.commit()
    return day, solo, event, training


def test_the_enterprise_admin_sees_every_module_with_attendee_counts(cal):
    day, solo, event, training = seed(cal)
    body = feed(cal, cal.people.admin, day).json()
    kinds = [i["kind"] for i in body["items"]]
    assert body["scope"] == "business" and sorted(kinds) == ["event_session", "service_appointment", "service_group_slot", "training_session"]
    by_kind = {i["kind"]: i for i in body["items"]}
    appt = by_kind["service_appointment"]
    assert appt["id"] == f"service_booking:{solo['id']}" and appt["customer_name"] == "Priya Sharma" and appt["attendees"]["registered"] == 1 and appt["reference"]
    slot = by_kind["service_group_slot"]
    assert slot["attendees"] == {"registered": 2, "capacity": 5, "pending_payment": 0, "available": 3} and len(slot["booking_ids"]) == 2
    session = by_kind["event_session"]
    assert session["title"] == "Opening Talk" and session["subtitle"] == "Wellness Week" and session["starts_at"].startswith(f"{day}T14:00")
    assert session["attendees"]["registered"] == 1 and session["attendees"]["capacity"] == 40                      # the cancelled registration is not counted
    live = by_kind["training_session"]
    assert live["attendees"] == {"registered": 1, "capacity": 10, "pending_payment": 1, "available": 8} and live["provider_name"] == "Coach Alex"
    assert live["meeting"]["online"] is True and live["meeting"]["link_ready"] is False
    assert [i["starts_at"] for i in body["items"]] == sorted(i["starts_at"] for i in body["items"])              # in time order
    assert {l["key"] for l in body["legend"]} >= {"confirmed", "pending_payment", "scheduled", "cancelled"}
    assert [i["kind"] for i in feed(cal, cal.people.admin, day, modules="event,training").json()["items"]] == ["event_session", "training_session"]


def test_a_provider_sees_only_what_is_assigned_to_them(cal):
    day, solo, event, training = seed(cal)
    mine = feed(cal, cal.people.coach, day).json()
    assert mine["scope"] == "assigned" and {i["module"] for i in mine["items"]} == {"service", "training"}       # no events: they have no assigned Provider
    assert feed(cal, cal.people.other_coach, day).json()["items"] == []


def test_other_businesses_customers_and_the_platform(cal):
    day, *_ = seed(cal)
    other = feed(cal, cal.people.other_admin, day).json()["items"]
    assert [i["title"] for i in other] == ["Elsewhere"]
    assert feed(cal, cal.people.priya, day).status_code == 403
    platform = feed(cal, cal.people.root, day).json()
    assert platform["scope"] == "platform" and "Elsewhere" in [i["title"] for i in platform["items"]]
    assert all(i["enterprise_id"] == str(cal.ent.id) for i in feed(cal, cal.people.root, day, tenant_id=str(cal.tenant)).json()["items"])


def test_the_range_and_time_zone_are_checked(cal):
    too_long = cal.as_user(cal.people.admin).get(CAL, params={"date_from": "2026-12-01", "date_to": "2027-03-01"})
    assert too_long.status_code == 422 and too_long.json()["detail"]["code"] == "RANGE_TOO_LONG"
    bad = cal.as_user(cal.people.admin).get(CAL, params={"date_from": "2026-12-01", "date_to": "2026-12-01", "timezone": "Mars/Base"})
    assert bad.json()["detail"]["code"] == "INVALID_TIMEZONE"
