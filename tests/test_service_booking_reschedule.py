"""Service booking rescheduling (customer requests, Enterprise Admin proposals) and the Super Admin read-only rule.
Uses the fixture and helpers of test_service_bookings.py."""
from datetime import datetime, timedelta

from app.models.service_booking_model import ServiceBookingReschedule
from tests.test_service_bookings import API, book, booking_row, categories, day_of, slot_start, w  # noqa: F401


def ask(w, user, booking, service, hour, kind="reschedule-requests", **body):
    return w.as_user(user).post(f"{API}/{booking['id']}/{kind}", json={"new_starts_at": slot_start(w, service, hour), **body})


def decide(w, user, reschedule_id, what, **body):
    return w.as_user(user).post(f"{API}/reschedules/{reschedule_id}/{what}", json=body)


def code(resp):
    return resp.json()["detail"]["code"]


def test_a_customer_request_holds_the_new_slot_and_the_admin_accepts_it(w):
    service = w.make_service()                                                     # one seat per slot, Coach Alex
    b = book(w, w.people.priya, service, hour=10).json()
    w.sent.clear()

    made = ask(w, w.people.priya, b, service, 11, reason="Meeting moved")
    assert made.status_code == 201, made.text
    r = made.json()
    assert r["kind"] == "customer_request" and r["status"] == "pending" and r["new_starts_at"] == slot_start(w, service, 11) and r["old_starts_at"] == b["starts_at"]
    held_until = datetime.fromisoformat(r["hold_expires_at"]).replace(tzinfo=None)
    assert timedelta(hours=23) < held_until - datetime.fromisoformat(r["created_at"]).replace(tzinfo=None) <= timedelta(hours=24)
    detail = w.as_user(w.people.priya).get(f"{API}/{b['id']}").json()
    assert detail["status"] == "confirmed" and detail["starts_at"] == b["starts_at"] and detail["active_reschedule"]["id"] == r["id"]
    assert detail["can_reschedule"] is False and "already waiting" in detail["reschedule_blocked_reason"]
    assert code(book(w, w.people.ravi, service, hour=11)) == "SLOT_FULL"                     # the new slot is held
    assert code(book(w, w.people.ravi, service, hour=10)) == "SLOT_FULL"                     # and the original is still hers
    staff_note = [n for n in w.sent if n["category"] == "service_booking_reschedule_requested"][0]
    assert {str(u) for u in staff_note["user_ids"]} == {w.people.admin["id"]}               # the admins, not the provider yet

    assert decide(w, w.people.priya, r["id"], "accept").json()["detail"]["code"] == "NOT_ALLOWED"     # not her own request
    accepted = decide(w, w.people.admin, r["id"], "accept")
    assert accepted.status_code == 200 and accepted.json()["status"] == "accepted"
    moved = w.as_user(w.people.priya).get(f"{API}/{b['id']}").json()
    assert moved["id"] == b["id"] and moved["reference"] == b["reference"] and moved["starts_at"] == slot_start(w, service, 11)
    assert moved["reschedule_count"] == 1 and moved["active_reschedule"] is None and moved["can_reschedule"] is True
    assert [h["action"] for h in moved["history"]][-2:] == ["reschedule_requested", "rescheduled"]
    assert book(w, w.people.ravi, service, hour=10).status_code == 201                       # the old seat was released
    told = [(n["category"], {str(u) for u in n["user_ids"]}) for n in w.sent if n["category"] == "service_booking_rescheduled"]
    assert told == [("service_booking_rescheduled", {w.people.priya["id"]}), ("service_booking_rescheduled", {w.people.coach["id"]})]


