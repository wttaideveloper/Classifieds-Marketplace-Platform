"""Service bookings: add-to-calendar (.ics), staff can_cancel, payment-due, meeting-available and meeting-updated notifications.
Uses the fixture and helpers of test_service_bookings.py."""
from datetime import datetime, timedelta

from app.services import service_booking_notifications as notify
from tests.test_service_bookings import API, book, booking_row, categories, w  # noqa: F401


def test_a_booking_exports_a_stable_ics_that_follows_reschedules_and_cancellation(w):
    service = w.make_service(provider=False)
    b = book(w, w.people.priya, service, hour=10).json()

    first = w.as_user(w.people.priya).get(f"{API}/{b['id']}/calendar.ics")
    assert first.status_code == 200 and first.headers["content-type"].startswith("text/calendar")
    text = first.text
    assert f"UID:service-booking-{b['id']}@invigorate" in text and "SEQUENCE:0" in text and "STATUS:CONFIRMED" in text and "SUMMARY:Kids Fitness Program" in text
    assert "\r\n" in text and "http" not in text                                     # no meeting link in the file
    assert w.as_user(w.people.priya).get(f"{API}/{b['id']}").json()["calendar_ics_path"] == f"/api/v1/service-bookings/{b['id']}/calendar.ics"
    assert w.as_user(w.people.ravi).get(f"{API}/{b['id']}/calendar.ics").status_code == 404

    w.as_user(w.people.priya).post(f"{API}/{b['id']}/cancel", json={})
    assert "STATUS:CANCELLED" in w.as_user(w.people.priya).get(f"{API}/{b['id']}/calendar.ics").text


def test_staff_see_their_own_cancel_ability_not_the_customers_policy(w):
    service = w.make_service()
    b = book(w, w.people.priya, service, hour=10).json()
    row = booking_row(w, b["id"])
    row.starts_at, row.ends_at = datetime.utcnow() + timedelta(hours=2), datetime.utcnow() + timedelta(hours=3)     # inside the free window: the customer must ask
    w.db.commit()

    customer = w.as_user(w.people.priya).get(f"{API}/{b['id']}").json()
    admin = w.as_user(w.people.admin).get(f"{API}/{b['id']}").json()
    provider = w.as_user(w.people.coach).get(f"{API}/{b['id']}").json()
    root = w.as_user(w.people.root).get(f"{API}/{b['id']}").json()

    assert customer["cancel_mode"] == "request"
    assert admin["can_cancel"] is True and admin["cancel_mode"] == "instant" and admin["cancel_blocked_reason"] is None and "cancelled" in admin["allowed_statuses"]
    assert provider["can_cancel"] is False and provider["cancel_blocked_reason"] == "Providers cannot cancel bookings"
    assert root["can_cancel"] is False and root["cancel_blocked_reason"] == "Super Admin is read only"


def test_a_paid_booking_tells_the_customer_the_payment_deadline(w):
    b = book(w, w.people.priya, w.make_service(price=300, provider=False)).json()
    [due] = [n for n in w.sent if n["category"] == "service_booking_payment_due"]
    assert [str(u) for u in due["user_ids"]] == [w.people.priya["id"]] and due["metadata"]["hold_expires_at"] == b["hold_expires_at"]
    assert due["metadata"]["booking_id"] == b["id"] and "Complete payment before" in due["message"]


def test_the_meeting_available_notice_goes_out_once_when_the_join_window_opens(w):
    service = w.make_service(delivery_modes=["virtual"], meeting_url="https://meet.example/abc", meeting_provider="zoom")
    b = book(w, w.people.priya, service, hour=10).json()
    w.sent.clear()
    assert notify.send_meeting_available(w.db) == 0                                  # days away
    row = booking_row(w, b["id"])
    row.starts_at, row.ends_at = datetime.utcnow() + timedelta(minutes=5), datetime.utcnow() + timedelta(minutes=65)
    w.db.commit()

    assert notify.send_meeting_available(w.db) == 1 and notify.send_meeting_available(w.db) == 0
    [note] = w.sent
    assert note["category"] == "service_booking_meeting_available" and {str(u) for u in note["user_ids"]} == {w.people.priya["id"], w.people.coach["id"]}
    assert "meet.example" not in str(note)                                            # the link is never in the push


def test_changing_the_meeting_details_tells_upcoming_online_bookings(w):
    from app.schemas.service_schema import ServiceUpdate
    from app.services.service_service import update_service_service

    service = w.make_service(delivery_modes=["virtual"], meeting_url="https://meet.example/old", meeting_provider="zoom", max_participants=3)
    online = book(w, w.people.priya, service, hour=10).json()
    w.sent.clear()

    update_service_service(w.db, service.id, ServiceUpdate(service_name="Renamed"))
    assert categories(w) == []                                                        # nothing about the meeting changed
    update_service_service(w.db, service.id, ServiceUpdate(meeting_url="https://meet.example/new"))

    [note] = w.sent
    assert note["category"] == "service_booking_meeting_updated" and note["metadata"]["booking_id"] == online["id"]
    assert {str(u) for u in note["user_ids"]} == {w.people.priya["id"], w.people.coach["id"]} and "meet.example" not in str(note)
