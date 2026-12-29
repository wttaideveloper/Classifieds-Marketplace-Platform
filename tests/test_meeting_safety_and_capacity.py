"""No duplicate meetings (claims, repeat-safe creates, unclear answers) and the capacity rule. Providers are fakes; nothing real is called."""
from datetime import datetime, timedelta

import pytest
import requests

from app.core.config import settings
from app.models.meeting_model import MeetingAudit, MeetingConnection, MeetingLink
from app.services import meeting_capacity
from app.services import meeting_service as ms
from app.services.meeting_providers.base import Capabilities, MeetingSpec, ProviderAuthError, ProviderError, ProviderPermissionError
from app.services.meeting_providers.google_meet import GoogleMeetProvider
from app.services.meeting_providers.teams import TeamsProvider
from app.services.meeting_providers.zoom import ZoomProvider
from test_meeting_providers import SPEC, TOKENS, Resp, Session
from test_meetings import M, as_user, connect, env  # noqa: F401
from tests.test_meetings_sessions import senv  # noqa: F401
from tests.test_service_booking_meetings import API as BOOKINGS
from tests.test_service_booking_meetings import book, w, zoom  # noqa: F401


def event_url(env, tail=""):  # noqa: F811
    return f"{M}/events/{env.event.id}{tail}"


def ready(env, key="zoom"):  # noqa: F811
    assert connect(env, key).status_code in (302, 303, 307)
    put = as_user(env, env.admin).put(event_url(env), json={"provider": key, "auto_generate": False})
    assert put.status_code == 200, put.text
    return env.providers[key]


def press_generate(env):  # noqa: F811
    return as_user(env, env.admin).post(event_url(env, "/generate"))


def link(env):  # noqa: F811
    env.db.expire_all()
    return env.db.query(MeetingLink).filter(MeetingLink.resource_id == env.event.id, MeetingLink.scope == "").one()


def creates(provider):
    return [c for c in provider.calls if c[0] == "create"]


def recording(provider):
    """Keeps the request_id / retrying of every create."""
    seen, original = [], provider.create

    def create(tokens, spec):
        seen.append((spec.request_id, spec.retrying))
        return original(tokens, spec)

    provider.create = create
    return seen


def timeout(**extra):
    return ProviderError("The meeting provider did not answer in time", code="provider_timeout", retryable=True, ambiguous=True, **extra)


def holds(provider, limit, webinar=None):
    provider.limit, provider.reads = limit, 0

    def capabilities(tokens):
        provider.reads += 1
        return Capabilities(participant_limit=provider.limit, webinar_supported=webinar is not None, webinar_limit=webinar)

    provider.capabilities = capabilities


def set_capacity(env, value):  # noqa: F811
    env.event.capacity = None if value is None else str(value)
    env.db.commit()


# ---------------------------------------------------------------- never a second meeting

def test_a_request_that_arrives_while_the_meeting_is_being_created_creates_nothing(env):  # noqa: F811
    zoom = ready(env)
    original, inner = zoom.create, []

    def create(tokens, spec):
        if not inner:
            inner.append(ms.generate_for_event(env.db, env.event, env.admin, force=True))      # the second click, mid-call
        return original(tokens, spec)

    zoom.create = create
    answer = press_generate(env)

    assert answer.json()["status"] == "created" and len(creates(zoom)) == 1
    assert inner[0]["in_progress"] is True and inner[0]["meeting_link"] is None
    assert link(env).claimed_at is None and link(env).create_key is None


def test_after_an_unclear_answer_from_zoom_only_a_person_tries_again(env):  # noqa: F811
    zoom = ready(env)
    zoom.script = [timeout()]

    first = press_generate(env).json()

    assert first["status"] == "failed" and len(creates(zoom)) == 1                              # no immediate retry
    assert "may still have been created" in first["last_error"]
    row = link(env)
    row.updated_at, row.auto_generate = datetime.utcnow() - timedelta(hours=1), True
    env.db.commit()
    assert ms.retry_failed(env.db)["retried"] == 0 and ms.generate_for_event(env.db, env.event)["status"] == "failed"
    assert len(creates(zoom)) == 1

    assert press_generate(env).json()["status"] == "created" and len(creates(zoom)) == 2
    assert link(env).create_uncertain is False


