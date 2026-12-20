"""Meetings and calendars together: one entry per appointment when Google Meet and Calendar Sync use the same calendar, the meeting link in the
business's calendar only, the Training's curriculum Live lessons, local times in invitations, and the .ics exports. Nothing leaves the process."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.models.calendar_sync_model import CalendarConnection, CalendarInvite, CalendarSyncItem
from app.models.meeting_model import MeetingAudit, MeetingConnection, MeetingLink, MeetingMerchantSettings, MeetingProviderSetting
from app.models.training_model import Training, TrainingEnrolment, TrainingProgress
from app.services import calendar_invites, calendar_sync, meeting_service as ms, scheduling_sync, training_live_lessons
from app.services.calendar_service import event_to_ics
from app.services.meeting_providers.base import MeetingResult, Tokens
from app.services.schedule_entries import Entry, booking_invite_entry, booking_sync_entry
from app.services.service_booking_service import Actor
from tests.test_calendar_sync_and_invites import cal, connect  # noqa: F401
from tests.test_service_bookings import API, book, booking_row, w  # noqa: F401

ACCOUNT = "clinic@example.test"          # the account the fake calendar connects as


class FakeMeet:
    def __init__(self):
        self.calls, self.counter = [], 0

    def configured(self):
        return True

    def create(self, tokens, spec):
        self.counter += 1
        self.calls.append(("create", spec.title, spec.start_utc))
        return MeetingResult(f"meet{self.counter}", f"https://meet.google.test/{self.counter}")

    def update(self, tokens, external_id, spec):
        self.calls.append(("update", external_id, spec.start_utc))

    def delete(self, tokens, external_id):
        self.calls.append(("delete", external_id))


@pytest.fixture
def meet(cal, monkeypatch):  # noqa: F811
    for model in (MeetingConnection, MeetingLink, MeetingMerchantSettings, MeetingProviderSetting, MeetingAudit, TrainingProgress):
        model.__table__.create(bind=cal.db.get_bind(), checkfirst=True)
    fake = FakeMeet()
    connection = MeetingConnection(id=uuid4(), tenant_id=cal.tenant, provider="google_meet", status="connected", account_email=ACCOUNT, access_token="x", refresh_token="y")
    cal.db.add(connection)
    cal.db.commit()
    tokens = Tokens("access", "refresh", datetime.utcnow() + timedelta(hours=1), "meetings")
    monkeypatch.setattr(ms, "get_provider", lambda key: fake)
    monkeypatch.setattr(ms, "platform_enabled", lambda db, key: True)
    monkeypatch.setattr(ms, "merchant_settings", lambda db, tenant: SimpleNamespace(default_provider="google_meet", auto_generate=True))
    monkeypatch.setattr(ms, "_connection", lambda db, tenant, key: connection)
    monkeypatch.setattr(ms, "_usable_tokens", lambda db, conn: tokens)
    monkeypatch.setattr(ms, "_provider_call_for", lambda db, row: (fake, tokens))
    monkeypatch.setattr(ms, "_dispatch", lambda fn, *a, **k: None)
    cal.meet, cal.meet_connection = fake, connection
    return cal


def unfold(ics):
    return ics.replace("\r\n ", "")


def calls(w, kind):  # noqa: F811
    return [c for c in w.fake.calls if c[0] == kind]


def online_booking(w, **extra):  # noqa: F811
    service = w.make_service(delivery_modes=["virtual"])
    resp = book(w, w.people.priya, service, hour=10, **extra)
    assert resp.status_code == 201, resp.text
    return booking_row(w, resp.json()["id"])


# ---------------------------------------------------------------- the link: the business's calendar only

def test_the_business_entry_carries_the_meeting_link_and_nothing_a_customer_gets_does(meet):
    connect(meet)
    booking = online_booking(meet)

    merchant = booking_sync_entry(meet.db, booking)
    customer = booking_invite_entry(meet.db, booking)
    scheduling_sync._booking(meet.db, booking.id)

    assert "Meeting link: https://meet.google.test/1" in merchant.merchant_description and merchant.merchant_location == "https://meet.google.test/1"
    assert "meet.google" not in (customer.customer_description + (customer.location or "")) and customer.merchant_location is None
    assert all("http" not in m["ics"] for m in meet.mails) and meet.mails


def test_generated_at_says_it_is_utc(meet):
    booking = online_booking(meet)

    state = meet.as_user(meet.people.admin).get(f"{API}/{booking.id}/meeting").json()

    assert state["generated_at"].endswith(("Z", "+00:00"))


# ---------------------------------------------------------------- one entry, not two

def test_with_the_same_google_account_the_meet_event_is_the_calendar_entry(meet):
    connect(meet)
    booking = online_booking(meet)

    scheduling_sync._booking(meet.db, booking.id)
    calendar_sync.resync_upcoming(meet.db, meet.tenant)

    item = meet.db.query(CalendarSyncItem).one()
    assert (item.external_id, item.meeting_hosted, item.status) == ("meet1", True, "synced")
    assert calls(meet, "create") == [] and calls(meet, "delete") == [] and calls(meet, "update")[0][1] == "meet1"


def test_resync_removes_the_duplicate_written_before(meet):
    connect(meet)
    booking = online_booking(meet)
    meet.db.query(MeetingLink).update({MeetingLink.status: "none"})             # synced while there was no meeting yet
    meet.db.commit()
    scheduling_sync._booking(meet.db, booking.id)
    assert meet.db.query(CalendarSyncItem).one().external_id == "evt-1"
    meet.db.query(MeetingLink).update({MeetingLink.status: "created"})
    meet.db.commit()

    done = calendar_sync.resync_upcoming(meet.db, meet.tenant)

    item = meet.db.query(CalendarSyncItem).one()
    assert done["removed"] == 1 and ("delete", "evt-1") in meet.fake.calls and item.external_id == "meet1" and item.meeting_hosted is True


@pytest.mark.parametrize("account,calendar_id", [("someone.else@example.test", None), (ACCOUNT, "bookings@x")])
def test_another_account_or_another_calendar_keeps_its_own_entry(meet, account, calendar_id):
    connect(meet)
    meet.meet_connection.account_email = account
    meet.db.query(CalendarConnection).update({CalendarConnection.calendar_id: calendar_id})
    meet.db.commit()
    booking = online_booking(meet)

    scheduling_sync._booking(meet.db, booking.id)

    item = meet.db.query(CalendarSyncItem).one()
    assert item.external_id == "evt-1" and not item.meeting_hosted and calls(meet, "create")


def test_when_the_meeting_is_removed_the_entry_is_written_on_its_own(meet):
    connect(meet)
    booking = online_booking(meet)
    scheduling_sync._booking(meet.db, booking.id)
    ms.remove_generated_row(meet.db, meet.db.query(MeetingLink).filter(MeetingLink.resource_type == "service_booking").one())

    scheduling_sync._booking(meet.db, booking.id)

    item = meet.db.query(CalendarSyncItem).one()
    assert item.external_id == "evt-1" and item.meeting_hosted is False and item.status == "synced"


def test_a_deleted_meet_event_is_restored_on_resync_not_replaced(meet):
    connect(meet)
    booking = online_booking(meet)
    scheduling_sync._booking(meet.db, booking.id)
    meet.db.query(CalendarSyncItem).update({CalendarSyncItem.status: "missing_externally"})
    meet.db.commit()

    calendar_sync.resync_upcoming(meet.db, meet.tenant)

    item = meet.db.query(CalendarSyncItem).one()
    assert calls(meet, "create") == [] and (item.external_id, item.meeting_hosted, item.status) == ("meet1", True, "synced")


def test_cancelling_leaves_the_meet_event_to_the_meeting_service(meet):
    connect(meet)
    booking = online_booking(meet)
    scheduling_sync._booking(meet.db, booking.id)

    meet.as_user(meet.people.priya).post(f"{API}/{booking.id}/cancel", json={})
    scheduling_sync._booking(meet.db, booking.id)

    assert ("delete", "meet1") in meet.meet.calls and calls(meet, "delete") == []
    assert meet.db.query(CalendarSyncItem).one().status == "removed"


# ---------------------------------------------------------------- curriculum Live lessons

def a_training(w, **lesson):  # noqa: F811
    when = (datetime.utcnow() + timedelta(days=6)).replace(hour=9, minute=0, second=0, microsecond=0)
    item = {"id": str(uuid4()), "type": "live", "title": "Breathing class", "scheduled_at": when.isoformat(), "duration": 45, **lesson}
    training = Training(tenant_id=w.tenant, enterprise_id=w.ent.id, title="Calm Course", category="x", status="published", delivery_mode="online", time_zone="Asia/Kolkata",
                        instructor_id=UUID(w.people.coach["id"]), instructor_name="Coach Alex", sections=[{"id": "sec1", "title": "Week 1", "lessons": [item]}],
                        assessments=[], assignments=[], moderation_history=[])
    w.db.add(training)
    w.db.flush()
    w.db.add(TrainingEnrolment(training_id=training.id, participant_name="Lee", participant_email="lee@example.test", status="enrolled", qr_code=uuid4().hex[:12]))
    w.db.commit()
    return training, item["id"], when - timedelta(hours=5, minutes=30)


def saved_lesson(w, training):  # noqa: F811
    w.db.expire_all()
    return w.db.get(Training, training.id).sections[0]["lessons"][0]


def test_a_live_lesson_gets_a_meeting_a_calendar_entry_and_an_invitation(meet):
    connect(meet)
    training, lesson_id, start_utc = a_training(meet)

    scheduling_sync._training(meet.db, training.id)

    assert meet.meet.calls == [("create", "Breathing class", start_utc)]                  # the lesson's time is read in the Training's zone
    assert saved_lesson(meet, training)["meeting_link"] == "https://meet.google.test/1"
    item = meet.db.query(CalendarSyncItem).one()
    assert (item.resource_type, item.scope, item.external_id, item.starts_at) == ("training_lesson", lesson_id, "meet1", start_utc)
    [mail] = meet.mails
    assert mail["to"] == "lee@example.test" and f"UID:training-lesson-{training.id}-{lesson_id}@invigorate" in unfold(mail["ics"]) and "http" not in unfold(mail["ics"])

    scheduling_sync._training(meet.db, training.id)                                        # nothing changed: nothing new
    assert len(meet.meet.calls) == 1 and len(meet.mails) == 1


def test_moving_and_deleting_a_lesson_follow_through(meet):
    connect(meet)
    training, lesson_id, start_utc = a_training(meet)
    scheduling_sync._training(meet.db, training.id)

    sections = [dict(training.sections[0])]
    lesson = {**saved_lesson(meet, training), "scheduled_at": (datetime.fromisoformat(sections[0]["lessons"][0]["scheduled_at"]) + timedelta(days=1)).isoformat()}
    row = meet.db.get(Training, training.id)
    row.sections = [{**row.sections[0], "lessons": [lesson]}]
    meet.db.commit()
    scheduling_sync._training(meet.db, training.id)

    assert ("update", "meet1", start_utc + timedelta(days=1)) in meet.meet.calls
    assert meet.db.query(CalendarSyncItem).one().starts_at == start_utc + timedelta(days=1) and "SEQUENCE:1" in meet.mails[-1]["ics"]

    row = meet.db.get(Training, training.id)
    row.sections = [{**row.sections[0], "lessons": []}]
    meet.db.commit()
    scheduling_sync._training(meet.db, training.id)

    assert ("delete", "meet1") in meet.meet.calls and meet.db.query(MeetingLink).count() == 0
    assert meet.db.query(CalendarSyncItem).one().status == "removed" and meet.mails[-1]["method"] == "CANCEL"
    before = len(meet.mails)
    scheduling_sync._training(meet.db, training.id)
    assert len(meet.mails) == before                                                       # cancelled once


def test_a_link_the_author_typed_is_kept_and_no_meeting_is_created(meet):
    connect(meet)
    training, _, _ = a_training(meet, meeting_link="https://zoom.test/typed")

    scheduling_sync._training(meet.db, training.id)

    assert meet.meet.calls == [] and saved_lesson(meet, training)["meeting_link"] == "https://zoom.test/typed"
    assert meet.db.query(MeetingLink).one().manual_link == "https://zoom.test/typed"


def test_a_copy_of_a_training_does_not_reuse_the_generated_meeting(meet):
    from app.services.training_service import _drop_generated_lesson_links

    training, _, _ = a_training(meet)
    scheduling_sync._training(meet.db, training.id)
    meet.db.expire_all()
    original = meet.db.get(Training, training.id)
    typed = {"id": str(uuid4()), "type": "live", "meeting_link": "https://zoom.test/typed"}
    clone = SimpleNamespace(sections=[{**original.sections[0], "lessons": [dict(original.sections[0]["lessons"][0]), typed]}])

    _drop_generated_lesson_links(meet.db, training.id, clone)

    assert [item["meeting_link"] for item in clone.sections[0]["lessons"]] == [None, "https://zoom.test/typed"]


def test_drafts_unscheduled_and_recorded_lessons_are_not_calendar_entries(meet):
    for extra in ({"is_draft": True}, {"scheduled_at": None, "schedule": "Tue 7:00 AM"}, {"type": "video"}):
        training, _, _ = a_training(meet, **extra)
        assert training_live_lessons.lessons(training) == []


def test_publishing_off_removes_the_lesson_meeting(meet):
    training, _, _ = a_training(meet)
    scheduling_sync._training(meet.db, training.id)
    training = meet.db.get(Training, training.id)
    training.status = "unpublished"
    meet.db.commit()

    ms.on_training_status(meet.db, training, "published", "unpublished")

    assert ("delete", "meet1") in meet.meet.calls and saved_lesson(meet, training)["meeting_link"] is None


def test_an_enrolled_learner_sees_the_lesson_and_a_locked_one_has_no_link(meet):
    training, lesson_id, _ = a_training(meet)
    scheduling_sync._training(meet.db, training.id)
    training = meet.db.get(Training, training.id)

    [open_item] = ms.customer_training(meet.db, training, "lee@example.test")["sessions"]
    later = (datetime.utcnow() + timedelta(days=3)).isoformat()
    training.sections = [{**training.sections[0], "lessons": [{**training.sections[0]["lessons"][0], "release_rule": {"mode": "date", "date": later}}]}]
    meet.db.commit()
    [locked] = ms.customer_training(meet.db, training, "lee@example.test")["sessions"]

    assert open_item["session_id"] == lesson_id and open_item["meeting_link"] == "https://meet.google.test/1"
    assert locked["link_ready"] is False and locked["meeting_link"] is None


def test_the_assigned_instructor_sees_live_lessons_in_the_platform_calendar(meet):
    from app.services import unified_calendar

    training, lesson_id, start_utc = a_training(meet)
    day = start_utc.date()
    coach = Actor(id=UUID(meet.people.coach["id"]), role="provider", tenant_id=meet.tenant)
    other = Actor(id=uuid4(), role="provider", tenant_id=meet.tenant)

    def lessons_for(actor):
        feed = unified_calendar.feed(meet.db, actor, date_from=day - timedelta(days=1), date_to=day + timedelta(days=1), tz_name="Asia/Kolkata", modules=["training"])
        return [i for i in feed["items"] if i["kind"] == "training_session"]

    [mine] = lessons_for(coach)
    assert mine["session_id"] == lesson_id and mine["title"] == "Breathing class" and lessons_for(other) == []


# ---------------------------------------------------------------- what people read

def test_invitation_times_are_written_in_the_listings_zone():
    at = datetime(2026, 12, 17, 3, 30)

    assert calendar_invites.when_text(at, "Asia/Kolkata") == "17 Dec 2026, 09:00 IST"
    assert calendar_invites.when_text(at, "Asia/Dubai") == "17 Dec 2026, 07:30 UTC+04:00"
    assert calendar_invites.when_text(at, None) == calendar_invites.when_text(at, "Not/AZone") == "17 Dec 2026, 03:30 UTC"


@pytest.mark.parametrize("kind,thing,closing", [("event_session", "event", "Your event registration is confirmed."),
                                                  ("training_lesson", "course", "Your course enrolment is confirmed.")])
def test_events_and_courses_are_not_called_bookings(kind, thing, closing):
    def made(word):
        return Entry(resource_type=kind, resource_id=uuid4(), scope="s", tenant_id=None, title="T", start_utc=datetime(2026, 12, 17, 3, 30), end_utc=datetime(2026, 12, 17, 4, 30),
                     active=True, uid="u", customer_description=f"Online: open the {word} in the Invigorate Health app to join.", time_zone="Asia/Kolkata")

    _, text = calendar_invites._text(made(thing), "REQUEST")

    assert f"open the {thing}" in text and closing in text and "09:00 IST" in text and "Your booking" not in text
    assert made(thing).fingerprint("customer") == made("booking").fingerprint("customer")        # new wording alone sends nobody a new invitation


def an_event(**extra):
    values = dict(id=uuid4(), title="Wellness Week", description="", start_date=datetime(2026, 12, 21, 16, 0), end_date=datetime(2026, 12, 21, 18, 0),
                  time_zone="Asia/Kolkata", delivery_mode="online", venue=None,
                  sessions=[{"id": "s1", "title": "Opening", "session_date": "2026-12-21", "start_time": "16:30", "end_time": "17:30"}])
    values.update(extra)
    return SimpleNamespace(**values)


def test_an_event_file_says_how_to_join_and_gives_links_only_when_asked_for_the_business():
    public = event_to_ics(an_event())
    staff = event_to_ics(an_event(), meetings={"": ("https://meet.test/all", "123"), "s1": ("https://meet.test/s1", None)})

    assert "http" not in public and public.count("open the event to join") == 2 and public.count("LOCATION:Online") == 2
    assert "DTSTART:20261221T110000Z" in public                                                   # 16:30 IST
    assert "https://meet.test/all" in staff and "https://meet.test/s1" in staff and "Passcode: 123" in staff


def test_a_session_without_its_own_meeting_is_joined_through_the_events(monkeypatch):
    from app.services import event_service

    event = SimpleNamespace(id=uuid4(), meeting_link="https://meet.test/all", meeting_provider="zoom",
                            sessions=[{"id": "a"}, {"id": "b", "meeting_link": "https://meet.test/b"}])
    monkeypatch.setattr(event_service, "_get_event_or_404", lambda db, event_id: event)
    monkeypatch.setattr(event_service, "_is_owning_staff", lambda *a: True)

    a = event_service.get_session_meeting_link_service(None, event.id, "a", {"email": "x@example.test"})
    b = event_service.get_session_meeting_link_service(None, event.id, "b", {"email": "x@example.test"})

    assert (a["meeting_link"], a["meeting_scope"]) == ("https://meet.test/all", "event")
    assert (b["meeting_link"], b["meeting_scope"]) == ("https://meet.test/b", "session")


# ---------------------------------------------------------------- the Enterprise 500

@pytest.mark.parametrize("stored,shown", [("approved", "active"), ("active", "active"), ("something_old", "draft")])
def test_an_unexpected_stored_status_never_breaks_reading_an_enterprise(stored, shown):
    from app.models.enterprise_model import Enterprise
    from app.schemas.enterprise_schema import EnterpriseDetailResponse
    from app.services.response_mappers import map_enterprise_detail

    row = Enterprise(id=uuid4(), tenant_id=uuid4(), business_short_name="Dr Rao", business_legal_name="Dr Rao", business_email="rao@example.test", status=stored)

    answer = EnterpriseDetailResponse.model_validate(map_enterprise_detail(row))

    assert answer.status == shown and answer.status_label == shown
