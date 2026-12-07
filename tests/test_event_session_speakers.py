"""Linking an Event session's speaker to an account (all four write paths) and showing it in the Provider's calendar."""
from datetime import datetime
from uuid import UUID, uuid4

import pytest

from app.core.dependencies import get_optional_current_user
from app.db.database import Base
from app.models.event_form_config_model import EventFormConfiguration, EventFormConfigurationVersion
from app.models.event_model import Event
from tests.test_service_bookings import w  # noqa: F401
from tests.test_unified_calendar import cal, feed  # noqa: F401

API = "/api/v1/events"
DAY = "2027-01-12"


def member(user_id, name, role="provider", **extra):
    return {"id": str(uuid4()), "userId": user_id, "fullName": name, "role": role, "status": "active", **extra}


@pytest.fixture
def ev(cal, monkeypatch):  # noqa: F811
    """The calendar world plus the event routes and a fake member list of each business."""
    from app.api.v1.endpoints import event as endpoint
    from app.services import event_notification_service as identity

    cal.client.app.include_router(endpoint.router, prefix=API)
    Base.metadata.create_all(cal.db.get_bind(), checkfirst=True)
    p = cal.people
    cal.learner, cal.retired = str(uuid4()), str(uuid4())
    cal.members = {
        cal.tenant: [member(p.coach["id"], "Coach Alex"), member(p.other_coach["id"], "Coach Sam"), member(p.admin["id"], "Ada Admin", "tenant_owner"),
                     member(cal.learner, "Lee Learner", "external_user"), member(cal.retired, "Rita Retired", status="inactive")],
        cal.other_tenant: [member(p.other_admin["id"], "Other Admin", "tenant_owner")],
    }
    cal.lookups = []

    def members_of(tenant_id, access_token):
        cal.lookups.append(tenant_id)
        return cal.members.get(tenant_id, []), "tenant/members"

    monkeypatch.setattr(identity, "owning_tenant_users", members_of)
    return cal


def make_event(w, sessions=(), status="published", tenant=None, time_zone="Asia/Kolkata", **extra):
    event = Event(tenant_id=tenant or w.tenant, enterprise_id=w.ent.id if tenant is None else w.other_ent.id, title="testevent", description="d",
                  category="Wellness", start_date=datetime(2027, 1, 12, 9), end_date=datetime(2027, 1, 14, 17), time_zone=time_zone,
                  delivery_mode="in_person", pricing_type="free", currency="INR", ticket_types=[], status=status, sessions=list(sessions), **extra)
    w.db.add(event)
    w.db.commit()
    return event


def session(sid, title="sesh", speaker=None, user=None, at="10:00", day=DAY):
    item = {"id": sid, "title": title, "session_date": day, "start_time": at, "end_time": f"{int(at[:2]) + 1:02d}{at[2:]}"}
    if speaker:
        item["speaker"] = speaker
    if user:
        item["speaker_user_id"] = user
    return item


def admin(w):
    return signed_in(w, w.people.admin)


def signed_in(w, user):
    """The public event routes read the caller through the optional dependency, so that is set too."""
    client = w.as_user(user)
    client.app.dependency_overrides[get_optional_current_user] = lambda: user
    return client


def stored(w, event_id):
    w.db.expire_all()
    return {s["title"]: s for s in w.db.get(Event, UUID(str(event_id))).sessions}


def kinds(w, user, **params):
    return [(i["kind"], i["title"]) for i in feed(w, user, DAY, modules="event", **params).json()["items"]]


# ---------------------------------------------------------------- the four write paths

def test_creating_an_event_links_the_speaker(ev):
    coach = ev.people.coach["id"]
    form = EventFormConfiguration(id=uuid4(), name="Basic", scope="global", status="published", is_active=True)
    ev.db.add_all([form, EventFormConfigurationVersion(id=uuid4(), configuration_id=form.id, version=1, status="published", sections=[])])
    ev.db.commit()
    body = {"title": "New event", "description": "d", "category": "Wellness", "start_date": "2027-01-12T09:00:00", "end_date": "2027-01-14T17:00:00",
            "enterprise_id": str(ev.ent.id), "currency": "INR", "pricing_type": "free", "delivery_mode": "in_person",
            "sessions": [{"title": "one", "session_date": DAY, "speaker": "enzo provider", "speaker_user_id": coach},
                         {"title": "two", "session_date": DAY, "speaker_user_id": coach},
                         {"title": "three", "session_date": DAY, "speaker": "A guest"}]}

    response = admin(ev).post(f"{API}/", json=body)

    assert response.status_code == 201, response.text
    saved = stored(ev, response.json()["id"])
    assert (saved["one"]["speaker"], saved["one"]["speaker_user_id"]) == ("enzo provider", coach)
    assert saved["two"]["speaker"] == "Coach Alex"                      # no name sent: taken from the account
    assert "speaker_user_id" not in saved["three"]                      # a typed name stays just a name
    assert {s.get("speaker_user_id") for s in response.json()["sessions"]} == {coach, None}