def test_a_provider_that_can_repeat_a_create_safely_is_retried_with_the_same_key(env):  # noqa: F811
    teams = ready(env, "teams")
    teams.idempotent_create, teams.script = True, [timeout()]
    seen = recording(teams)

    assert press_generate(env).json()["status"] == "created"
    assert len(seen) == 2 and seen[0][0] == seen[1][0] and len(seen[0][0]) == 32 and [r for _, r in seen] == [False, True]


def test_a_refusal_that_certainly_created_nothing_is_retried_as_before(env):  # noqa: F811
    zoom = ready(env)
    zoom.script = [ProviderError("busy", code="provider_unavailable", retryable=True, status=429)]

    assert press_generate(env).json()["status"] == "created" and len(creates(zoom)) == 2


def test_an_attempt_that_never_finished_is_not_repeated_automatically(env):  # noqa: F811
    zoom = ready(env)
    row = link(env)
    row.claimed_at, row.create_key, row.auto_generate = datetime.utcnow() - timedelta(hours=1), "a" * 32, True
    env.db.commit()

    state = ms.generate_for_event(env.db, env.event)

    assert state["status"] == "failed" and creates(zoom) == [] and link(env).create_uncertain is True
    assert press_generate(env).json()["status"] == "created"


def test_choosing_another_provider_forgets_the_doubt_about_the_first(env):  # noqa: F811
    zoom = ready(env)
    zoom.script = [timeout()]
    press_generate(env)
    assert connect(env, "google_meet").status_code in (302, 303, 307)

    as_user(env, env.admin).put(event_url(env), json={"provider": "google_meet"})

    assert link(env).create_uncertain is False and link(env).create_key is None


# ---------------------------------------------------------------- the adapters

def spec(**extra):
    return MeetingSpec(title=SPEC.title, start_utc=SPEC.start_utc, end_utc=SPEC.end_utc, **extra)


def test_teams_uses_create_or_get_and_brings_a_found_meeting_up_to_date():
    body = {"id": "m1", "joinWebUrl": "https://teams.test/m1"}
    session = Session(Resp(201, body), Resp(200, body), Resp(204))
    teams = TeamsProvider("c", "s", session=session)

    teams.create(TOKENS, spec(request_id="abc123"))
    teams.create(TOKENS, spec(request_id="abc123", retrying=True))

    assert [(m, u.split("/v1.0")[1]) for m, u, _ in session.calls] == [("POST", "/me/onlineMeetings/createOrGet"), ("POST", "/me/onlineMeetings/createOrGet"),
                                                                       ("PATCH", "/me/onlineMeetings/m1")]
    assert session.calls[0][2]["json"]["externalId"] == "abc123"


def test_google_reads_the_event_an_earlier_attempt_made_instead_of_a_second_one():
    found = {"id": "ab12", "status": "confirmed", "hangoutLink": "https://meet.google.com/abc"}
    session = Session(Resp(409, {"error": {"message": "The requested identifier already exists."}}), Resp(200, found), Resp(200, found))

    made = GoogleMeetProvider("c", "s", session=session).create(TOKENS, spec(request_id="ab12", retrying=True))

    assert made.external_id == "ab12" and made.join_url == "https://meet.google.com/abc"
    assert [m for m, _, _ in session.calls] == ["POST", "GET", "PATCH"] and session.calls[0][2]["json"]["id"] == "ab12"


def test_google_does_not_reuse_the_id_of_a_deleted_event():
    session = Session(Resp(409, {"error": {"message": "exists"}}), Resp(200, {"id": "ab12", "status": "cancelled"}))

    with pytest.raises(ProviderError) as error:
        GoogleMeetProvider("c", "s", session=session).create(TOKENS, spec(request_id="ab12"))

    assert error.value.code == "meeting_key_used"


@pytest.mark.parametrize("answer,ambiguous", [
    (requests.ConnectTimeout(), False), (requests.ReadTimeout(), True), (requests.ConnectionError(), True), (Resp(429, {}), False), (Resp(503, {}), True),
    (Resp(400, {"message": "no"}), False)])
