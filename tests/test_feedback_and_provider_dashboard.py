"""Feedback, suggestions and defect reports, and the provider dashboard. Real routes on an in-memory database."""
from datetime import timedelta
from uuid import uuid4

import pytest

from app.api.v1.endpoints import feedback as feedback_endpoints
from app.api.v1.endpoints import provider_dashboard as dashboard_endpoints
from app.core.config import settings
from app.models.chat_model import Conversation
from app.models.feedback_model import FeedbackEvent, FeedbackItem
from app.models.service_booking_model import ServiceBooking
from app.models.service_model import ServiceReview
from app.services import feedback_service
from tests.test_service_bookings import API as BOOKINGS, book, person, w  # noqa: F401

FB = "/api/v1/feedback"
DASH = "/api/v1/providers/me/dashboard"


@pytest.fixture
def fx(w, monkeypatch):  # noqa: F811
    for model in (FeedbackItem, FeedbackEvent, ServiceReview, Conversation):
        model.__table__.create(bind=w.db.get_bind(), checkfirst=True)
    w.client.app.include_router(feedback_endpoints.router, prefix=FB)
    w.client.app.include_router(dashboard_endpoints.router, prefix="/api/v1/providers")
    w.told = []
    monkeypatch.setattr(feedback_service, "_notify", lambda db, ids, title, message, item, tenant_id=None: w.told.append((list(ids), title, message)))
    monkeypatch.setattr("app.services.event_notification_service.resolve_platform_admin_user_ids", lambda token=None: [__import__("uuid").UUID(w.people.root["id"])])
    return w


def report(fx, user, **extra):
    body = {"kind": "defect", "title": "Cannot reschedule", "description": "Tapping Reschedule does nothing", **extra}
    return fx.as_user(user).post(FB, json=body)


# ---------------------------------------------------------------- feedback

def test_anyone_can_report_and_sees_only_their_own(fx):
    resp = report(fx, fx.people.priya, severity="low", context={"platform": "android"})
    assert resp.status_code == 201, resp.text
    item = resp.json()
    assert item["reference"].startswith("FB-") and item["status"] == "new" and item["severity"] == "low" and item["history"][0]["action"] == "created"
    assert fx.as_user(fx.people.ravi).get(f"{FB}/{item['id']}").status_code == 404
    assert fx.as_user(fx.people.ravi).get(f"{FB}/mine").json()["total"] == 0
    assert fx.as_user(fx.people.priya).get(f"{FB}/mine").json()["total"] == 1
    assert fx.as_user(fx.people.root).get(f"{FB}/{item['id']}").status_code == 200


def test_defaults_and_kind_rules(fx):
    assert report(fx, fx.people.priya).json()["severity"] == "medium"
    suggestion = report(fx, fx.people.priya, kind="suggestion", title="Dark mode", description="Please add a dark mode").json()
    assert suggestion["severity"] is None
    assert report(fx, fx.people.priya, kind="suggestion", severity="high").status_code == 422
    assert report(fx, fx.people.priya, kind="defect", rating=3).status_code == 422
    assert report(fx, fx.people.priya, kind="feedback", rating=6).status_code == 422
    assert report(fx, fx.people.priya, kind="feedback", rating=5, title="Great", description="Loved the booking flow").status_code == 201
    assert report(fx, fx.people.priya, attachments=["javascript:alert(1)"]).status_code == 422
    assert report(fx, fx.people.priya, kind="nonsense").status_code == 422


def test_reports_are_rate_limited_per_person(fx, monkeypatch):
    monkeypatch.setattr(settings, "FEEDBACK_MAX_PER_HOUR", 2)
    assert report(fx, fx.people.priya).status_code == 201 and report(fx, fx.people.priya).status_code == 201
    third = report(fx, fx.people.priya)
    assert third.status_code == 429 and third.json()["detail"]["code"] == "TOO_MANY_REPORTS"
    assert report(fx, fx.people.ravi).status_code == 201


def test_high_defects_alert_super_admins_and_low_ones_do_not(fx):
    report(fx, fx.people.priya, severity="low")
    assert fx.told == []
    report(fx, fx.people.priya, severity="critical")
    assert len(fx.told) == 1 and fx.told[0][0] == [__import__("uuid").UUID(fx.people.root["id"])] and "Critical" in fx.told[0][1]