def test_editing_an_event_links_and_checks_the_speaker(ev):
    coach = ev.people.coach["id"]
    event = make_event(ev, [session("s1", "one", "enzo provider")])

    response = admin(ev).put(f"{API}/{event.id}", json={"sessions": [session("s1", "one", "enzo provider", coach)]})

    assert response.status_code == 200, response.text
    assert stored(ev, event.id)["one"]["speaker_user_id"] == coach
    refused = admin(ev).put(f"{API}/{event.id}", json={"sessions": [session("s1", "one", "x", ev.people.other_admin["id"])]})
    assert refused.status_code == 422 and refused.json()["detail"]["reason"] == "not_a_member"
    assert stored(ev, event.id)["one"]["speaker_user_id"] == coach      # nothing was saved


def test_adding_and_editing_one_session(ev):
    coach, sam = ev.people.coach["id"], ev.people.other_coach["id"]
    event = make_event(ev)

    added = admin(ev).post(f"{API}/{event.id}/sessions", json={"session_date": DAY, "title": "one", "speaker_user_id": coach})
    assert added.status_code == 201 and added.json()["speaker_user_id"] == coach and added.json()["speaker"] == "Coach Alex"
    url = f"{API}/{event.id}/sessions/{added.json()['id']}"

    assert admin(ev).put(url, json={"title": "one", "start_time": "11:00"}).json()["speaker_user_id"] == coach
    changed = admin(ev).put(url, json={"speaker_user_id": sam}).json()
    assert (changed["speaker_user_id"], changed["speaker"]) == (sam, "Coach Sam")
    assert "speaker_user_id" not in admin(ev).put(url, json={"speaker": "A guest"}).json()      # another name typed
    assert admin(ev).put(url, json={"speaker_user_id": sam}).json()["speaker_user_id"] == sam
    assert "speaker_user_id" not in admin(ev).put(url, json={"speaker_user_id": None}).json()


@pytest.mark.parametrize(("who", "reason"), [("learner", "role_not_eligible"), ("retired", "membership_inactive")])
def test_only_active_staff_can_be_a_speaker(ev, who, reason):
    event = make_event(ev)

    response = admin(ev).post(f"{API}/{event.id}/sessions", json={"session_date": DAY, "title": "one", "speaker_user_id": getattr(ev, who)})

    assert response.status_code == 422 and response.json()["detail"]["code"] == "SPEAKER_NOT_ELIGIBLE"
    assert response.json()["detail"]["reason"] == reason and stored(ev, event.id) == {}


def test_the_membership_id_is_refused_with_a_hint(ev):
    event = make_event(ev)
    membership_id = ev.members[ev.tenant][0]["id"]

    response = admin(ev).post(f"{API}/{event.id}/sessions", json={"session_date": DAY, "title": "one", "speaker_user_id": membership_id})

    assert response.status_code == 422 and response.json()["detail"]["reason"] == "membership_id_sent"


def test_nothing_is_saved_when_the_members_cannot_be_checked(ev):
    event = make_event(ev)
    ev.members[ev.tenant] = []

    response = admin(ev).post(f"{API}/{event.id}/sessions", json={"session_date": DAY, "title": "one", "speaker_user_id": ev.people.coach["id"]})

    assert response.status_code == 503 and response.json()["detail"]["code"] == "SPEAKER_CHECK_UNAVAILABLE"
    assert stored(ev, event.id) == {}


# ---------------------------------------------------------------- older clients

def test_a_client_that_only_sends_names_keeps_the_link_until_the_name_changes(ev):
    coach = ev.people.coach["id"]
    event = make_event(ev, [session("s1", "one", "enzo provider", coach)])
    ev.members[ev.tenant] = []                  # an unchanged link needs no lookup, so an identity outage does not block edits

    assert admin(ev).put(f"{API}/{event.id}", json={"sessions": [session("s1", "one", "enzo provider")]}).status_code == 200
    assert stored(ev, event.id)["one"]["speaker_user_id"] == coach
    assert admin(ev).put(f"{API}/{event.id}", json={"sessions": [session("s1", "one", "enzo provider", coach)]}).status_code == 200
    assert ev.lookups == []

    admin(ev).put(f"{API}/{event.id}", json={"sessions": [session("s1", "one", "Somebody else")]})
    assert "speaker_user_id" not in stored(ev, event.id)["one"]