def test_only_calls_that_may_have_worked_are_marked_ambiguous(answer, ambiguous):
    with pytest.raises(ProviderError) as error:
        ZoomProvider("c", "s", session=Session(answer)).create(TOKENS, spec())

    assert error.value.ambiguous is ambiguous


def test_zoom_capabilities_come_from_the_account_settings():
    feature = {"meeting_capacity": 100, "large_meeting": True, "large_meeting_capacity": 500, "webinar": True, "webinar_capacity": 1000}
    session = Session(Resp(200, {"feature": feature}))

    found = ZoomProvider("c", "s", session=session).capabilities(TOKENS)

    assert (found.participant_limit, found.webinar_supported, found.webinar_limit) == (500, True, 1000)
    assert session.calls[0][1].endswith("/users/me/settings")


# ---------------------------------------------------------------- capacity

@pytest.mark.parametrize("head_count,limit,status", [(99, 100, "sufficient"), (100, 100, "insufficient"), (100, None, "unverified"), (None, 100, "no_listing_limit")])
def test_the_verdict_keeps_one_place_for_the_host(head_count, limit, status):
    assert meeting_capacity.verdict(head_count, {"participant_limit": limit})["status"] == status


def test_the_same_rule_checks_a_webinar_against_the_webinar_limit():
    assert meeting_capacity.verdict(500, {"participant_limit": 100, "webinar_limit": 1000}, meeting_type="webinar")["status"] == "sufficient"


def test_a_verified_insufficient_limit_blocks_the_meeting_and_says_why(env):  # noqa: F811
    zoom = ready(env)
    holds(zoom, 100)
    set_capacity(env, 200)

    refused = press_generate(env)

    assert refused.status_code == 422, refused.text
    detail = refused.json()["detail"]
    assert detail["code"] == "CAPACITY_EXCEEDS_PROVIDER_LIMIT" and (detail["participants"], detail["required_seats"], detail["provider_limit"]) == (200, 201, 100)
    assert creates(zoom) == []
    state = as_user(env, env.admin).get(event_url(env)).json()
    assert state["status"] == "failed" and state["capacity"]["status"] == "insufficient" and state["attempts"] == 0 and "holds 100" in state["last_error"]


def test_publishing_is_never_refused_and_the_meeting_appears_once_the_numbers_fit(env):  # noqa: F811
    zoom = ready(env)
    holds(zoom, 100)
    set_capacity(env, 200)
    link(env).auto_generate = True
    env.db.commit()

    for _ in range(2):
        assert ms.generate_for_event(env.db, env.event)["status"] == "failed"                     # automatic: recorded, nothing raised
    assert env.db.query(MeetingAudit).filter(MeetingAudit.action == "generation_blocked").count() == 1
    assert [a[0] for n, a in env.sent if n == "_notify_users" and a[1] == "meeting_link_failed"].__len__() == 1

    set_capacity(env, 80)
    link(env).updated_at = datetime.utcnow() - timedelta(hours=1)
    env.db.commit()
    assert ms.retry_failed(env.db)["created"] == 1 and len(creates(zoom)) == 1


def test_an_upgraded_account_is_read_again_before_refusing(env):  # noqa: F811
    zoom = ready(env)
    holds(zoom, 100)
    set_capacity(env, 200)
    assert press_generate(env).status_code == 422

    zoom.limit = 500

    assert press_generate(env).json()["status"] == "created"


def test_a_limit_that_cannot_be_read_blocks_nothing_and_is_reported_as_unverified(env):  # noqa: F811
    meet = ready(env, "google_meet")
    set_capacity(env, 5000)

    answer = press_generate(env).json()

    assert answer["status"] == "created" and len(creates(meet)) == 1
    assert answer["capacity"] == {"status": "unverified", "participants": 5000, "required_seats": 5001, "provider_limit": None, "limit_source": "unknown",
                                  "meeting_type": "meeting"}


