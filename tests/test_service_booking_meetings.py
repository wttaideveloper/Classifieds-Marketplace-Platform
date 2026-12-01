"""Automatic virtual meetings for Service bookings (service_meetings on the Meetings infrastructure). The provider is a fake: nothing reaches
Zoom, Google or Microsoft."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.models.meeting_model import MeetingLink
from app.services import meeting_service as ms
from app.services import service_meetings
from app.services.meeting_providers.base import MeetingResult, ProviderError, Tokens
from tests.test_service_bookings import API, book, booking_row, w  # noqa: F401


class FakeProvider:
    def __init__(self):
        self.calls, self.fail, self.counter = [], None, 0

    def create(self, tokens, spec):
        self.calls.append(("create", spec.title, spec.start_utc))
        if self.fail:
            raise self.fail
        self.counter += 1
        return MeetingResult(f"ext-{self.counter}", f"https://zoom.test/j/{self.counter}", passcode="481516", dial_in={"number": "+1 555 0100"})

    def update(self, tokens, external_id, spec):
        self.calls.append(("update", external_id, spec.start_utc))

    def delete(self, tokens, external_id):
        self.calls.append(("delete", external_id))


@pytest.fixture
def zoom(w, monkeypatch):  # noqa: F811
    fake = FakeProvider()
    connection = SimpleNamespace(id=uuid4(), status="connected", connected_by=None, provider="zoom")
    tokens = Tokens("access", "refresh", datetime.utcnow() + timedelta(hours=1), "meetings")
    monkeypatch.setattr(ms, "get_provider", lambda key: fake)
    monkeypatch.setattr(ms, "platform_enabled", lambda db, key: True)
    monkeypatch.setattr(ms, "merchant_settings", lambda db, tenant: SimpleNamespace(default_provider="zoom", auto_generate=True))
    monkeypatch.setattr(ms, "_connection", lambda db, tenant, key: connection)
    monkeypatch.setattr(ms, "_usable_tokens", lambda db, conn: tokens)
    monkeypatch.setattr(ms, "_provider_call_for", lambda db, row: (fake, tokens))
    monkeypatch.setattr(ms, "_dispatch", lambda fn, *a, **k: fake.calls.append(("notify", fn.__name__, a)))
    monkeypatch.setattr(ms.time, "sleep", lambda *_: None)
    return fake


def meeting(w, user, booking_id):  # noqa: F811
    return w.as_user(user).get(f"{API}/{booking_id}/meeting")


def test_a_confirmed_online_appointment_gets_its_own_meeting_that_staff_see_in_full(w, zoom):  # noqa: F811
    service = w.make_service(delivery_modes=["virtual"], meeting_url="https://meet.example/fallback", meeting_provider="zoom")
    b = book(w, w.people.priya, service, hour=10).json()

    [create] = [c for c in zoom.calls if c[0] == "create"]
    assert create[1].startswith(service.service_name)
    admin = meeting(w, w.people.admin, b["id"]).json()
    assert admin["status"] == "created" and admin["link_source"] == "generated" and admin["meeting_link"] == "https://zoom.test/j/1"
    assert admin["provider"] == "zoom" and admin["passcode"] == "481516" and admin["needs_attention"] is False
    assert admin["manual_fallback"] == "https://meet.example/fallback" and admin["shared_with_slot"] is False
    assert meeting(w, w.people.coach, b["id"]).json()["meeting_link"] == "https://zoom.test/j/1"             # the assigned Provider
    assert meeting(w, w.people.root, b["id"]).status_code == 200                                              # Super Admin reads
    assert meeting(w, w.people.priya, b["id"]).status_code == 403                                             # the customer uses the booking detail
    customer = w.as_user(w.people.priya).get(f"{API}/{b['id']}").json()["meeting"]
    assert customer["url"] is None and customer["link_source"] == "generated" and "status" not in customer    # days away: not open yet, no staff fields
    staff_detail = w.as_user(w.people.admin).get(f"{API}/{b['id']}").json()["meeting"]
    assert staff_detail["url"] == "https://zoom.test/j/1" and staff_detail["status"] == "created"


def test_cancelling_deletes_the_meeting_and_rescheduling_moves_it(w, zoom):  # noqa: F811
    service = w.make_service(delivery_modes=["virtual"])
    first = book(w, w.people.priya, service, hour=10).json()
    second = book(w, w.people.priya, service, hour=11).json()

    row = booking_row(w, second["id"])
    old = row.starts_at
    row.starts_at, row.ends_at = old + timedelta(days=1), row.ends_at + timedelta(days=1)
    w.db.commit()
    service_meetings.on_rescheduled(w.db, row, old)
    [moved] = [c for c in zoom.calls if c[0] == "update"]
    assert moved[2] == row.starts_at                                                                          # same meeting, new time

    w.as_user(w.people.priya).post(f"{API}/{first['id']}/cancel", json={})
    assert ("delete", "ext-1") in zoom.calls
    assert meeting(w, w.people.admin, first["id"]).json()["status"] == "none"


def test_a_failure_keeps_the_booking_shows_why_falls_back_and_can_be_retried(w, zoom):  # noqa: F811
    zoom.fail = ProviderError("Zoom refused the meeting: invalid scope", code="provider_rejected")
    service = w.make_service(delivery_modes=["virtual"], meeting_url="https://meet.example/fallback", meeting_provider="zoom", meeting_passcode="99")
    b = book(w, w.people.priya, service, hour=10).json()
    assert b["status"] == "confirmed"                                                                         # the booking never depends on the meeting

    failed = meeting(w, w.people.admin, b["id"]).json()
    assert failed["status"] == "failed" and failed["needs_attention"] is True and "invalid scope" in failed["last_error"]
    assert failed["link_source"] == "manual" and failed["meeting_link"] == "https://meet.example/fallback" and failed["passcode"] == "99"
    assert any(c[0] == "notify" and c[1] == "_notify_users" and c[2][1] == "meeting_link_failed" for c in zoom.calls)

    assert w.as_user(w.people.coach).post(f"{API}/{b['id']}/meeting/generate").status_code == 403           # the Provider cannot change it
    assert w.as_user(w.people.root).post(f"{API}/{b['id']}/meeting/generate").status_code == 403            # Super Admin is read only
    zoom.fail = None
    retried = w.as_user(w.people.admin).post(f"{API}/{b['id']}/meeting/generate").json()
    assert retried["status"] == "created" and retried["link_source"] == "generated" and retried["last_error"] is None


def test_a_group_slot_shares_one_meeting_until_the_last_participant_leaves(w, zoom):  # noqa: F811
    service = w.make_service(delivery_modes=["virtual"], max_participants=3)
    a = book(w, w.people.priya, service, hour=10).json()
    b = book(w, w.people.ravi, service, hour=10).json()
    assert len([c for c in zoom.calls if c[0] == "create"]) == 1
    assert meeting(w, w.people.admin, a["id"]).json()["meeting_link"] == meeting(w, w.people.admin, b["id"]).json()["meeting_link"]
    assert meeting(w, w.people.admin, a["id"]).json()["shared_with_slot"] is True

    w.as_user(w.people.priya).post(f"{API}/{a['id']}/cancel", json={})
    assert not [c for c in zoom.calls if c[0] == "delete"]                                                    # someone is still in the slot
    w.as_user(w.people.ravi).post(f"{API}/{b['id']}/cancel", json={})
    assert [c for c in zoom.calls if c[0] == "delete"] == [("delete", "ext-1")]


def test_without_automatic_links_the_pasted_link_is_used_as_before(w, zoom, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ms, "merchant_settings", lambda db, tenant: SimpleNamespace(default_provider="zoom", auto_generate=False))
    service = w.make_service(delivery_modes=["virtual"], meeting_url="https://meet.example/room", meeting_provider="zoom")
    b = book(w, w.people.priya, service, hour=10).json()
    assert not [c for c in zoom.calls if c[0] == "create"]
    state = meeting(w, w.people.admin, b["id"]).json()
    assert state["status"] == "manual" and state["meeting_link"] == "https://meet.example/room" and state["auto_generate"] is False
    assert w.db.query(MeetingLink).filter(MeetingLink.resource_type == "service_booking").count() == 0


def test_an_in_person_appointment_has_no_meeting(w, zoom):  # noqa: F811
    b = book(w, w.people.priya, w.make_service(), hour=10).json()
    state = meeting(w, w.people.admin, b["id"]).json()
    assert state["virtual"] is False and state["status"] == "not_applicable" and not zoom.calls
    assert w.as_user(w.people.admin).post(f"{API}/{b['id']}/meeting/generate").status_code == 422


def test_the_enterprise_admin_sets_the_services_meeting_settings_and_the_fallback_link(w, zoom):  # noqa: F811
    from app.api.v1.endpoints import meeting as meeting_endpoints

    w.client.app.include_router(meeting_endpoints.router, prefix="/api/v1/meetings")
    service = w.make_service(delivery_modes=["virtual"], meeting_url="https://meet.example/old")
    book(w, w.people.priya, service, hour=10)
    url = f"/api/v1/meetings/services/{service.id}"

    shown = w.as_user(w.people.admin).get(url).json()
    assert shown["virtual"] is True and shown["provider"] == "zoom" and shown["auto_generate"] is True and shown["manual_link"] == "https://meet.example/old"
    assert w.as_user(w.people.coach).get(url).status_code == 200 and w.as_user(w.people.root).get(url).status_code == 200
    assert w.as_user(w.people.coach).put(url, json={"auto_generate": False}).status_code == 403
    assert w.as_user(w.people.root).put(url, json={"auto_generate": False}).status_code == 403
    assert w.as_user(w.people.other_admin).get(url).status_code == 404                     # another business

    w.sent.clear()
    saved = w.as_user(w.people.admin).put(url, json={"auto_generate": False, "manual_link": "https://meet.example/new", "manual_passcode": "777"}).json()
    assert saved["auto_generate"] is False and saved["manual_link"] == "https://meet.example/new" and saved["manual_passcode"] == "777"
    assert [n["category"] for n in w.sent] == ["service_booking_meeting_updated"]          # upcoming online appointments are told
    assert w.as_user(w.people.admin).put(url, json={"manual_link": "ftp://nope"}).status_code == 422
    in_person = w.make_service()
    assert w.as_user(w.people.admin).put(f"/api/v1/meetings/services/{in_person.id}", json={"auto_generate": True}).status_code == 422
