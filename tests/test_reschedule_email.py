"""Accept / decline links e-mailed for a proposed new time, and the calendar entries of shared slots: put back after the last booking was
cancelled, restored by a manual resync, and removed when the only booking moves away."""
import re
from uuid import UUID

import pytest

from app.core.config import settings
from app.models.calendar_sync_model import CalendarSyncItem
from app.models.service_booking_model import ServiceBookingReschedule
from app.services import reschedule_email, scheduling_sync
from tests.test_calendar_republish_and_return import google  # noqa: F401
from tests.test_calendar_sync_and_invites import SYNC, cal, connect  # noqa: F401
from tests.test_service_bookings import API, book, booking_row, slot_start, w  # noqa: F401

GUEST = {"customer_name": "Walk In", "customer_email": "walkin@example.com"}


@pytest.fixture
def mail(monkeypatch):
    out = []
    monkeypatch.setattr(settings, "PUBLIC_API_BASE_URL", "https://api.example.com")
    monkeypatch.setattr(reschedule_email, "_dispatch", lambda fn, *args: fn(*args))
    monkeypatch.setattr(reschedule_email, "_send", lambda to, subject, body: out.append({"to": to, "subject": subject, "body": body}))
    return out


def propose(c, service, booking, hour=11):
    resp = c.as_user(c.people.admin).post(f"{API}/{booking['id']}/reschedule-proposals",
                                          json={"new_starts_at": slot_start(c, service, hour), "reason": "The provider is away"})
    assert resp.status_code == 201, resp.text
    return resp.json()


def guest_proposal(c, mail, **service_args):  # noqa: F811
    service = c.make_service(provider=False, **service_args)
    b = book(c, c.people.admin, service, hour=10, **GUEST)
    assert b.status_code == 201, b.text
    r = propose(c, service, b.json())
    token = re.search(r"token=([^&\s]+)&choice=accept", mail[-1]["body"]).group(1)
    return service, b.json(), r, token


def reply(c, token, choice):
    return c.client.post(f"{API}/reschedules/respond", data={"token": token, "choice": choice})


# ---------------------------------------------------------------- the links

def test_a_manual_booking_gets_links_and_opening_one_changes_nothing(w, mail):  # noqa: F811
    service, b, r, token = guest_proposal(w, mail)

    assert mail[-1]["to"] == GUEST["customer_email"] and "https://api.example.com/api/v1/service-bookings/reschedules/respond?token=" in mail[-1]["body"]
    page = w.client.get(f"{API}/reschedules/respond", params={"token": token, "choice": "accept"})
    assert page.status_code == 200 and "Accept the new time" in page.text and page.headers["cache-control"] == "no-store"
    assert booking_row(w, b["id"]).starts_at.isoformat() and w.db.get(ServiceBookingReschedule, UUID(r["id"])).status == "pending"


def test_accepting_moves_the_booking_once(w, mail):  # noqa: F811
    service, b, r, token = guest_proposal(w, mail)
    before = booking_row(w, b["id"]).starts_at
    w.sent.clear()

    done = reply(w, token, "accept")

    assert done.status_code == 200 and "New time accepted" in done.text
    assert booking_row(w, b["id"]).starts_at > before
    told = [n for n in w.sent if n["category"] == "service_booking_rescheduled"]
    assert w.people.admin["id"] in {str(u) for n in told for u in n["user_ids"]}
    assert "New time accepted" in reply(w, token, "accept").text                     # again: says so, changes nothing
    assert "New time accepted" in reply(w, token, "decline").text
    assert w.db.get(ServiceBookingReschedule, UUID(r["id"])).status == "accepted"


def test_declining_keeps_the_original_time(w, mail):  # noqa: F811
    service, b, r, token = guest_proposal(w, mail)
    before = booking_row(w, b["id"]).starts_at

    assert "Proposal declined" in reply(w, token, "decline").text
    assert booking_row(w, b["id"]).starts_at == before
    assert book(w, w.people.ravi, service, hour=11).status_code == 201               # the held slot is free again