def test_switching_to_a_too_small_account_keeps_the_existing_meeting(env):  # noqa: F811
    ready(env, "google_meet")
    set_capacity(env, 200)
    old = press_generate(env).json()["meeting_link"]
    assert connect(env, "zoom").status_code in (302, 303, 307)
    holds(env.providers["zoom"], 100)

    refused = as_user(env, env.admin).put(event_url(env), json={"provider": "zoom"})

    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "CAPACITY_EXCEEDS_PROVIDER_LIMIT"
    state = as_user(env, env.admin).get(event_url(env)).json()
    assert state["provider"] == "google_meet" and state["meeting_link"] == old


def test_a_session_uses_the_events_capacity_unless_it_has_its_own(env):  # noqa: F811
    zoom = ready(env)
    holds(zoom, 100)
    set_capacity(env, 500)
    env.event.sessions = [{"id": "s1", "title": "Morning", "session_date": env.start.date().isoformat(), "start_time": "09:00", "end_time": "10:00"}]
    env.db.commit()
    client = as_user(env, env.admin)
    url = event_url(env, "/sessions/s1")
    assert client.put(url, json={"provider": "zoom", "auto_generate": False}).json()["capacity"]["participants"] == 500
    assert client.post(f"{url}/generate").status_code == 422

    too_many = client.put(url, json={"participant_limit": 600})
    assert too_many.status_code == 422 and too_many.json()["detail"]["code"] == "INVALID_PARTICIPANT_LIMIT"
    own = client.put(url, json={"participant_limit": 40}).json()
    assert own["participant_limit"] == 40 and own["capacity"]["status"] == "sufficient"
    assert client.post(f"{url}/generate").json()["status"] == "created"
    assert client.put(event_url(env), json={"participant_limit": 40}).status_code == 422          # the event itself uses its capacity


# ---------------------------------------------------------------- what the business can ask

def test_the_business_reads_its_accounts_limits_and_tests_the_connection(env):  # noqa: F811
    zoom = ready(env)
    holds(zoom, 300, webinar=1000)
    client = as_user(env, env.admin)

    shown = client.get(f"{M}/providers/zoom/capabilities", params={"refresh": True}).json()

    assert shown["participant_limit"] == 300 and shown["limit_source"] == "provider" and shown["host_seats"] == settings.MEETING_CAPACITY_HOST_SEATS
    assert shown["webinar"] == {"supported": True, "participant_limit": 1000, "creation_available": False} and shown["checked_at"]
    assert client.get(f"{M}/providers/teams/capabilities").json()["connection_status"] == "not_connected"

    zoom.check = lambda tokens: None
    assert client.post(f"{M}/providers/zoom/test").json()["ok"] is True

    def refused(tokens):
        raise ProviderAuthError()

    zoom.check = refused
    failed = client.post(f"{M}/providers/zoom/test").json()
    assert failed["ok"] is False and failed["connection_status"] == "reconnect_needed"
    assert client.post(f"{M}/providers/teams/test").status_code == 409
    assert as_user(env, env.provider_user).get(f"{M}/providers/zoom/capabilities").status_code == 403


def test_a_missing_permission_to_read_limits_never_asks_to_reconnect(env):  # noqa: F811
    zoom = ready(env)

    def no_scope(tokens):
        raise ProviderAuthError()

    zoom.capabilities = no_scope
    set_capacity(env, 200)

    assert press_generate(env).json()["status"] == "created"
    assert env.db.query(MeetingConnection).filter(MeetingConnection.provider == "zoom").one().status == "connected"


# ---------------------------------------------------------------- trainings and group services

def test_a_live_session_is_checked_against_the_trainings_capacity(senv):  # noqa: F811
    env = senv  # noqa: F811
    assert connect(env, "zoom").status_code in (302, 303, 307)
    holds(env.providers["zoom"], 100)
    env.training.capacity = "250"
    env.db.commit()
    client = as_user(env, env.admin)
    url = f"{M}/trainings/{env.training.id}/sessions/{env.live.id}"
    client.put(url, json={"provider": "zoom", "auto_generate": False})

    refused = client.post(f"{url}/generate")

    assert refused.status_code == 422 and refused.json()["detail"]["participants"] == 250
    client.put(url, json={"participant_limit": 30})
    assert client.post(f"{url}/generate").json()["status"] == "created"


