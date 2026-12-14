"""Provider patient insights: three levels of detail, the patient list and history, and who may see what."""
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import pytest

from app.api.v1.endpoints import provider_dashboard as dashboard_endpoints
from app.models.chat_model import Conversation
from app.models.service_booking_model import ServiceBooking
from app.models.service_model import ServiceReview
from tests.test_service_bookings import person, w  # noqa: F401

PR = "/api/v1/providers/me"


@pytest.fixture
def ix(w):  # noqa: F811
    for model in (ServiceReview, Conversation):
        model.__table__.create(bind=w.db.get_bind(), checkfirst=True)
    w.client.app.include_router(dashboard_endpoints.router, prefix="/api/v1/providers")
    w.service = w.make_service("Coaching")
    w.other_service = w.make_service("Physio", provider=False, provider_user_id=UUID(w.people.other_coach["id"]), provider_name="Coach Sam")
    return w


def add(ix, patient, days_ago, status="completed", service=None, hour=10, **extra):
    service = service or ix.service
    start = (datetime.utcnow() - timedelta(days=days_ago)).replace(hour=hour, minute=0, second=0, microsecond=0)
    values = dict(tenant_id=ix.tenant, enterprise_id=ix.ent.id, service_id=service.id, provider_user_id=service.provider_user_id, customer_user_id=UUID(patient["id"]) if patient else None,
                  customer_name=patient["name"] if patient else "Walk In", customer_email=None if patient else "walkin@example.test", delivery_mode="in_person", starts_at=start,
                  ends_at=start + timedelta(hours=1), time_zone="Asia/Kolkata", status=status, payment_status="paid", amount=500.0, currency="INR", reference="SB-" + uuid4().hex[:10].upper())
    values.update(extra)
    ix.db.add(ServiceBooking(**values))
    ix.db.commit()


def seed(ix):
    p, r = ix.people.priya, ix.people.ravi
    add(ix, p, 60)                       # Priya's first visit is before the 30-day window: she is returning
    add(ix, p, 5)
    add(ix, p, 3, status="no_show")
    add(ix, r, 4)                        # Ravi's first visit is in the window: new
    add(ix, r, 2, status="cancelled")
    add(ix, r, 1, hour=15)
    add(ix, None, 6)                     # booked by staff for someone with no account
    add(ix, p, 4, service=ix.other_service)                              # a different provider's patient visit (same tenant)


def test_summary_standard_and_detailed_add_detail_one_level_at_a_time(ix):
    seed(ix)
    coach = ix.as_user(ix.people.coach)
    summary = coach.get(f"{PR}/insights", params={"level": "summary"}).json()
    assert summary["level"] == "summary" and summary["patients"] == {"total": 2, "new": 1, "returning": 1, "without_account": 1}
    assert summary["appointments"] == {"booked": 6, "completed": 4, "no_show": 1, "cancelled": 1, "completion_rate": 0.8, "no_show_rate": 0.2, "free_consultations": 0}
    assert summary["repeat_patients"] == {"with_a_completed_visit": 2, "with_two_or_more": 1, "repeat_rate": 0.5}
    assert "by_service" not in summary or summary["by_service"] is None
    standard = coach.get(f"{PR}/insights").json()
    assert standard["level"] == "standard" and standard["by_service"] == [{"service": "Coaching", "completed": 4}] and standard["by_status"]["cancelled"] == 1
    assert sum(d["appointments"] for d in standard["by_weekday"]) == 5 and standard["trend"]["bucket"] == "day" and len(standard["trend"]["points"]) >= 4
    assert standard["earned_by_currency"] == [{"currency": "INR", "amount": 2000.0}] and standard["top_patients"] is None
    detailed = coach.get(f"{PR}/insights", params={"level": "detailed"}).json()
    assert [(t["name"], t["completed"]) for t in detailed["top_patients"]] == [("Ravi Kumar", 2), ("Priya Sharma", 2)]


def test_a_longer_period_is_charted_by_week_and_bad_input_is_refused(ix):
    seed(ix)
    year = ix.as_user(ix.people.coach).get(f"{PR}/insights", params={"days": 90}).json()
    assert year["trend"]["bucket"] == "week" and (year["patients"]["new"], year["patients"]["returning"]) == (2, 0)
    coach = ix.as_user(ix.people.coach)
    assert coach.get(f"{PR}/insights", params={"days": 3}).status_code == 422
    assert coach.get(f"{PR}/insights", params={"level": "everything"}).status_code == 422
    assert coach.get(f"{PR}/insights", params={"timezone": "Mars/Base"}).json()["detail"]["code"] == "INVALID_TIMEZONE"


def test_a_provider_sees_only_their_patients_an_admin_sees_the_business_and_others_nothing(ix):
    seed(ix)
    mine = ix.as_user(ix.people.coach).get(f"{PR}/patients").json()
    assert [(p["name"], p["completed"], p["no_show"], p["upcoming"]) for p in mine["items"]] == [("Ravi Kumar", 2, 0, 0), ("Priya Sharma", 2, 1, 0)]
    assert [i["paid_by_currency"] for i in mine["items"]] == [[{"currency": "INR", "amount": 1000.0}]] * 2 and mine["total"] == 2
    sam = ix.as_user(ix.people.other_coach).get(f"{PR}/patients").json()
    assert [p["name"] for p in sam["items"]] == ["Priya Sharma"]
    admin = ix.as_user(ix.people.admin).get(f"{PR}/insights", params={"level": "summary"}).json()
    assert admin["patients"]["total"] == 2 and admin["appointments"]["completed"] == 5
    assert ix.as_user(ix.people.other_admin).get(f"{PR}/patients").json()["total"] == 0
    for user in (ix.people.priya, ix.people.root):
        assert ix.as_user(user).get(f"{PR}/insights").status_code == 403 and ix.as_user(user).get(f"{PR}/patients").status_code == 403


def test_patient_search_and_history(ix):
    seed(ix)
    coach = ix.as_user(ix.people.coach)
    assert [p["name"] for p in coach.get(f"{PR}/patients", params={"q": "rav"}).json()["items"]] == ["Ravi Kumar"]
    assert coach.get(f"{PR}/patients", params={"page_size": 1, "page": 2}).json()["items"][0]["name"] == "Priya Sharma"
    history = coach.get(f"{PR}/patients/{ix.people.priya['id']}").json()
    assert history["name"] == "Priya Sharma" and history["completed"] == 2 and [a["status"] for a in history["appointments"]] == ["no_show", "completed", "completed"]
    assert history["appointments"][0]["service"] == "Coaching" and history["appointments"][0]["amount"] == 500.0
    assert coach.get(f"{PR}/patients/{uuid4()}").json()["detail"]["code"] == "PATIENT_NOT_FOUND"
    sam = ix.as_user(ix.people.other_coach)
    assert [a["service"] for a in sam.get(f"{PR}/patients/{ix.people.priya['id']}").json()["appointments"]] == ["Physio"]          # only Sam's own appointments with her
    assert sam.get(f"{PR}/patients/{ix.people.ravi['id']}").status_code == 404
    assert ix.as_user(ix.people.other_admin).get(f"{PR}/patients/{ix.people.priya['id']}").status_code == 404