def test_a_forged_altered_withdrawn_or_expired_link_does_nothing(w, mail, monkeypatch):  # noqa: F811
    service, b, r, token = guest_proposal(w, mail)
    raw_id, expires, signature = token.split(".")
    for bad in (f"{raw_id}.{expires}.{'0' * 64}", f"{raw_id}.{int(expires) + 999}.{signature}", "nonsense", ""):
        assert reply(w, bad, "accept").status_code == 404, bad
    w.as_user(w.people.admin).post(f"{API}/reschedules/{r['id']}/withdraw", json={})
    assert reply(w, token, "accept").status_code == 410


def test_the_email_hold_is_longer_and_a_self_booked_customer_keeps_the_short_one(w, mail):  # noqa: F811
    _, _, guest, _ = guest_proposal(w, mail)
    assert guest["hold_expires_at"][:10] > guest["created_at"][:10]                  # a day, not 30 minutes
    mail.clear()
    service = w.make_service("Another", provider=False)
    own = book(w, w.people.priya, service, hour=10).json()
    propose(w, service, own, hour=11)
    assert mail == []


# ---------------------------------------------------------------- calendars

def test_after_accepting_the_calendar_entry_and_invitation_are_updated_not_duplicated(cal, mail):  # noqa: F811
    connect(cal)
    service, b, r, token = guest_proposal(cal, mail)
    scheduling_sync._booking(cal.db, UUID(b["id"]))

    reply(cal, token, "accept")
    scheduling_sync._booking(cal.db, UUID(b["id"]))

    assert [c[0] for c in cal.fake.calls] == ["create", "update"]
    first, second = cal.mails
    assert f"UID:service-booking-{b['id']}@invigorate" in second["ics"] and "SEQUENCE:1" in second["ics"] and "SEQUENCE:0" in first["ics"]


def test_a_shared_slot_comes_back_after_its_last_booking_was_cancelled(cal, google):  # noqa: F811
    service = cal.make_service(max_participants=4, provider=False)
    a = book(cal, cal.people.priya, service, hour=11).json()
    scheduling_sync._booking(cal.db, UUID(a["id"]))
    cal.as_user(cal.people.priya).post(f"{API}/{a['id']}/cancel", json={})
    scheduling_sync._booking(cal.db, UUID(a["id"]))
    assert google.visible() == []

    b = book(cal, cal.people.ravi, service, hour=11).json()
    scheduling_sync._booking(cal.db, UUID(b["id"]))

    assert len(google.visible()) == 1 and len(google.events) == 1


def test_a_manual_resync_restores_an_entry_that_reads_synced_but_is_hidden(cal, google):  # noqa: F811
    service = cal.make_service(max_participants=4, provider=False)
    a = book(cal, cal.people.priya, service, hour=11).json()
    scheduling_sync._booking(cal.db, UUID(a["id"]))
    next(iter(google.events.values()))["status"] = "cancelled"                       # what the earlier behaviour left behind

    assert cal.as_user(cal.people.admin).post(f"{SYNC}/resync").status_code == 200

    assert len(google.visible()) == 1
    assert cal.db.query(CalendarSyncItem).one().status == "synced"


def test_the_old_slot_is_removed_when_its_only_booking_moves(cal, google):  # noqa: F811
    service = cal.make_service(max_participants=4, provider=False)
    a = book(cal, cal.people.priya, service, hour=11).json()
    scheduling_sync._booking(cal.db, UUID(a["id"]))
    r = propose(cal, service, a, hour=10)
    cal.as_user(cal.people.priya).post(f"{API}/reschedules/{r['id']}/accept", json={})

    scheduling_sync._booking(cal.db, UUID(a["id"]))

    assert len(google.visible()) == 1 and len(google.events) == 2
