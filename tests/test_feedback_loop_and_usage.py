"""The customer feedback loop (templates, pop-ups, one-tap answers, questionnaires), notification placement, and app usage insights."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.api.v1.endpoints import feedback as feedback_endpoints
from app.api.v1.endpoints import feedback_prompts as prompt_endpoints
from app.api.v1.endpoints import gamification as gamification_endpoints
from app.api.v1.endpoints import usage_analytics as usage_endpoints
from app.core.config import settings
from app.models.feedback_model import FeedbackEvent, FeedbackItem, FeedbackPromptEvent, FeedbackResponse, FeedbackTemplate
from app.models.gamification_model import GamificationBadge, GamificationPoint, GamificationProfile, GamificationRule, GamificationUserBadge
from app.models.usage_model import UsageConsent, UsageEvent
from app.services import notification_display
from app.services.notification_service import _map_user_notification
from tests.test_service_bookings import API as BOOKINGS, book, booking_row, w  # noqa: F401

FB = "/api/v1/feedback"
AN = "/api/v1/analytics"
TABLES = (FeedbackItem, FeedbackEvent, FeedbackTemplate, FeedbackResponse, FeedbackPromptEvent, GamificationRule, GamificationBadge, GamificationProfile, GamificationPoint,
          GamificationUserBadge, UsageEvent, UsageConsent)

ONE_TAP = {"title": "How was your appointment?", "intro": "One tap is enough", "kind": "quick", "trigger": "after_appointment", "max_dismissals": 2,
           "questions": [{"key": "experience", "label": "How was it?", "type": "radio", "required": True,
                          "options": [{"value": "great", "label": "Great"}, {"value": "ok", "label": "Okay"}, {"value": "poor", "label": "Poor"}]}]}
SURVEY = {"title": "Tell us about the app", "kind": "questionnaire", "trigger": "app_open", "cooldown_days": 30,
          "questions": [{"key": "rating", "label": "Rate the app", "type": "number", "required": True, "validation": {"min": 1, "max": 5, "decimals": 0}},
                        {"key": "easy", "label": "Was booking easy?", "type": "radio", "options": [{"value": "yes", "label": "Yes"}, {"value": "no", "label": "No"}]},
                        {"key": "comment", "label": "Anything else?", "type": "short_text", "validation": {"max_length": 200}}]}


@pytest.fixture
def lx(w, monkeypatch):  # noqa: F811
    for model in TABLES:
        model.__table__.create(bind=w.db.get_bind(), checkfirst=True)
    app = w.client.app
    app.include_router(prompt_endpoints.router, prefix=FB)
    app.include_router(feedback_endpoints.router, prefix=FB)
    app.include_router(gamification_endpoints.router, prefix="/api/v1/gamification")
    app.include_router(usage_endpoints.router, prefix=AN)
    monkeypatch.setattr("app.services.event_notification_service.resolve_platform_admin_user_ids", lambda token=None: [])
    monkeypatch.setattr(settings, "FEEDBACK_PROMPT_MIN_GAP_HOURS", 0)
    return w


def put_template(lx, key, body, user=None):
    return lx.as_user(user or lx.people.root).put(f"{FB}/templates/{key}", json=body)


def next_prompt(lx, user, **body):
    return lx.as_user(user).post(f"{FB}/prompts/next", json={"trigger": "after_appointment", **body}).json()["prompt"]


# ---------------------------------------------------------------- templates

def test_only_a_super_admin_writes_templates_and_the_questions_are_checked(lx):
    assert put_template(lx, "after_visit", ONE_TAP, lx.people.admin).status_code == 403
    assert lx.as_user(lx.people.priya).get(f"{FB}/templates").status_code == 403
    two = {**ONE_TAP, "questions": ONE_TAP["questions"] + [{"key": "extra", "label": "Extra", "type": "radio", "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}]}]}
    assert put_template(lx, "after_visit", two).json()["detail"]["code"] == "QUICK_NEEDS_ONE_QUESTION"
    text = {**ONE_TAP, "questions": [{"key": "why", "label": "Why?", "type": "short_text"}]}
    assert {e["code"] for e in put_template(lx, "after_visit", text).json()["detail"]["errors"]} == {"NOT_ONE_TAP"}
    four = {**SURVEY, "questions": SURVEY["questions"] + [{"key": "more", "label": "More", "type": "short_text"}]}
    assert put_template(lx, "survey", four).status_code == 422
    dated = {**ONE_TAP, "starts_at": "2026-12-10T00:00:00", "ends_at": "2026-12-01T00:00:00"}
    assert put_template(lx, "after_visit", dated).json()["detail"]["code"] == "INVALID_WINDOW"
    bad = {**ONE_TAP, "questions": [{"key": "x", "label": "X", "type": "image_uploader"}]}
    assert put_template(lx, "after_visit", bad).status_code == 422
    assert put_template(lx, "Bad-Key", ONE_TAP).status_code == 422
    made = put_template(lx, "after_visit", ONE_TAP)
    assert made.status_code == 200 and made.json()["questions"][0]["renderer"] == "radio_group" and made.json()["questions"][0]["id"]
    assert [t["key"] for t in lx.as_user(lx.people.root).get(f"{FB}/templates").json()] == ["after_visit"]


# ---------------------------------------------------------------- the pop-up

def test_the_popup_is_shown_once_dismissals_snooze_it_and_too_many_end_it(lx, monkeypatch):
    assert next_prompt(lx, lx.people.priya) is None                                  # nothing configured
    put_template(lx, "after_visit", ONE_TAP)
    shown = next_prompt(lx, lx.people.priya, related_type="service_booking", related_id="b1")
    assert shown["key"] == "after_visit" and shown["related_id"] == "b1" and shown["questions"][0]["options"][0]["value"] == "great"
    monkeypatch.setattr(settings, "FEEDBACK_PROMPT_MIN_GAP_HOURS", 12)
    assert next_prompt(lx, lx.people.priya, related_type="service_booking", related_id="b2") is None      # one pop-up per 12 hours
    monkeypatch.setattr(settings, "FEEDBACK_PROMPT_MIN_GAP_HOURS", 0)
    assert lx.as_user(lx.people.priya).post(f"{FB}/prompts/after_visit/dismiss", json={"related_type": "service_booking", "related_id": "b1"}).json() == {"dismissed": True}
    assert next_prompt(lx, lx.people.priya, related_type="service_booking", related_id="b1") is None      # snoozed 24 hours
    assert next_prompt(lx, lx.people.priya, related_type="service_booking", related_id="b2")["related_id"] == "b2"     # another booking is a different question
    monkeypatch.setattr(settings, "FEEDBACK_PROMPT_SNOOZE_HOURS", 0)
    assert next_prompt(lx, lx.people.priya, related_type="service_booking", related_id="b1") is not None
    lx.as_user(lx.people.priya).post(f"{FB}/prompts/after_visit/dismiss", json={"related_type": "service_booking", "related_id": "b1"})
    assert next_prompt(lx, lx.people.priya, related_type="service_booking", related_id="b1") is None      # max_dismissals 2 reached: never again
    assert next_prompt(lx, lx.people.ravi, related_type="service_booking", related_id="b1") is not None   # other people unaffected
    assert next_prompt(lx, lx.people.ravi, trigger="after_event") is None                 # nothing is configured for that trigger


def test_a_closed_or_scheduled_template_is_not_offered(lx):
    put_template(lx, "after_visit", {**ONE_TAP, "active": False})
    assert next_prompt(lx, lx.people.priya) is None
    put_template(lx, "after_visit", {**ONE_TAP, "starts_at": (datetime.utcnow() + timedelta(days=1)).isoformat()})
    assert next_prompt(lx, lx.people.priya) is None
    assert lx.as_user(lx.people.priya).get(f"{FB}/prompts/after_visit").status_code == 404
    put_template(lx, "after_visit", ONE_TAP)
    assert lx.as_user(lx.people.priya).get(f"{FB}/prompts/after_visit").json()["title"] == "How was your appointment?"
    assert lx.as_user(lx.people.priya).post(f"{FB}/prompts/after_visit/respond", json={"answers": {"experience": "great"}}).status_code == 201


# ---------------------------------------------------------------- answering

def test_a_one_tap_answer_is_checked_rewarded_and_counted_once_per_thing(lx):
    put_template(lx, "after_visit", ONE_TAP)
    priya = lx.as_user(lx.people.priya)
    url = f"{FB}/prompts/after_visit/respond"
    assert priya.post(url, json={"answers": {"experience": "amazing"}}).json()["detail"]["errors"][0]["code"] == "INVALID_OPTION"
    assert priya.post(url, json={"answers": {}}).json()["detail"]["errors"][0]["code"] == "REQUIRED"
    assert priya.post(url, json={"answers": {"experience": "great", "nope": 1}}).json()["detail"]["errors"][0]["code"] == "UNKNOWN_QUESTION"
    done = priya.post(url, json={"answers": {"experience": "great"}, "related_type": "service_booking", "related_id": "b1", "platform": "android"})
    assert done.status_code == 201 and done.json() == {"saved": True, "points_awarded": 2, "new_badges": []}
    again = priya.post(url, json={"answers": {"experience": "poor"}, "related_type": "service_booking", "related_id": "b1"})
    assert again.status_code == 409 and again.json()["detail"]["code"] == "ALREADY_ANSWERED"
    assert priya.post(url, json={"answers": {"experience": "ok"}, "related_type": "service_booking", "related_id": "b2"}).status_code == 201
    assert next_prompt(lx, lx.people.priya, related_type="service_booking", related_id="b1") is None
    assert lx.as_user(lx.people.priya).get("/api/v1/gamification/me").json()["total_points"] == 4


def test_a_questionnaire_and_its_anonymous_results(lx):
    put_template(lx, "survey", SURVEY)
    url = f"{FB}/prompts/survey/respond"
    assert lx.as_user(lx.people.priya).post(url, json={"answers": {"rating": 9}}).json()["detail"]["errors"][0]["code"] == "TOO_LARGE"
    assert lx.as_user(lx.people.priya).post(url, json={"answers": {"easy": "yes"}}).json()["detail"]["errors"][0]["code"] == "REQUIRED"
    assert lx.as_user(lx.people.priya).post(url, json={"answers": {"rating": 5, "easy": "yes", "comment": "Love it"}}).status_code == 201
    assert lx.as_user(lx.people.ravi).post(url, json={"answers": {"rating": 3, "easy": "no"}}).status_code == 201
    assert lx.as_user(lx.people.ravi).post(url, json={"answers": {"rating": 4}}).status_code == 409                    # not tied to a thing: once per cooldown
    assert lx.as_user(lx.people.priya).get(f"{FB}/templates/survey/results").status_code == 403
    out = lx.as_user(lx.people.root).get(f"{FB}/templates/survey/results").json()
    questions = {q["key"]: q for q in out["questions"]}
    assert out["responses"] == 2 and questions["rating"]["average"] == 4.0 and questions["rating"]["minimum"] == 3 and questions["rating"]["maximum"] == 5
    assert {d["value"]: d["count"] for d in questions["easy"]["distribution"]} == {"yes": 1, "no": 1}
    assert questions["comment"]["recent_texts"] == ["Love it"] and questions["comment"]["answered"] == 1
    assert "user" not in str(out).lower() and lx.people.priya["id"] not in str(out)


def test_a_question_with_answers_keeps_its_type(lx):
    put_template(lx, "survey", SURVEY)
    lx.as_user(lx.people.priya).post(f"{FB}/prompts/survey/respond", json={"answers": {"rating": 5}})
    changed = {**SURVEY, "questions": [{"key": "rating", "label": "Rate the app", "type": "short_text"}] + SURVEY["questions"][1:]}
    assert put_template(lx, "survey", changed).json()["detail"]["code"] == "TYPE_IMMUTABLE"


# ---------------------------------------------------------------- notifications joined to the loop

def test_completing_an_appointment_invites_feedback_with_a_bottom_notification_until_it_is_answered(lx):
    put_template(lx, "after_visit", ONE_TAP)
    service = lx.make_service("Coaching")
    booked = book(lx, lx.people.priya, service).json()
    row = booking_row(lx, booked["id"])
    row.starts_at, row.ends_at = datetime.utcnow() - timedelta(minutes=10), datetime.utcnow() + timedelta(minutes=50)
    lx.db.commit()
    lx.sent.clear()
    admin = lx.as_user(lx.people.admin)
    assert admin.patch(f"{BOOKINGS}/{booked['id']}/status", json={"status": "in_progress"}).status_code == 200
    assert admin.patch(f"{BOOKINGS}/{booked['id']}/status", json={"status": "completed"}).status_code == 200
    invites = [n for n in lx.sent if n["category"] == "feedback"]
    assert len(invites) == 1 and invites[0]["user_ids"] == [UUID(lx.people.priya["id"])]
    assert invites[0]["metadata"]["placement"] == "bottom"
    assert invites[0]["metadata"]["action"] == {"type": "feedback_prompt", "template": "after_visit", "related_type": "service_booking", "related_id": booked["id"]}
    answered = lx.as_user(lx.people.priya).post(f"{FB}/prompts/after_visit/respond", json={"answers": {"experience": "great"}, "related_type": "service_booking", "related_id": booked["id"]})
    assert answered.status_code == 201


def test_notification_placement_follows_the_category_unless_the_sender_chooses(lx, monkeypatch):
    place = notification_display.placement_for
    assert place("service_booking_reminder") == "top" and place("payment_failed") == "top" and place("group_message") == "top"
    assert place("feedback") == "bottom" and place("gamification") == "bottom" and place("invoice_generated") == "screen"
    assert place("invoice_generated", {"placement": "top"}) == "top" and place("service_booking_reminder", {"placement": "nonsense"}) == "top"
    monkeypatch.setattr(settings, "NOTIFICATION_TOP_CATEGORIES", "invoice_generated")
    monkeypatch.setattr(settings, "NOTIFICATION_BOTTOM_CATEGORIES", "payment_failed")
    assert (place("invoice_generated"), place("payment_failed"), place("service_booking_reminder")) == ("top", "bottom", "top")             # the lists win; everything else keeps its default
    row = SimpleNamespace(id=uuid4(), notification_id=uuid4(), user_id=uuid4(), is_read=False, read_at=None, delivered_at=None)
    note = SimpleNamespace(title="t", message="m", notification_type="automatic", category="feedback", metadata_json={"action": {"type": "feedback_prompt"}}, created_at=datetime.utcnow())
    mapped = _map_user_notification(row, note)
    assert mapped["placement"] == "bottom" and mapped["action"] == {"type": "feedback_prompt"}
    assert notification_display.with_placement("feedback", {"x": 1}) == {"x": 1, "placement": "bottom"}
    assert notification_display.with_placement("training_new", {"x": 1}) == {"x": 1}                    # the default (screen) leaves existing payloads untouched


# ---------------------------------------------------------------- usage insights

def batch(session, *events, **extra):
    return {"session_id": session, "platform": "android", "app_version": "2.4.1", "events": list(events), **extra}


def view(screen):
    return {"event_type": "screen_view", "screen": screen}


def test_events_are_stored_without_personal_values_and_clock_skew_is_corrected(lx):
    far = (datetime.utcnow() - timedelta(days=30)).isoformat()
    out = lx.as_user(lx.people.priya).post(f"{AN}/events", json=batch("sess-aaaa1111", view("home"), {"event_type": "tap", "screen": "home", "target": "book_button",
        "properties": {"plan": "gold", "email": "a@b.test", "phone_number": "999", "count": 3, "query_text": "my illness", "ok": True, "long": "x" * 500}, "occurred_at": far}))
    assert out.status_code == 202 and out.json() == {"accepted": 2, "dropped": 0, "enabled": True}
    tap = lx.db.query(UsageEvent).filter_by(event_type="tap").one()
    assert tap.properties == {"plan": "gold", "count": 3, "ok": True, "long": "x" * 100}
    assert abs(tap.occurred_at - datetime.utcnow()) < timedelta(minutes=1) and tap.user_id == UUID(lx.people.priya["id"]) and tap.platform == "android"
    assert lx.as_user(lx.people.priya).post(f"{AN}/events", json=batch("short", view("home"))).status_code == 422
    assert lx.as_user(lx.people.priya).post(f"{AN}/events", json=batch("sess-aaaa1111", {"event_type": "keystroke"})).status_code == 422
    assert lx.as_user(lx.people.priya).post(f"{AN}/events", json=batch("sess-aaaa1111", *[view("home")] * 51)).status_code == 422


def test_opting_out_drops_events_and_a_person_can_erase_their_data(lx, monkeypatch):
    priya = lx.as_user(lx.people.priya)
    assert priya.get(f"{AN}/consent").json() == {"allowed": True, "collection_enabled": True}
    priya.post(f"{AN}/events", json=batch("sess-aaaa1111", view("home")))
    assert priya.put(f"{AN}/consent", json={"allowed": False}).json()["allowed"] is False
    assert priya.post(f"{AN}/events", json=batch("sess-aaaa1111", view("home"), view("bookings"))).json() == {"accepted": 0, "dropped": 2, "enabled": True}
    assert lx.as_user(lx.people.ravi).post(f"{AN}/events", json=batch("sess-bbbb2222", view("home"))).json()["accepted"] == 1
    assert lx.as_user(lx.people.priya).delete(f"{AN}/me").json() == {"deleted": 1}
    assert lx.db.query(UsageEvent).count() == 1                                      # only Ravi's remains
    monkeypatch.setattr(settings, "ANALYTICS_ENABLED", False)
    assert lx.as_user(lx.people.ravi).post(f"{AN}/events", json=batch("sess-bbbb2222", view("home"))).json() == {"accepted": 0, "dropped": 1, "enabled": False}


def test_the_summary_and_the_navigation_paths_are_for_super_admins(lx):
    lx.as_user(lx.people.priya).post(f"{AN}/events", json=batch("sess-aaaa1111", view("home"), view("services"), view("services"), view("booking"),
                                                               {"event_type": "feature_used", "target": "book_button"}, {"event_type": "error", "screen": "booking"}))
    lx.as_user(lx.people.ravi).post(f"{AN}/events", json=batch("sess-bbbb2222", view("home"), view("services"), {"event_type": "tap", "target": "book_button"}, platform="ios"))
    lx.as_user(lx.people.ravi).post(f"{AN}/events", json=batch("sess-cccc3333", view("home"), view("profile")))
    assert lx.as_user(lx.people.admin).get(f"{AN}/admin/summary").status_code == 403
    assert lx.as_user(lx.people.priya).get(f"{AN}/admin/navigation").status_code == 403
    s = lx.as_user(lx.people.root).get(f"{AN}/admin/summary", params={"days": 7}).json()
    assert (s["events"], s["users"], s["sessions"], s["errors"]) == (11, 2, 3, 1)
    assert s["screens_per_session"] == 2.67
    assert s["top_screens"][0] == {"name": "home", "events": 3, "users": 2} and s["top_screens"][1] == {"name": "services", "events": 3, "users": 2}
    assert s["top_features"] == [{"name": "book_button", "events": 2, "users": 2}]
    assert {p["name"]: p["events"] for p in s["platforms"]} == {"android": 8, "ios": 3}
    assert s["per_day"] == [{"date": datetime.utcnow().date().isoformat(), "events": 11, "users": 2}]
    nav = lx.as_user(lx.people.root).get(f"{AN}/admin/navigation").json()
    moves = {(t["from_screen"], t["to_screen"]): t["count"] for t in nav["transitions"]}
    assert nav["sessions"] == 3 and moves == {("home", "services"): 2, ("services", "booking"): 1, ("home", "profile"): 1}
    assert {e["name"]: e["events"] for e in nav["entry_screens"]} == {"home": 3} and {e["name"] for e in nav["exit_screens"]} == {"booking", "services", "profile"}


def test_old_events_are_purged_by_retention(lx):
    lx.as_user(lx.people.priya).post(f"{AN}/events", json=batch("sess-aaaa1111", view("home"), view("services")))
    old = lx.db.query(UsageEvent).first()
    old.occurred_at = datetime.utcnow() - timedelta(days=settings.ANALYTICS_RETENTION_DAYS + 1)
    lx.db.commit()
    assert lx.as_user(lx.people.admin).post(f"{AN}/admin/purge").status_code == 403
    assert lx.as_user(lx.people.root).post(f"{AN}/admin/purge").json() == {"deleted": 1, "older_than_days": settings.ANALYTICS_RETENTION_DAYS}
    assert lx.db.query(UsageEvent).count() == 1