def test_an_admin_proposal_needs_a_reason_and_the_customer_decides(w):
    service = w.make_service(provider=False)
    b = book(w, w.people.priya, service, hour=10).json()

    assert code(ask(w, w.people.admin, b, service, 11, kind="reschedule-proposals")) == "REASON_REQUIRED"
    proposal = ask(w, w.people.admin, b, service, 11, kind="reschedule-proposals", reason="The provider is away").json()
    assert proposal["kind"] == "admin_proposal"
    held = datetime.fromisoformat(proposal["hold_expires_at"]) - datetime.fromisoformat(proposal["created_at"])
    assert timedelta(minutes=29) < held <= timedelta(minutes=30)
    assert categories(w)[-1] == "service_booking_reschedule_proposed"
    assert decide(w, w.people.admin, proposal["id"], "accept").json()["detail"]["code"] == "NOT_ALLOWED"
    declined = decide(w, w.people.priya, proposal["id"], "decline", reason="Prefer the original")
    assert declined.json()["status"] == "declined"
    assert w.as_user(w.people.priya).get(f"{API}/{b['id']}").json()["starts_at"] == b["starts_at"]
    assert book(w, w.people.ravi, service, hour=11).status_code == 201                       # the held slot was released
    assert decide(w, w.people.priya, proposal["id"], "accept").json()["detail"]["code"] == "RESCHEDULE_NOT_PENDING"


def test_the_hold_never_outlasts_the_original_start_and_an_expired_one_cannot_be_accepted(w):
    from app.services import service_booking_service as svc

    service = w.make_service(provider=False, max_participants=3)
    b = book(w, w.people.priya, service, hour=10).json()
    row = booking_row(w, b["id"])
    row.starts_at, row.ends_at = datetime.utcnow() + timedelta(hours=5), datetime.utcnow() + timedelta(hours=6)
    w.db.commit()

    r = ask(w, w.people.priya, b, service, 11).json()
    original = booking_row(w, b["id"]).starts_at
    stored = w.db.get(ServiceBookingReschedule, __import__("uuid").UUID(r["id"]))
    assert stored.hold_expires_at == original                                                # 5 h < 24 h: capped at the original start

    stored.hold_expires_at = datetime.utcnow() - timedelta(seconds=1)
    w.db.commit()
    svc.expire_stale_holds(w.db)
    assert w.db.get(ServiceBookingReschedule, stored.id).status == "expired"
    late = decide(w, w.people.admin, r["id"], "accept")
    assert late.status_code == 409 and code(late) == "RESCHEDULE_EXPIRED"
    assert categories(w)[-1] == "service_booking_reschedule_expired"


def test_the_rules_notice_one_open_confirmed_only_and_the_limit(w, monkeypatch):
    service = w.make_service(provider=False, max_participants=5)
    b = book(w, w.people.priya, service, hour=9).json()

    assert code(ask(w, w.people.priya, b, service, 9)) == "SAME_TIME"
    assert w.as_user(w.people.priya).post(f"{API}/{b['id']}/reschedule-requests", json={"new_starts_at": "2026-12-01T09:00:00"}).json()["detail"]["code"] == "INVALID_STARTS_AT"
    first = ask(w, w.people.priya, b, service, 10).json()
    assert code(ask(w, w.people.priya, b, service, 11)) == "RESCHEDULE_ALREADY_OPEN"
    assert code(ask(w, w.people.admin, b, service, 11, kind="reschedule-proposals", reason="Other")) == "RESCHEDULE_ALREADY_OPEN"
    decide(w, w.people.priya, first["id"], "withdraw")                                       # withdrawn: does not count
    for hour in (10, 11):
        r = ask(w, w.people.priya, b, service, hour).json()
        assert decide(w, w.people.admin, r["id"], "accept").json()["status"] == "accepted"
    limit = ask(w, w.people.priya, b, service, 9)
    assert limit.status_code == 409 and code(limit) == "RESCHEDULE_LIMIT_REACHED"
    monkeypatch.setattr("app.core.config.settings.SERVICE_BOOKING_RESCHEDULE_MAX_ACCEPTED", 3)         # a setting
    assert ask(w, w.people.priya, b, service, 9).status_code == 201

    soon = book(w, w.people.ravi, service, hour=10, offset=4).json()
    row = booking_row(w, soon["id"])
    row.starts_at, row.ends_at = datetime.utcnow() + timedelta(minutes=90), datetime.utcnow() + timedelta(minutes=150)
    w.db.commit()
    assert code(ask(w, w.people.ravi, soon, service, 11)) == "RESCHEDULE_TOO_LATE"           # less than 2 h before the original start

    unpaid = book(w, w.people.ravi, w.make_service("Paid", price=100, provider=False), hour=10).json()
    paid_service = w.db.get(type(service), __import__("uuid").UUID(unpaid["service_id"]))
    assert code(ask(w, w.people.ravi, unpaid, paid_service, 11)) == "RESCHEDULE_NOT_ALLOWED"   # pending payment


