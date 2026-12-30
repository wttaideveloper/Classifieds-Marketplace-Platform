"""Merchant calendar sync (Google / Outlook) and customer calendar invitations. Every provider and SMTP call is faked: nothing leaves the process."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import pytest

from app.models.calendar_sync_model import CalendarConnection, CalendarInvite, CalendarSettings, CalendarSyncItem
from app.models.event_aux_models import EventOrder, EventRegistration
from app.models.event_model import Event
from app.models.training_model import Training, TrainingEnrolment, TrainingLiveSession
from app.services import calendar_invites, calendar_providers, calendar_sync, scheduling_sync
from app.services.calendar_providers import CalendarEntry, GoogleCalendar, NotFoundExternally, OutlookCalendar
from app.services.meeting_providers.base import Account, ProviderAuthError, ProviderError, Tokens
from tests.test_service_bookings import API, book, booking_row, w  # noqa: F401

SYNC = "/api/v1/calendar-sync"


class FakeCalendar:
    key, label = "google", "Google Calendar"

    def __init__(self):
        self.calls, self.fail, self.counter = [], None, 0

    def configured(self):
        return True

    def authorize_url(self, state, redirect_uri):
        return f"https://accounts.test/authorize?state={state}&redirect_uri={redirect_uri}"

    def exchange_code(self, code, redirect_uri):
        return Tokens("access-1", "refresh-1", datetime.utcnow() + timedelta(hours=1), "calendar"), Account("acct", "clinic@example.test", "Calm Clinic")

    def refresh(self, refresh_token):
        return Tokens("access-2", refresh_token, datetime.utcnow() + timedelta(hours=1), "calendar")

    def list_calendars(self, tokens):
        return [{"id": "primary@x", "name": "Clinic", "primary": True}, {"id": "bookings@x", "name": "Bookings", "primary": False}]

    def _maybe_fail(self):
        if self.fail:
            error, self.fail = self.fail, None if isinstance(self.fail, NotFoundExternally) else self.fail
            raise error

    def create(self, tokens, calendar_id, entry):
        self.calls.append(("create", calendar_id, entry.title, entry.start_utc))
        self._maybe_fail()
        self.counter += 1
        return f"evt-{self.counter}"

    def update(self, tokens, calendar_id, external_id, entry, *, restore=False):
        self.calls.append(("update", external_id, entry.start_utc))
        self._maybe_fail()

    def delete(self, tokens, calendar_id, external_id):
        self.calls.append(("delete", external_id))


@pytest.fixture
def cal(w, monkeypatch):  # noqa: F811
    from app.api.v1.endpoints import calendar_sync as endpoint

    for model in (CalendarConnection, CalendarSettings, CalendarSyncItem, CalendarInvite, Event, EventRegistration, EventOrder, Training, TrainingEnrolment,
                  TrainingLiveSession):
        model.__table__.create(bind=w.db.get_bind(), checkfirst=True)
    w.client.app.include_router(endpoint.router, prefix=SYNC)
    fake = FakeCalendar()
    monkeypatch.setattr(calendar_sync, "get_provider", lambda key: fake)
    alerts, mails = [], []
    monkeypatch.setattr(calendar_sync, "_notify_admins", lambda tenant, category, title, message, metadata, key: alerts.append((category, message)))
    monkeypatch.setattr(calendar_invites, "send_email", lambda to, subject, text, ics, method: mails.append({"to": to, "method": method, "ics": ics}))
    w.fake, w.alerts, w.mails = fake, alerts, mails
    return w


def connect(w, provider="google"):  # noqa: F811
    started = w.as_user(w.people.admin).post(f"{SYNC}/connect/{provider}")
    assert started.status_code == 200, started.text
    state = parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]
    back = w.as_user(w.people.admin).get(f"{SYNC}/oauth/callback/{provider}", params={"code": "good", "state": state}, follow_redirects=False)
    assert back.status_code == 302 and "calendar_connected=true" in back.headers["location"]


# ---------------------------------------------------------------- connection

def test_the_enterprise_admin_connects_chooses_a_calendar_and_others_cannot(cal):
    assert cal.as_user(cal.people.coach).post(f"{SYNC}/connect/google").status_code == 403
    assert cal.as_user(cal.people.root).post(f"{SYNC}/connect/google").status_code == 403                 # Super Admin reads only
    connect(cal)
    shown = cal.as_user(cal.people.admin).get(f"{SYNC}/status").json()
    assert shown["connected"] is True and shown["status"] == "connected" and shown["account_email"] == "clinic@example.test" and shown["customer_invitations"] is True
    assert "access" not in json.dumps(shown).lower().replace("access_", "")                                 # no token anywhere
    assert cal.as_user(cal.people.root).get(f"{SYNC}/status", params={"tenant_id": str(cal.tenant)}).json()["connected"] is True
    assert [c["id"] for c in cal.as_user(cal.people.admin).get(f"{SYNC}/calendars").json()] == ["primary@x", "bookings@x"]
    chosen = cal.as_user(cal.people.admin).put(f"{SYNC}/settings", json={"calendar_id": "bookings@x", "customer_invitations": False}).json()
    assert chosen["calendar_name"] == "Bookings" and chosen["customer_invitations"] is False
    assert cal.as_user(cal.people.admin).put(f"{SYNC}/settings", json={"calendar_id": "nope"}).status_code == 422
    row = cal.db.query(CalendarConnection).one()
    assert row.access_token and "access-1" not in row.access_token                                           # stored encrypted
    assert cal.as_user(cal.people.admin).delete(f"{SYNC}/connection").json()["connected"] is False


def test_a_google_calendar_approved_only_in_part_is_not_connected(cal):
    cal.fake.required_scopes = ("https://www.googleapis.com/auth/calendar.events",)           # the fake account grants only "calendar"
    started = cal.as_user(cal.people.admin).post(f"{SYNC}/connect/google").json()
    state = parse_qs(urlparse(started["authorization_url"]).query)["state"][0]

    back = cal.as_user(cal.people.admin).get(f"{SYNC}/oauth/callback/google", params={"code": "good", "state": state}, follow_redirects=False)

    assert "calendar_connected=false" in back.headers["location"] and "reason=missing_permissions" in back.headers["location"]
    assert cal.db.query(CalendarConnection).count() == 0


# ---------------------------------------------------------------- sync

def test_a_confirmed_appointment_is_written_moved_and_removed(cal):
    connect(cal)
    b = book(cal, cal.people.priya, cal.make_service(), hour=10).json()
    scheduling_sync._booking(cal.db, UUID(b["id"]))
    [create] = cal.fake.calls
    assert create[0] == "create" and "Priya Sharma" in create[2]
    item = cal.db.query(CalendarSyncItem).one()
    assert (item.status, item.external_id, item.resource_type) == ("synced", "evt-1", "service_booking")
    scheduling_sync._booking(cal.db, UUID(b["id"]))
    assert len(cal.fake.calls) == 1                                                                          # nothing changed: nothing sent

    row = booking_row(cal, b["id"])
    row.starts_at, row.ends_at = row.starts_at + timedelta(days=1), row.ends_at + timedelta(days=1)
    cal.db.commit()
    scheduling_sync._booking(cal.db, row.id)
    assert cal.fake.calls[-1] == ("update", "evt-1", row.starts_at)

    cal.as_user(cal.people.priya).post(f"{API}/{b['id']}/cancel", json={})
    scheduling_sync._booking(cal.db, row.id)
    assert cal.fake.calls[-1] == ("delete", "evt-1") and cal.db.query(CalendarSyncItem).one().status == "removed"


def test_failures_never_touch_the_booking_and_are_reported_and_retried(cal):
    connect(cal)
    b = book(cal, cal.people.priya, cal.make_service(), hour=10).json()
    cal.fake.fail = ProviderError("Rate limit", code="provider_unavailable", retryable=True)
    scheduling_sync._booking(cal.db, UUID(b["id"]))
    item = cal.db.query(CalendarSyncItem).one()
    assert item.status == "failed" and item.attempts == 1 and item.last_error == "Rate limit" and booking_row(cal, b["id"]).status == "confirmed"
    assert cal.alerts[0][0] == "calendar_sync_failed" and "remains confirmed" in cal.alerts[0][1]
    assert cal.as_user(cal.people.admin).get(f"{SYNC}/items", params={"status": "failed"}).json()["total"] == 1

    cal.fake.fail = None
    retried = cal.as_user(cal.people.admin).post(f"{SYNC}/items/{item.id}/retry").json()
    assert retried["item"]["status"] == "synced" and retried["item"]["external_id"] == "evt-1"          # the failed create never made one


def test_an_event_deleted_externally_is_flagged_not_recreated_until_asked(cal):
    connect(cal)
    b = book(cal, cal.people.priya, cal.make_service(), hour=10).json()
    scheduling_sync._booking(cal.db, UUID(b["id"]))
    row = booking_row(cal, b["id"])
    row.starts_at, row.ends_at = row.starts_at + timedelta(hours=1), row.ends_at + timedelta(hours=1)
    cal.db.commit()
    cal.fake.fail = NotFoundExternally()
    scheduling_sync._booking(cal.db, row.id)
    item = cal.db.query(CalendarSyncItem).one()
    assert item.status == "missing_externally" and cal.alerts[-1][0] == "calendar_event_missing"
    cal.fake.fail = NotFoundExternally()                                                                    # still deleted
    scheduling_sync._booking(cal.db, row.id)
    assert [c[0] for c in cal.fake.calls].count("create") == 1 and len(cal.alerts) == 1                      # not silently recreated, told once
    cal.fake.fail = NotFoundExternally()
    cal.as_user(cal.people.admin).post(f"{SYNC}/items/{item.id}/retry")
    assert [c[0] for c in cal.fake.calls].count("create") == 2 and cal.db.query(CalendarSyncItem).one().status == "synced"


def test_an_expired_authorization_asks_for_a_reconnect(cal):
    connect(cal)
    b = book(cal, cal.people.priya, cal.make_service(), hour=10).json()
    cal.fake.fail = ProviderAuthError("Token revoked")
    scheduling_sync._booking(cal.db, UUID(b["id"]))
    assert cal.db.query(CalendarConnection).one().status == "reconnect_needed" and cal.alerts[0][0] == "calendar_reconnect_needed"
    assert cal.as_user(cal.people.admin).get(f"{SYNC}/status").json()["status"] == "reconnect_needed"


def test_a_group_slot_is_one_calendar_entry(cal):
    connect(cal)
    service = cal.make_service(max_participants=4)
    a = book(cal, cal.people.priya, service, hour=11).json()
    scheduling_sync._booking(cal.db, UUID(a["id"]))
    b = book(cal, cal.people.ravi, service, hour=11).json()
    scheduling_sync._booking(cal.db, UUID(b["id"]))
    assert [c[0] for c in cal.fake.calls] == ["create", "update"] and "(2 booked)" in cal.db.query(CalendarSyncItem).one().title


# ---------------------------------------------------------------- customer invitations

def test_the_customer_gets_an_invitation_its_updates_and_its_cancellation(cal):
    b = book(cal, cal.people.priya, cal.make_service(), hour=10).json()                                    # works without a connected calendar
    scheduling_sync._booking(cal.db, UUID(b["id"]))
    [first] = cal.mails
    assert first["to"] == cal.people.priya["email"].lower() and first["method"] == "REQUEST"
    assert f"UID:service-booking-{b['id']}@invigorate" in first["ics"] and "SEQUENCE:0" in first["ics"] and "METHOD:REQUEST" in first["ics"]
    assert "http" not in first["ics"]                                                                         # never a meeting link
    scheduling_sync._booking(cal.db, UUID(b["id"]))
    assert len(cal.mails) == 1                                                                                # nothing new: nothing sent

    row = booking_row(cal, b["id"])
    row.starts_at, row.ends_at = row.starts_at + timedelta(days=1), row.ends_at + timedelta(days=1)
    cal.db.commit()
    scheduling_sync._booking(cal.db, row.id)
    assert cal.mails[-1]["method"] == "REQUEST" and "SEQUENCE:1" in cal.mails[-1]["ics"]
    cal.as_user(cal.people.priya).post(f"{API}/{b['id']}/cancel", json={})
    scheduling_sync._booking(cal.db, row.id)
    assert cal.mails[-1]["method"] == "CANCEL" and "SEQUENCE:2" in cal.mails[-1]["ics"] and "STATUS:CANCELLED" in cal.mails[-1]["ics"]
    log = cal.as_user(cal.people.admin).get(f"{SYNC}/invites").json()
    assert [i["method"] for i in log["items"]] == ["CANCEL", "REQUEST", "REQUEST"]


def test_no_invitation_while_payment_is_pending_or_when_switched_off(cal):
    paid = book(cal, cal.people.priya, cal.make_service(price=300, provider=False), hour=10).json()
    assert paid["status"] == "pending"
    scheduling_sync._booking(cal.db, UUID(paid["id"]))
    assert cal.mails == []
    cal.db.add(CalendarSettings(tenant_id=cal.tenant, customer_invitations=False))
    cal.db.commit()
    free = book(cal, cal.people.ravi, cal.make_service(name="Free Check"), hour=11).json()
    scheduling_sync._booking(cal.db, UUID(free["id"]))
    assert cal.mails == []


def test_a_failed_invitation_is_kept_and_sent_again(cal, monkeypatch):
    def refuse(*a, **k):
        raise ConnectionRefusedError("SMTP down")

    monkeypatch.setattr(calendar_invites, "send_email", refuse)
    b = book(cal, cal.people.priya, cal.make_service(), hour=10).json()
    scheduling_sync._booking(cal.db, UUID(b["id"]))
    row = cal.db.query(CalendarInvite).one()
    assert row.status == "failed" and "SMTP down" in row.last_error
    monkeypatch.setattr(calendar_invites, "send_email", lambda *a, **k: cal.mails.append(a))
    assert calendar_invites.retry_failed(cal.db) == {"retried": 1, "sent": 1} and cal.db.query(CalendarInvite).one().status == "sent"


def test_event_and_training_sessions_reach_the_calendar_and_their_attendees(cal):
    connect(cal)
    start = datetime.utcnow().replace(microsecond=0) + timedelta(days=5)
    event = Event(tenant_id=cal.tenant, enterprise_id=cal.ent.id, title="Wellness Week", description="", category="x", start_date=start, end_date=start + timedelta(days=1),
                  time_zone="UTC", delivery_mode="in_person", pricing_type="free", ticket_types=[], status="published", organiser_name="Calm Clinic",
                  sessions=[{"id": "s1", "title": "Opening", "session_date": start.date().isoformat(), "start_time": "10:00", "end_time": "11:00"}])
    training = Training(tenant_id=cal.tenant, enterprise_id=cal.ent.id, title="Mindful Leadership", category="x", status="published", delivery_mode="online",
                        time_zone="UTC", sections=[], assessments=[], assignments=[], moderation_history=[])
    self_paced = Training(tenant_id=cal.tenant, enterprise_id=cal.ent.id, title="Self Study", category="x", status="published", delivery_mode="self_paced",
                          time_zone="UTC", sections=[], assessments=[], assignments=[], moderation_history=[])
    cal.db.add_all([event, training, self_paced])
    cal.db.flush()
    reg = EventRegistration(event_id=event.id, participant_name="Ann", participant_email="ann@example.test", status="confirmed", qr_code=uuid4().hex[:12])
    cal.db.add_all([reg, TrainingLiveSession(training_id=training.id, title="Live Q&A", scheduled_at=start, duration_minutes="45"),
                    TrainingEnrolment(training_id=training.id, participant_name="Lee", participant_email="lee@example.test", status="enrolled", qr_code=uuid4().hex[:12]),
                    TrainingEnrolment(training_id=self_paced.id, participant_name="Sam", participant_email="sam@example.test", status="enrolled", qr_code=uuid4().hex[:12])])
    cal.db.commit()

    scheduling_sync._event(cal.db, event.id)
    scheduling_sync._training(cal.db, training.id)
    scheduling_sync._training(cal.db, self_paced.id)
    kinds = {i.resource_type for i in cal.db.query(CalendarSyncItem).all()}
    assert kinds == {"event_session", "training_session"}                                                    # nothing for the self-paced training
    assert sorted((m["to"], m["method"]) for m in cal.mails) == [("ann@example.test", "REQUEST"), ("lee@example.test", "REQUEST")]
    assert any(f"UID:event-{event.id}-s1@invigorate" in m["ics"] for m in cal.mails)

    reg.status = "cancelled"
    cal.db.commit()
    scheduling_sync._event(cal.db, event.id)
    assert cal.mails[-1]["to"] == "ann@example.test" and cal.mails[-1]["method"] == "CANCEL"
    event.status = "cancelled"
    cal.db.commit()
    scheduling_sync._event(cal.db, event.id)
    assert cal.fake.calls[-1][0] == "delete"                                                                 # the cancelled event leaves the calendar


# ---------------------------------------------------------------- an Event whose sessions have no schedule

UNSCHEDULED = [{"id": "s1", "title": "Opening", "session_date": "2030-01-01"}]                     # a date but no start time


def scheduled(start, sid="s2", title="Workshop"):
    return {"id": sid, "title": title, "session_date": start.date().isoformat(), "start_time": "10:00", "end_time": "11:00"}


def make_event(cal, sessions, **extra):  # noqa: F811
    start = datetime.utcnow().replace(microsecond=0) + timedelta(days=5)
    values = dict(tenant_id=cal.tenant, enterprise_id=cal.ent.id, title="Wellness Week", description="", category="x", start_date=start,
                  end_date=start + timedelta(days=2), time_zone="UTC", delivery_mode="in_person", pricing_type="free", ticket_types=[], status="published",
                  organiser_name="Calm Clinic", sessions=sessions)
    event = Event(**{**values, **extra})
    cal.db.add(event)
    cal.db.flush()
    cal.db.add(EventRegistration(event_id=event.id, participant_name="Ann", participant_email="ann@example.test", status="confirmed", qr_code=uuid4().hex[:12]))
    cal.db.commit()
    return event


def items(cal):  # noqa: F811
    """(type, session id, status) of every calendar item."""
    return sorted((i.resource_type, i.scope, i.status) for i in cal.db.query(CalendarSyncItem).all())


def change(cal, event, **values):  # noqa: F811
    for key, value in values.items():
        setattr(event, key, value)
    cal.db.commit()
    scheduling_sync._event(cal.db, event.id)


@pytest.mark.parametrize("sessions", [
    UNSCHEDULED,
    [{"id": "s1", "title": "Opening"}],
    [{"id": "s1", "session_date": "2030-01-01", "start_time": "soon"}, {"id": "s2", "start_time": "10:00"}],
])
def test_an_event_with_no_scheduled_session_is_written_as_the_whole_event(cal, sessions):
    connect(cal)
    event = make_event(cal, sessions)
    scheduling_sync._event(cal.db, event.id)
    assert items(cal) == [("event", "", "synced")]
    assert [(c[0], c[2], c[3]) for c in cal.fake.calls] == [("create", "Wellness Week", event.start_date)]


def test_one_scheduled_session_keeps_the_calendar_to_sessions_only(cal):
    connect(cal)
    event = make_event(cal, [])
    change(cal, event, sessions=[*UNSCHEDULED, scheduled(event.start_date)])
    assert items(cal) == [("event_session", "s2", "synced")]


def test_repeating_the_sync_and_resyncing_never_duplicates_the_whole_event(cal):
    connect(cal)
    event = make_event(cal, UNSCHEDULED)
    scheduling_sync._event(cal.db, event.id)
    scheduling_sync._event(cal.db, event.id)
    for _ in range(2):
        resynced = cal.as_user(cal.people.admin).post(f"{SYNC}/resync")
        assert resynced.status_code == 200 and resynced.json()["created"] == 0 and resynced.json()["failed"] == 0, resynced.text
    assert [c[0] for c in cal.fake.calls].count("create") == 1
    assert items(cal) == [("event", "", "synced")]


def test_scheduling_a_session_later_replaces_the_whole_event_and_back_again(cal):
    connect(cal)
    event = make_event(cal, UNSCHEDULED)
    scheduling_sync._event(cal.db, event.id)

    change(cal, event, sessions=[scheduled(event.start_date)])
    assert items(cal) == [("event", "", "removed"), ("event_session", "s2", "synced")]
    assert ("delete", "evt-1") in cal.fake.calls

    change(cal, event, sessions=list(UNSCHEDULED))                                     # its schedule is taken away again
    assert items(cal) == [("event", "", "synced"), ("event_session", "s2", "removed")]
    assert ("delete", "evt-2") in cal.fake.calls

    change(cal, event, status="cancelled")
    assert items(cal) == [("event", "", "removed"), ("event_session", "s2", "removed")]
    assert ("delete", "evt-3") in cal.fake.calls


@pytest.mark.parametrize("extra", [{"start_date": None}, {"end_date": datetime(2001, 1, 1)}, {"status": "draft"}])
def test_the_whole_event_needs_valid_dates_and_to_be_published(cal, extra):
    connect(cal)
    event = make_event(cal, UNSCHEDULED, **extra)
    scheduling_sync._event(cal.db, event.id)
    assert items(cal) == [] and cal.fake.calls == []


def test_the_whole_event_fallback_sends_customers_nothing(cal, monkeypatch):
    connect(cal)
    event = make_event(cal, UNSCHEDULED)
    scheduling_sync._event(cal.db, event.id)
    assert cal.mails == []

    # An invitation that failed while the Event had no sessions is not sent again from the business's fallback entry.
    change(cal, event, sessions=[])
    assert [m["method"] for m in cal.mails] == ["REQUEST"]
    row = cal.db.query(CalendarInvite).one()
    row.status = "failed"
    cal.db.commit()
    change(cal, event, sessions=list(UNSCHEDULED))
    assert calendar_invites.retry_failed(cal.db) == {"retried": 0, "sent": 0}
    assert len(cal.mails) == 1


# ---------------------------------------------------------------- the adapters (fake HTTP)

class Http:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        status, body = self.responses.pop(0)
        return SimpleNamespace(status_code=status, content=json.dumps(body).encode() if body is not None else b"", json=lambda: body)


def entry():
    return CalendarEntry(key=f"service_booking:{uuid4()}:", title="Physio: Priya", start_utc=datetime(2026, 12, 10, 4, 30), end_utc=datetime(2026, 12, 10, 5, 30),
                         description="Booking SB-1", location="Clinic")


def test_google_writes_with_its_own_event_id_and_reads_a_deleted_event(monkeypatch):
    monkeypatch.setattr("app.core.config.settings.GOOGLE_CALENDAR_CLIENT_ID", "cid")
    monkeypatch.setattr("app.core.config.settings.GOOGLE_CALENDAR_CLIENT_SECRET", "secret")
    http = Http((200, {"id": "abc"}), (404, {"error": {"message": "Not Found"}}), (410, None), (401, {}))     # create, update's read, delete, list
    google = GoogleCalendar(session=http)
    item = entry()
    tokens = Tokens("t")
    assert google.create(tokens, "bookings@x", item) == "abc"
    method, url, kwargs = http.calls[0]
    assert method == "POST" and url.endswith("/calendars/bookings%40x/events") and kwargs["json"]["id"] == GoogleCalendar.event_id(item.key)
    assert set(kwargs["json"]["id"]) <= set("0123456789abcdefghijklmnopqrstuv") and kwargs["json"]["start"] == {"dateTime": "2026-12-10T04:30:00Z"}
    with pytest.raises(NotFoundExternally):
        google.update(tokens, None, "abc", item)
    google.delete(tokens, None, "abc")                                                                        # 410 Gone: already deleted, fine
    with pytest.raises(ProviderAuthError):
        google.list_calendars(tokens)


def test_outlook_writes_utc_times_with_a_transaction_id(monkeypatch):
    monkeypatch.setattr("app.core.config.settings.MICROSOFT_CALENDAR_CLIENT_ID", "cid")
    monkeypatch.setattr("app.core.config.settings.MICROSOFT_CALENDAR_CLIENT_SECRET", "secret")
    http = Http((201, {"id": "AAMk1"}))
    outlook = OutlookCalendar(session=http)
    item = entry()
    assert outlook.create(Tokens("t"), None, item) == "AAMk1"
    method, url, kwargs = http.calls[0]
    assert url.endswith("/me/events") and kwargs["json"]["transactionId"] == item.key[:200]
    assert kwargs["json"]["start"] == {"dateTime": "2026-12-10T04:30:00", "timeZone": "UTC"} and "Calendars.ReadWrite" in outlook.scopes
    assert "login.microsoftonline.com/common/oauth2/v2.0/authorize" in outlook.authorize_url("s", "https://api.test/cb")


def test_the_invitation_email_carries_the_calendar_part_outlook_and_gmail_read(monkeypatch):
    sent = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            self.host = host

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self):
            pass

        def login(self, user, password):
            pass

        def send_message(self, msg):
            sent.append(msg)

    monkeypatch.setattr(calendar_invites.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr("app.core.config.settings.CALENDAR_INVITE_FROM", "bookings@invigorate.test")
    from app.services.schedule_entries import Entry

    e = Entry(resource_type="service_booking", resource_id=uuid4(), scope="", tenant_id=None, title="Physio, with Calm Clinic; room 2", start_utc=datetime(2026, 12, 10, 4, 30),
              end_utc=datetime(2026, 12, 10, 5, 30), active=True, uid="service-booking-x@invigorate", customer_description="Booking reference: SB-1\n" + "x" * 120)
    ics = calendar_invites.build_ics(e, "priya@example.test", "Priya", "REQUEST", 3)
    calendar_invites.send_email("priya@example.test", "Invitation", "text", ics, "REQUEST")
    [msg] = sent
    parts = [p.get_content_type() for p in msg.walk()]
    assert "text/calendar" in parts and "application/ics" in parts and msg["From"] == "bookings@invigorate.test"
    calendar = next(p for p in msg.walk() if p.get_content_type() == "text/calendar")
    assert calendar.get_param("method") == "REQUEST"
    assert "SUMMARY:Physio\, with Calm Clinic\; room 2" in ics and "SEQUENCE:3" in ics and "DTSTART:20261210T043000Z" in ics
    assert all(len(line.encode()) <= 75 for line in ics.split("\r\n"))                                       # folded as RFC 5545 requires