def test_only_super_admins_triage(fx):
    item = report(fx, fx.people.priya).json()
    for user in (fx.people.priya, fx.people.admin):
        assert fx.as_user(user).patch(f"{FB}/{item['id']}", json={"status": "triaged"}).status_code in (403, 404)
    assert fx.as_user(fx.people.admin).get(f"{FB}/admin").status_code == 403
    assert fx.as_user(fx.people.priya).get(f"{FB}/admin/summary").status_code == 403
    done = fx.as_user(fx.people.root).patch(f"{FB}/{item['id']}", json={"status": "in_progress", "assignee": "Dev Team", "note": "Looks like the slots call"})
    assert done.status_code == 200 and done.json()["status"] == "in_progress" and done.json()["assignee"] == "Dev Team"
    assert fx.told == [] or all(t[0] != [__import__("uuid").UUID(fx.people.priya["id"])] for t in fx.told)      # progress alone does not notify the reporter


def test_the_reporter_never_sees_internal_notes_or_the_assignee(fx):
    item = report(fx, fx.people.priya).json()
    root = fx.as_user(fx.people.root)
    first = root.patch(f"{FB}/{item['id']}", json={"assignee": "Dev Team", "note": "Probably the cache"})
    assert first.status_code == 200, first.text
    assert root.post(f"{FB}/{item['id']}/comments", json={"message": "Customer is on an old build", "internal": True}).status_code == 200
    root.post(f"{FB}/{item['id']}/comments", json={"message": "Thanks, we are looking into it"})
    mine = fx.as_user(fx.people.priya).get(f"{FB}/{item['id']}").json()
    assert mine["assignee"] is None and mine["last_reply"] == "Thanks, we are looking into it"
    texts = [e["message"] for e in mine["history"] if e["message"]]
    assert texts == ["Thanks, we are looking into it"]
    assert all(e["action"] in ("created", "comment", "status") for e in mine["history"])
    team = fx.as_user(fx.people.root).get(f"{FB}/{item['id']}").json()
    assert team["assignee"] == "Dev Team" and "Probably the cache" in [e["message"] for e in team["history"]]
    assert fx.as_user(fx.people.priya).post(f"{FB}/{item['id']}/comments", json={"message": "x", "internal": True}).status_code == 403
    assert fx.told[-1][0] == [__import__("uuid").UUID(fx.people.priya["id"])] and fx.told[-1][1] == "Reply to your report"


def test_resolving_notifies_the_reporter_and_closed_reports_take_no_more_comments(fx):
    item = report(fx, fx.people.priya).json()
    resolved = fx.as_user(fx.people.root).patch(f"{FB}/{item['id']}", json={"status": "resolved", "reply": "Fixed in 2.4.2"}).json()
    assert resolved["status"] == "resolved" and resolved["resolved_at"] is not None
    assert [t for t in fx.told if t[0] == [__import__("uuid").UUID(fx.people.priya["id"])]]
    late = fx.as_user(fx.people.priya).post(f"{FB}/{item['id']}/comments", json={"message": "still broken"})
    assert late.status_code == 409 and late.json()["detail"]["code"] == "FEEDBACK_CLOSED"
    reopened = fx.as_user(fx.people.root).patch(f"{FB}/{item['id']}", json={"status": "triaged"}).json()
    assert reopened["resolved_at"] is None


def test_duplicate_needs_the_original_and_severity_is_for_defects(fx):
    first, second = report(fx, fx.people.priya).json(), report(fx, fx.people.ravi).json()
    root = fx.as_user(fx.people.root)
    assert root.patch(f"{FB}/{second['id']}", json={"status": "duplicate"}).json()["detail"]["code"] == "DUPLICATE_OF_REQUIRED"
    assert root.patch(f"{FB}/{second['id']}", json={"status": "duplicate", "duplicate_of": second["id"]}).status_code == 422
    assert root.patch(f"{FB}/{second['id']}", json={"status": "triaged", "duplicate_of": first["id"]}).json()["detail"]["code"] == "DUPLICATE_OF_NOT_ALLOWED"
    ok = root.patch(f"{FB}/{second['id']}", json={"status": "duplicate", "duplicate_of": first["id"]}).json()
    assert ok["status"] == "duplicate" and ok["duplicate_of"] == first["id"]
    idea = report(fx, fx.people.priya, kind="suggestion").json()
    root = fx.as_user(fx.people.root)
    assert root.patch(f"{FB}/{idea['id']}", json={"severity": "high"}).json()["detail"]["code"] == "SEVERITY_ONLY_FOR_DEFECTS"
    assert root.patch(f"{FB}/{first['id']}", json={"status": None}).status_code == 422