def test_the_account_id_is_only_shown_to_the_business(ev):
    coach = ev.people.coach["id"]
    event = make_event(ev, [session("s1", "one", "enzo provider", coach)])

    assert admin(ev).get(f"{API}/{event.id}").json()["sessions"][0]["speaker_user_id"] == coach
    assert admin(ev).get(f"{API}/{event.id}/sessions").json()[0]["speaker_user_id"] == coach
    for outsider in (ev.people.priya, ev.people.other_admin):
        seen = signed_in(ev, outsider).get(f"{API}/{event.id}").json()["sessions"][0]
        assert seen["speaker"] == "enzo provider" and "speaker_user_id" not in seen
        assert "speaker_user_id" not in signed_in(ev, outsider).get(f"{API}/{event.id}/sessions").json()[0]
    assert stored(ev, event.id)["one"]["speaker_user_id"] == coach      # hiding it never changes what is stored


# ---------------------------------------------------------------- the Provider calendar

def test_a_provider_sees_their_sessions_and_the_parent_event_only(ev):
    coach, sam = ev.people.coach["id"], ev.people.other_coach["id"]
    event = make_event(ev, [session("s1", "mine", "Coach Alex", coach), session("s2", "theirs", "Coach Sam", sam, at="12:00"),
                            session("s3", "typed only", "Coach Alex", at="14:00")])
    make_event(ev, [session("s4", "not mine", "Coach Sam", sam)])

    body = feed(ev, ev.people.coach, DAY, modules="event").json()

    assert body["scope"] == "assigned"
    assert [(i["kind"], i["title"]) for i in body["items"]] == [("event", "testevent"), ("event_session", "mine")]
    parent, mine = body["items"]
    assert parent["starts_at"].startswith("2027-01-12T09:00") and parent["ends_at"].startswith("2027-01-14T17:00")
    assert parent["event_id"] == mine["event_id"] == str(event.id) and mine["session_id"] == "s1"
    assert mine["provider_id"] == coach and mine["provider_name"] == "Coach Alex" and parent["session_id"] is None
    assert kinds(ev, ev.people.coach, provider_id=sam) == []            # cannot ask for somebody else's
    assert kinds(ev, ev.people.other_admin) == []


def test_the_parent_event_shows_on_days_without_the_providers_session(ev):
    make_event(ev, [session("s1", "mine", "Coach Alex", ev.people.coach["id"])])

    items = feed(ev, ev.people.coach, "2027-01-13", modules="event").json()["items"]

    assert [i["kind"] for i in items] == ["event"]


def test_unpublished_events_and_a_removed_link_do_not_show(ev):
    coach = ev.people.coach["id"]
    make_event(ev, [session("s1", "draft one", "Coach Alex", coach)], status="draft")
    event = make_event(ev, [session("s2", "live one", "Coach Alex", coach)])
    assert ("event_session", "live one") in kinds(ev, ev.people.coach) and ("event_session", "draft one") not in kinds(ev, ev.people.coach)

    admin(ev).put(f"{API}/{event.id}/sessions/s2", json={"speaker_user_id": None})

    assert kinds(ev, ev.people.coach) == []


def test_the_business_view_is_unchanged_and_can_filter_by_speaker(ev):
    coach = ev.people.coach["id"]
    make_event(ev, [session("s1", "linked", "Coach Alex", coach), session("s2", "typed", "A guest", at="12:00")])

    assert kinds(ev, ev.people.admin) == [("event_session", "linked"), ("event_session", "typed")]
    by_title = {i["title"]: i for i in feed(ev, ev.people.admin, DAY, modules="event").json()["items"]}
    assert by_title["linked"]["provider_id"] == coach and by_title["typed"]["provider_id"] is None
    assert kinds(ev, ev.people.admin, provider_id=coach) == [("event", "testevent"), ("event_session", "linked")]


def test_session_times_are_read_in_the_events_time_zone(ev):
    make_event(ev, [session("s1", "mine", "Coach Alex", ev.people.coach["id"], at="09:00")], time_zone="America/New_York")

    items = feed(ev, ev.people.coach, DAY, modules="event").json()["items"]

    mine = [i for i in items if i["kind"] == "event_session"][0]
    assert mine["starts_at"].startswith("2027-01-12T19:30") and mine["source_timezone"] == "America/New_York"    # 09:00 New York, shown in Asia/Kolkata
