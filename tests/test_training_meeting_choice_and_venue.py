"""The provider chosen with a lesson's own save (used from the first meeting, replaced when changed), and in-person Venue lessons in calendars,
invitations, the .ics file and the platform calendar. Providers and calendars are fakes: nothing leaves the process."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from app.api.v1.endpoints import training as training_endpoints
from app.models.calendar_sync_model import CalendarSyncItem
from app.models.meeting_model import MeetingConnection, MeetingLink
from app.models.training_model import Training
from app.schemas.training_schema import LessonCreate
from app.services import calendar_sync, meeting_service as ms, scheduling_sync, training_live_lessons, unified_calendar
from app.services.meeting_providers.base import Capabilities, MeetingResult, Tokens
from app.services.service_booking_service import Actor
from tests.test_calendar_meeting_fixes import a_training, meet, saved_lesson, unfold  # noqa: F401
from tests.test_calendar_sync_and_invites import cal, connect  # noqa: F401
from tests.test_service_bookings import w  # noqa: F401


class Provider:
    def __init__(self, key):
        self.key, self.calls = key, []

    def configured(self):
        return True

    def create(self, tokens, spec):
        self.calls.append("create")
        n = self.calls.count("create")
        return MeetingResult(f"{self.key}-{n}", f"https://{self.key}.test/{n}")

    def update(self, tokens, external_id, spec):
        self.calls.append("update")

    def delete(self, tokens, external_id):
        self.calls.append(f"delete {external_id}")


@pytest.fixture
def two(meet, monkeypatch):  # noqa: F811
    """Google Meet (the business default) and Zoom connected; Teams not. The background sync runs in line."""
    zoom = MeetingConnection(id=uuid4(), tenant_id=meet.tenant, provider="zoom", status="connected", account_email="z@example.test", access_token="x", refresh_token="y")
    meet.db.add(zoom)
    meet.db.commit()
    accounts = {"google_meet": meet.meet_connection, "zoom": zoom}
    providers = {key: Provider(key) for key in ("google_meet", "zoom", "teams")}
    tokens = Tokens("access", "refresh", datetime.utcnow() + timedelta(hours=1), "meetings")
    monkeypatch.setattr(ms, "get_provider", lambda key: providers[key])
    monkeypatch.setattr(ms, "_connection", lambda db, tenant, key: accounts.get(key))
    monkeypatch.setattr(ms, "_provider_call_for", lambda db, row: (providers[db.get(MeetingConnection, row.connection_id).provider], tokens))
    monkeypatch.setattr(scheduling_sync, "training_changed", lambda training_id: scheduling_sync._training(meet.db, training_id))
    meet.providers = providers
    return meet


def course(w, **extra):  # noqa: F811
    training, lesson_id, _ = a_training(w, **extra)
    training.sections = [{"id": "sec1", "title": "Week 1", "lessons": []}]
    w.db.commit()
    return training


def lesson(title="Breathing class", **extra):
    when = (datetime.utcnow() + timedelta(days=6)).replace(hour=9, minute=0, second=0, microsecond=0)
    return LessonCreate(**{"type": "live", "title": title, "scheduled_at": when.isoformat(), "duration": 45, **extra})


def add(w, training, payload):  # noqa: F811
    return training_endpoints.add_lesson(training.id, "sec1", payload, w.db, w.people.admin)["id"]


def put(w, training, lesson_id, payload):  # noqa: F811
    return training_endpoints.update_lesson(training.id, "sec1", lesson_id, payload, w.db, w.people.admin)


def stored(w, training, lesson_id):  # noqa: F811
    w.db.expire_all()
    items = w.db.get(Training, training.id).sections[0]["lessons"]
    return next(i for i in items if i["id"] == lesson_id)


def meeting(w, lesson_id):  # noqa: F811
    w.db.expire_all()
    return w.db.query(MeetingLink).filter(MeetingLink.scope == lesson_id).one_or_none()


def made(w):  # noqa: F811
    return {key: p.calls for key, p in w.providers.items() if p.calls}


def test_the_chosen_provider_makes_the_first_meeting(two):
    training = course(two)
    lesson_id = add(two, training, lesson(meeting_provider="zoom", auto_generate=True))
    assert made(two) == {"zoom": ["create"]}                                     # never the business default first
    item = stored(two, training, lesson_id)
    assert item["meeting_link"] == "https://zoom.test/1" and "meeting_provider" not in item and "auto_generate" not in item
    row = meeting(two, lesson_id)
    assert (row.provider, row.status) == ("zoom", "created")


def test_an_empty_provider_is_no_choice_and_an_unknown_one_is_refused(two):
    assert lesson(meeting_provider="").meeting_provider is None
    with pytest.raises(ValueError):
        lesson(meeting_provider="skype")


def test_without_a_choice_the_business_default_is_used(two):
    training = course(two)
    add(two, training, lesson())
    assert made(two) == {"google_meet": ["create"]}


@pytest.mark.parametrize("choice", [{"auto_generate": False}, {"meeting_provider": "other"}, {"meeting_provider": "teams"}])
def test_nothing_is_made_when_switched_off_or_the_provider_is_not_connected(two, choice):
    training = course(two)
    lesson_id = add(two, training, lesson(**choice))
    assert made(two) == {} and stored(two, training, lesson_id).get("meeting_link") is None        # and never another provider instead
    assert meeting(two, lesson_id).status == "none"


def test_changing_the_provider_replaces_the_meeting_once(two):
    training = course(two)
    lesson_id = add(two, training, lesson())
    put(two, training, lesson_id, lesson(meeting_provider="zoom"))
    assert made(two) == {"google_meet": ["create", "delete google_meet-1"], "zoom": ["create"]}
    assert stored(two, training, lesson_id)["meeting_link"] == "https://zoom.test/1"
    put(two, training, lesson_id, lesson(meeting_provider="zoom"))
    assert made(two)["zoom"].count("create") == 1 and meeting(two, lesson_id).manual_link is None


def test_changing_to_a_provider_that_is_not_connected_changes_nothing(two):
    training = course(two)
    lesson_id = add(two, training, lesson())
    with pytest.raises(HTTPException) as refused:
        put(two, training, lesson_id, lesson(title="Renamed", meeting_provider="teams"))
    two.db.rollback()
    assert refused.value.status_code == 409 and "Teams" in refused.value.detail
    assert made(two) == {"google_meet": ["create"]}
    item = stored(two, training, lesson_id)
    assert item["title"] == "Breathing class" and item["meeting_link"] == "https://google_meet.test/1"


def test_changing_the_provider_in_the_meeting_settings_replaces_it_too(two):
    training = course(two)
    lesson_id = add(two, training, lesson())
    target = training_live_lessons.target(two.db, two.db.get(Training, training.id), lesson_id)
    state = ms.save_settings(two.db, two.people.admin, target, {"provider"}, "zoom", None, None)
    assert state["provider"] == "zoom" and state["meeting_link"] == "https://zoom.test/1" and state["status"] == "created"
    assert made(two)["google_meet"] == ["create", "delete google_meet-1"]


def test_a_draft_lesson_keeps_the_choice_until_it_is_ready(two):
    training = course(two)
    lesson_id = add(two, training, lesson(meeting_provider="zoom", is_draft=True))
    assert made(two) == {} and meeting(two, lesson_id).provider == "zoom"
    put(two, training, lesson_id, lesson(is_draft=False))
    assert made(two) == {"zoom": ["create"]}


def test_a_lesson_unscheduled_and_scheduled_again_does_not_keep_the_deleted_link(two):
    training = course(two)
    lesson_id = add(two, training, lesson())
    put(two, training, lesson_id, lesson(is_draft=True))
    assert stored(two, training, lesson_id)["meeting_link"] is None
    put(two, training, lesson_id, lesson(is_draft=False))
    assert stored(two, training, lesson_id)["meeting_link"] == "https://google_meet.test/2" and meeting(two, lesson_id).manual_link is None


# ---------------------------------------------------------------- the meeting account's capacity

def too_small(two, training, capacity="250"):
    """The training takes `capacity` people; the Zoom account holds 100. Google Meet reports nothing."""
    two.providers["zoom"].capabilities = lambda tokens: Capabilities(participant_limit=100)
    training.capacity = capacity
    two.db.commit()


def test_a_lesson_saves_but_gets_no_meeting_the_account_cannot_hold_until_it_has_its_own_limit(two):
    training = course(two)
    too_small(two, training)

    lesson_id = add(two, training, lesson(meeting_provider="zoom"))

    assert made(two) == {} and stored(two, training, lesson_id).get("meeting_link") is None
    assert meeting(two, lesson_id).status == "failed" and "holds 100" in meeting(two, lesson_id).last_error
    target = training_live_lessons.target(two.db, two.db.get(Training, training.id), lesson_id)
    assert ms.target_state(two.db, target)["capacity"]["participants"] == 250
    state = ms.save_settings(two.db, two.people.admin, target, {"participant_limit"}, None, None, None, 30)
    assert state["participant_limit"] == 30 and state["capacity"]["status"] == "sufficient"
    assert ms.generate(two.db, target, two.people.admin, force=True)["status"] == "created" and made(two) == {"zoom": ["create"]}


def test_moving_a_lesson_to_a_too_small_account_saves_nothing(two):
    training = course(two)
    too_small(two, training)
    lesson_id = add(two, training, lesson())                                      # Google Meet: unverified, so created

    with pytest.raises(HTTPException) as refused:
        put(two, training, lesson_id, lesson(title="Renamed", meeting_provider="zoom"))
    two.db.rollback()

    assert refused.value.status_code == 422 and refused.value.detail["code"] == "CAPACITY_EXCEEDS_PROVIDER_LIMIT"
    item = stored(two, training, lesson_id)
    assert item["title"] == "Breathing class" and item["meeting_link"] == "https://google_meet.test/1"
    assert made(two) == {"google_meet": ["create"]}


# ---------------------------------------------------------------- venue lessons

def venue_course(w, **extra):  # noqa: F811
    training = course(w)
    training.delivery_mode, training.venue, training.address = "hybrid", "Calm Studio", "12 Road No 1, Hyderabad"
    w.db.commit()
    return training, add(w, training, lesson(title="In the room", type="venue", **extra))


def test_a_venue_lesson_reaches_the_calendar_and_the_learner_with_its_place(two):
    connect(two)
    training, lesson_id = venue_course(two, venue="Room B", address="4 Lake View")
    item = two.db.query(CalendarSyncItem).one()
    assert (item.resource_type, item.scope, item.status) == ("training_lesson", lesson_id, "synced")
    [entry] = calendar_sync.entries_for(two.db, "training", training.id)
    assert entry.location == entry.merchant_location == "Room B, 4 Lake View" and entry.customer_description == ""
    [mail] = two.mails
    assert "Room B\\, 4 Lake View" in unfold(mail["ics"]) and "Online" not in unfold(mail["ics"])
    assert made(two) == {} and two.db.query(MeetingLink).count() == 0


def test_a_venue_lesson_without_its_own_place_uses_the_trainings(two):
    training, _ = venue_course(two)
    [place] = [l.location for l in training_live_lessons.venue_lessons(two.db.get(Training, training.id))]
    assert place == "Calm Studio, 12 Road No 1, Hyderabad"


def test_resync_writes_a_training_that_only_has_venue_lessons(two):
    training, _ = venue_course(two)
    connect(two)
    two.fake.calls.clear()
    calendar_sync.resync_upcoming(two.db, two.tenant)
    assert any(c[0] in ("create", "update") for c in two.fake.calls)
    assert two.db.query(CalendarSyncItem).count() == 1


def test_the_ics_file_and_the_platform_calendar_include_venue_lessons(two):
    training, lesson_id = venue_course(two, venue="Room B")
    add(two, two.db.get(Training, training.id), lesson(title="Online part"))
    body = unfold(training_endpoints.calendar_ics(None, training.id, two.db, None).body.decode())
    room = next(block for block in body.split("BEGIN:VEVENT") if "In the room" in block)
    assert "LOCATION:Room B" in room and "Online:" not in room
    assert "Online:" in next(block for block in body.split("BEGIN:VEVENT") if "Online part" in block)

    day = (datetime.utcnow() + timedelta(days=6)).date()
    admin = Actor(id=UUID(two.people.admin["id"]), role="admin", tenant_id=two.tenant)
    feed = unified_calendar.feed(two.db, admin, date_from=day - timedelta(days=1), date_to=day + timedelta(days=1), tz_name="Asia/Kolkata", modules=["training"])
    sessions = {i["title"]: i["meeting"]["online"] for i in feed["items"] if i["kind"] == "training_session"}
    assert sessions == {"In the room": False, "Online part": True}