def test_admin_list_filters_and_summary(fx):
    report(fx, fx.people.priya, severity="critical", title="Payment fails")
    report(fx, fx.people.ravi, kind="suggestion", title="Dark mode", description="Add a dark mode please")
    report(fx, fx.people.ravi, kind="feedback", rating=4, title="Nice", description="Works well for me")
    last = report(fx, fx.people.priya, kind="feedback", rating=2, title="Slow", description="Pages take long").json()
    root = fx.as_user(fx.people.root)
    fx.as_user(fx.people.root).patch(f"{FB}/{last['id']}", json={"status": "closed"})
    assert root.get(f"{FB}/admin").json()["total"] == 4
    assert root.get(f"{FB}/admin", params={"kind": "defect"}).json()["total"] == 1
    assert root.get(f"{FB}/admin", params={"open_only": True}).json()["total"] == 3
    assert root.get(f"{FB}/admin", params={"q": "dark"}).json()["total"] == 1
    assert root.get(f"{FB}/admin", params={"severity": "critical"}).json()["items"][0]["title"] == "Payment fails"
    s = root.get(f"{FB}/admin/summary").json()
    assert s["total"] == 4 and s["open"] == 3 and s["by_kind"] == {"defect": 1, "suggestion": 1, "feedback": 2}
    assert s["open_defects_by_severity"] == {"critical": 1} and s["average_rating"] == 3.0 and s["created_last_7_days"] == 4 and s["oldest_open_days"] == 0


# ---------------------------------------------------------------- provider dashboard

def test_the_dashboard_is_for_providers_and_enterprise_admins(fx):
    assert fx.as_user(fx.people.priya).get(DASH).status_code == 403
    assert fx.as_user(fx.people.root).get(DASH).status_code == 403
    assert fx.as_user(fx.people.coach).get(DASH).status_code == 200
    assert fx.as_user(fx.people.admin).get(DASH).status_code == 200
    assert fx.as_user(fx.people.coach).get(DASH, params={"timezone": "Mars/Base"}).status_code == 422


def test_a_provider_sees_their_own_work_and_an_admin_sees_the_business(fx):
    mine = fx.make_service("Coaching")
    theirs = fx.make_service("Physio", provider=False, provider_user_id=__import__("uuid").UUID(fx.people.other_coach["id"]), provider_name="Coach Sam")
    assert book(fx, fx.people.priya, mine, hour=9).status_code == 201
    assert book(fx, fx.people.ravi, theirs, hour=10).status_code == 201
    fx.db.add(Conversation(tenant_id=fx.tenant, status="open", created_by=__import__("uuid").UUID(fx.people.priya["id"]), assigned_provider_id=__import__("uuid").UUID(fx.people.coach["id"])))
    fx.db.add(ServiceReview(service_id=mine.id, user_id=uuid4(), rating="4", moderation_status="approved"))
    fx.db.add(ServiceReview(service_id=mine.id, user_id=uuid4(), rating="2", moderation_status="pending"))
    fx.db.commit()

    coach = fx.as_user(fx.people.coach).get(DASH).json()
    assert coach["scope"] == "provider" and coach["services"] == {"active": 1, "total": 1}
    assert coach["appointments"]["next_7_days"] == 1 and [n["service_name"] for n in coach["appointments"]["next"]] == ["Coaching"]
    assert coach["reviews"] == {"average_rating": 4.0, "approved": 1, "awaiting_moderation": 1}
    assert coach["messages"]["open_conversations"] == 1

    admin = fx.as_user(fx.people.admin).get(DASH).json()
    assert admin["scope"] == "enterprise" and admin["services"]["total"] == 2 and admin["appointments"]["next_7_days"] == 2
    assert {n["service_name"] for n in admin["appointments"]["next"]} == {"Coaching", "Physio"}

    other = fx.as_user(fx.people.other_admin).get(DASH).json()
    assert other["services"]["total"] == 0 and other["appointments"]["next"] == [] and other["reviews"]["approved"] == 0


def test_earnings_are_listed_per_currency_never_added(fx):
    from datetime import datetime

    from app.services import service_booking_slots as slots

    svc = fx.make_service("Coaching")
    start = slots.now_utc() - timedelta(days=2)
    for currency, amount in (("INR", 500.0), ("INR", 250.0), ("USD", 10.0)):
        fx.db.add(ServiceBooking(tenant_id=fx.tenant, enterprise_id=fx.ent.id, service_id=svc.id, provider_user_id=__import__("uuid").UUID(fx.people.coach["id"]),
                                 delivery_mode="in_person", starts_at=start, ends_at=start + timedelta(hours=1), time_zone="Asia/Kolkata", status="completed",
                                 payment_status="paid", amount=amount, currency=currency, reference="SB-" + uuid4().hex[:10].upper()))
    fx.db.commit()
    out = fx.as_user(fx.people.coach).get(DASH).json()["last_30_days"]
    assert out["completed"] == 3 and out["earned_by_currency"] == [{"currency": "INR", "amount": 750.0}, {"currency": "USD", "amount": 10.0}]