def test_a_group_slot_is_checked_against_its_places_and_the_booking_still_succeeds(w, zoom):  # noqa: F811
    zoom.capabilities = lambda tokens: Capabilities(participant_limit=10)
    service = w.make_service(delivery_modes=["virtual"], max_participants=25, meeting_url="https://meet.example/fallback")

    booked = book(w, w.people.priya, service, hour=10)

    assert booked.status_code == 201, booked.text
    assert [c for c in zoom.calls if c[0] == "create"] == []
    staff = w.as_user(w.people.admin).get(f"{BOOKINGS}/{booked.json()['id']}/meeting").json()
    assert staff["capacity"]["status"] == "insufficient" and (staff["capacity"]["participants"], staff["capacity"]["provider_limit"]) == (25, 10)
    assert staff["meeting_link"] == "https://meet.example/fallback" and staff["status"] == "failed"
    pressed = w.as_user(w.people.admin).post(f"{BOOKINGS}/{booked.json()['id']}/meeting/generate")
    assert pressed.status_code == 422 and pressed.json()["detail"]["code"] == "CAPACITY_EXCEEDS_PROVIDER_LIMIT"


# ---------------------------------------------------------------- an account that approved only part of what was asked (Google)

EVENTS_SCOPE = "https://www.googleapis.com/auth/calendar.events"
PROFILE_ONLY = "https://www.googleapis.com/auth/userinfo.email https://www.googleapis.com/auth/userinfo.profile openid"
REFUSAL = {"error": {"code": 403, "message": "Request had insufficient authentication scopes.", "status": "PERMISSION_DENIED"}}


def grants(provider, scope):
    """The fake behaves like the real Google adapter about permissions, and the consent screen returns `scope`."""
    real, exchange = GoogleMeetProvider("c", "s"), provider.exchange_code

    def exchange_code(code, redirect_uri):
        tokens, account = exchange(code, redirect_uri)
        tokens.scope = scope
        return tokens, account

    provider.exchange_code, provider.missing_scopes, provider.permission_message = exchange_code, real.missing_scopes, real.permission_message


def test_connecting_without_the_calendar_permission_is_refused_and_says_why(env):  # noqa: F811
    grants(env.providers["google_meet"], PROFILE_ONLY)

    answer = connect(env, "google_meet")

    assert "meeting_connected=false" in answer.headers["location"] and "reason=missing_permissions" in answer.headers["location"]
    assert env.db.query(MeetingConnection).filter(MeetingConnection.provider == "google_meet").count() == 0


def test_a_connection_saved_without_the_permission_asks_to_reconnect_before_calling_google(env):  # noqa: F811
    meet = ready(env, "google_meet")
    grants(meet, f"{EVENTS_SCOPE} {PROFILE_ONLY}")
    env.db.query(MeetingConnection).filter(MeetingConnection.provider == "google_meet").one().scope = PROFILE_ONLY
    env.db.commit()

    answer = press_generate(env).json()

    assert answer["status"] == "failed" and answer["connection_status"] == "reconnect_needed" and "tick the calendar permission" in answer["last_error"]
    assert creates(meet) == []
    connect(env, "google_meet")
    assert press_generate(env).json()["status"] == "created"


def test_googles_scope_refusal_is_read_as_a_missing_permission(env):  # noqa: F811
    with pytest.raises(ProviderPermissionError) as error:
        GoogleMeetProvider("c", "s", session=Session(Resp(403, REFUSAL))).create(TOKENS, spec(request_id="ab12"))
    assert error.value.code == "missing_permissions"

    meet = ready(env, "google_meet")                                  # the granted list is unknown: found out from Google's answer
    meet.script = [error.value]
    answer = press_generate(env).json()
    assert answer["connection_status"] == "reconnect_needed" and "tick the calendar permission" in answer["last_error"] and len(creates(meet)) == 1


@pytest.mark.parametrize("granted,missing", [(None, False), (f"{PROFILE_ONLY} {EVENTS_SCOPE}", False), ("https://www.googleapis.com/auth/calendar", False),
                                             (PROFILE_ONLY, True), (f"{EVENTS_SCOPE}.readonly", True)])
def test_which_granted_lists_can_create_meetings(granted, missing):
    assert bool(GoogleMeetProvider("c", "s").missing_scopes(granted)) is missing