def test_the_new_slot_is_checked_again_when_accepted(w):
    service = w.make_service(provider=False)
    b = book(w, w.people.priya, service, hour=10).json()
    r = ask(w, w.people.priya, b, service, 11).json()
    service.blocked_periods = [{"start_date": day_of(3).isoformat(), "start_time": "11:00", "end_time": "12:00"}]
    w.db.commit()

    blocked = decide(w, w.people.admin, r["id"], "accept")

    assert blocked.status_code == 409 and code(blocked) == "SLOT_BLOCKED"
    assert w.as_user(w.people.priya).get(f"{API}/{b['id']}").json()["starts_at"] == b["starts_at"]


def test_a_cancellation_closes_an_open_reschedule_and_frees_its_slot(w):
    service = w.make_service(provider=False)
    b = book(w, w.people.priya, service, hour=10).json()
    r = ask(w, w.people.priya, b, service, 11).json()

    w.as_user(w.people.priya).post(f"{API}/{b['id']}/cancel", json={})

    listed = w.as_user(w.people.priya).get(f"{API}/{b['id']}/reschedules").json()
    assert listed[0]["id"] == r["id"] and listed[0]["status"] == "closed"
    assert book(w, w.people.ravi, service, hour=11).status_code == 201


def test_who_may_reschedule(w):
    service = w.make_service()
    b = book(w, w.people.priya, service, hour=10).json()

    assert code(ask(w, w.people.coach, b, service, 11, kind="reschedule-proposals", reason="Busy")) == "NOT_ALLOWED"      # Providers do not reschedule
    assert code(ask(w, w.people.root, b, service, 11, kind="reschedule-proposals", reason="Busy")) == "SUPER_ADMIN_READ_ONLY"
    assert code(ask(w, w.people.admin, b, service, 11)) == "NOT_ALLOWED"                  # an admin proposes, not requests
    assert ask(w, w.people.ravi, b, service, 11).status_code == 404                       # not his booking
    assert ask(w, w.people.other_admin, b, service, 11, kind="reschedule-proposals", reason="x" * 5).status_code == 404
    assert w.as_user(w.people.admin).get(f"{API}/{b['id']}").json()["can_reschedule"] is True        # the admin may propose
    assert w.as_user(w.people.coach).get(f"{API}/{b['id']}").json()["can_reschedule"] is False


def test_the_super_admin_is_read_only_for_booking_status(w):
    service = w.make_service(price=200)
    b = book(w, w.people.priya, service, hour=10).json()
    root = w.as_user(w.people.root)

    assert code(root.patch(f"{API}/{b['id']}/status", json={"status": "cancelled", "reason": "Platform check"})) == "SUPER_ADMIN_READ_ONLY"
    assert code(w.as_user(w.people.root).post(f"{API}/{b['id']}/payment", json={})) == "SUPER_ADMIN_READ_ONLY"
    assert code(w.as_user(w.people.root).post(f"{API}/{b['id']}/cancel", json={"reason": "Platform check"})) == "SUPER_ADMIN_READ_ONLY"
    seen = w.as_user(w.people.root).get(f"{API}/{b['id']}").json()
    assert seen["allowed_statuses"] == [] and seen["status"] == "pending"
    assert w.as_user(w.people.admin).post(f"{API}/{b['id']}/payment", json={}).json()["status"] == "confirmed"   # the Enterprise Admin still can
