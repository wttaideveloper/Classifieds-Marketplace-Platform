"""Gamification: rules, idempotent awards, badges, levels, the leaderboard and its privacy switch; and one flow across modules
(book -> complete -> points and badge -> feedback -> review -> leaderboard -> provider dashboard)."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.api.v1.endpoints import feedback as feedback_endpoints
from app.api.v1.endpoints import gamification as gamification_endpoints
from app.api.v1.endpoints import provider_dashboard as dashboard_endpoints
from app.core.config import settings
from app.models.chat_model import Conversation
from app.models.feedback_model import FeedbackEvent, FeedbackItem
from app.models.gamification_model import GamificationBadge, GamificationPoint, GamificationProfile, GamificationRule, GamificationUserBadge
from app.models.service_model import ServiceReview
from app.services import catalog_reviews, gamification_service
from tests.test_service_bookings import API as BOOKINGS, book, booking_row, person, w  # noqa: F401

G = "/api/v1/gamification"


@pytest.fixture
def gx(w, monkeypatch):  # noqa: F811
    for model in (GamificationRule, GamificationBadge, GamificationProfile, GamificationPoint, GamificationUserBadge, FeedbackItem, FeedbackEvent, ServiceReview, Conversation):
        model.__table__.create(bind=w.db.get_bind(), checkfirst=True)
    w.client.app.include_router(gamification_endpoints.router, prefix=G)
    w.client.app.include_router(feedback_endpoints.router, prefix="/api/v1/feedback")
    w.client.app.include_router(dashboard_endpoints.router, prefix="/api/v1/providers")
    monkeypatch.setattr("app.services.event_notification_service.resolve_platform_admin_user_ids", lambda token=None: [])
    return w


def uid(user):
    return UUID(user["id"])


def award(gx, user, event="appointment_completed", source=None, **kw):
    return gamification_service.record(gx.db, user_id=uid(user), event_key=event, source_id=source or uuid4().hex, display_name=user["name"], **kw)


# ---------------------------------------------------------------- awards

def test_an_event_counts_once_and_unknown_or_switched_off_events_earn_nothing(gx):
    first = award(gx, gx.people.priya, source="b1")
    assert first == {"event_key": "appointment_completed", "points": 20, "total_points": 20, "new_badges": ["first_appointment"]}
    assert award(gx, gx.people.priya, source="b1") is None
    assert award(gx, gx.people.priya, event="no_such_event") is None
    assert gx.db.query(GamificationPoint).count() == 1
    gx.sent.clear()
    settings_off = pytest.MonkeyPatch()
    settings_off.setattr(settings, "GAMIFICATION_ENABLED", False)
    try:
        assert award(gx, gx.people.priya, source="b2") is None
    finally:
        settings_off.undo()
    assert award(gx, gx.people.priya, source="b2")["total_points"] == 40


def test_a_daily_limit_stops_farming(gx):
    for i in range(3):
        assert award(gx, gx.people.priya, event="feedback_sent", source=f"f{i}")["points"] == 5
    assert award(gx, gx.people.priya, event="feedback_sent", source="f3") is None
    assert award(gx, gx.people.ravi, event="feedback_sent", source="f3") is not None
    assert gx.db.get(GamificationProfile, uid(gx.people.priya)).total_points == 15


def test_badges_by_count_and_by_points_are_awarded_once_and_announced(gx):
    for i in range(5):
        award(gx, gx.people.priya, source=f"b{i}")
    codes = {c for (c,) in gx.db.query(GamificationUserBadge.badge_code).filter_by(user_id=uid(gx.people.priya)).all()}
    assert codes == {"first_appointment", "regular", "bronze"}                       # 5 appointments, 100 points
    announced = [n["title"] for n in gx.sent if n["category"] == "gamification"]
    assert sorted(announced) == ["New badge: Bronze", "New badge: First appointment", "New badge: Regular"]


# ---------------------------------------------------------------- reading

def test_me_shows_level_rank_and_badges(gx):
    for i in range(6):
        award(gx, gx.people.priya, source=f"b{i}")
    award(gx, gx.people.ravi, source="x")
    me = gx.as_user(gx.people.priya).get(f"{G}/me").json()
    assert me["total_points"] == 120 and me["level"] == 2 and me["points_into_level"] == 20 and me["points_to_next_level"] == 80 and me["rank"] == 1
    assert {b["code"] for b in me["badges"]} == {"first_appointment", "regular", "bronze"}
    assert {b["code"] for b in me["next_badges"]} >= {"silver", "gold", "reviewer"}
    assert gx.as_user(gx.people.ravi).get(f"{G}/me").json()["rank"] == 2
    new = gx.as_user(person("Newcomer", "customer")).get(f"{G}/me").json()
    assert new["total_points"] == 0 and new["level"] == 1 and new["rank"] is None and new["badges"] == []
    history = gx.as_user(gx.people.priya).get(f"{G}/me/points", params={"page_size": 2}).json()
    assert history["total"] == 6 and len(history["items"]) == 2 and history["items"][0]["label"] == "Completed an appointment"


def test_the_leaderboard_ranks_ties_together_and_respects_the_privacy_switch(gx):
    for i in range(2):
        award(gx, gx.people.priya, source=f"p{i}")
    award(gx, gx.people.ravi, source="r1")
    award(gx, gx.people.ravi, event="review_approved", source="r2")                  # 30 points: ties with nobody; priya has 40
    award(gx, gx.people.admin, source="a1")
    award(gx, gx.people.admin, event="review_approved", source="a2")                 # 30 points: ties with ravi
    board = gx.as_user(gx.people.ravi).get(f"{G}/leaderboard").json()
    assert [(e["rank"], e["points"]) for e in board["entries"]] == [(1, 40), (2, 30), (2, 30)]
    assert board["entries"][0]["display_name"] == "Priya Sharma" and {e["display_name"] for e in board["entries"][1:]} == {"Clinic Admin", "Ravi Kumar"}
    assert [e["display_name"] for e in board["entries"] if e["is_me"]] == ["Ravi Kumar"]
    assert gx.as_user(gx.people.priya).put(f"{G}/me/settings", json={"show_on_leaderboard": False}).json()["rank"] is None
    board = gx.as_user(gx.people.ravi).get(f"{G}/leaderboard").json()
    assert [(e["rank"], e["points"]) for e in board["entries"]] == [(1, 30), (1, 30)]
    assert "Priya Sharma" not in [e["display_name"] for e in board["entries"]]
    assert gx.as_user(gx.people.priya).get(f"{G}/me").json()["total_points"] == 40            # hidden people still earn
    old = gx.db.query(GamificationPoint).filter_by(user_id=uid(gx.people.ravi), source_id="r1").one()
    old.created_at = datetime.utcnow() - timedelta(days=20)
    gx.db.commit()
    week = {e["display_name"]: e["points"] for e in gx.as_user(gx.people.ravi).get(f"{G}/leaderboard", params={"period": "week"}).json()["entries"]}
    month = {e["display_name"]: e["points"] for e in gx.as_user(gx.people.ravi).get(f"{G}/leaderboard", params={"period": "month"}).json()["entries"]}
    assert week == {"Ravi Kumar": 10, "Clinic Admin": 30} and month == {"Ravi Kumar": 30, "Clinic Admin": 30}
    assert gx.as_user(gx.people.ravi).get(f"{G}/leaderboard", params={"period": "year"}).status_code == 422


# ---------------------------------------------------------------- administration

def test_only_a_super_admin_changes_rules_and_badges(gx):
    body = {"label": "Completed an appointment", "points": 50, "daily_limit": None, "active": True}
    for user in (gx.people.priya, gx.people.admin):
        assert gx.as_user(user).put(f"{G}/admin/rules/appointment_completed", json=body).status_code == 403
        assert gx.as_user(user).get(f"{G}/admin/rules").status_code == 403
    root = gx.as_user(gx.people.root)
    assert root.put(f"{G}/admin/rules/appointment_completed", json=body).json() == {**body, "event_key": "appointment_completed", "custom": True}
    assert award(gx, gx.people.priya, source="n1")["points"] == 50
    assert root.put(f"{G}/admin/rules/Bad-Key", json=body).status_code == 422
    assert root.put(f"{G}/admin/rules/appointment_completed", json={**body, "points": -1}).status_code == 422
    rule = {r["event_key"]: r for r in root.get(f"{G}/admin/rules").json()}
    assert rule["appointment_completed"]["custom"] and not rule["feedback_sent"]["custom"]


def test_a_new_badge_and_a_switched_off_one(gx):
    root = gx.as_user(gx.people.root)
    r = root.put(f"{G}/admin/badges/marathon", json={"name": "Marathon", "metric": "count", "threshold": 2})
    assert r.json()["detail"]["code"] == "EVENT_KEY_REQUIRED"
    made = root.put(f"{G}/admin/badges/marathon", json={"name": "Marathon", "metric": "count", "event_key": "appointment_completed", "threshold": 2})
    assert made.status_code == 200 and made.json()["custom"]
    assert root.put(f"{G}/admin/badges/first_appointment", json={"name": "First appointment", "metric": "count", "event_key": "appointment_completed", "threshold": 1, "active": False}).status_code == 200
    award(gx, gx.people.priya, source="a")
    done = award(gx, gx.people.priya, source="b")
    assert done["new_badges"] == ["marathon"]
    assert "first_appointment" not in {b["code"] for b in gx.as_user(gx.people.priya).get(f"{G}/badges").json()}


def test_an_outside_system_can_report_events_for_a_new_rule(gx):
    root = gx.as_user(gx.people.root)
    event = {"user_id": gx.people.priya["id"], "event_key": "webinar_attended", "source_id": "w-1", "display_name": "Priya Sharma"}
    assert root.post(f"{G}/admin/events", json=event).json()["detail"]["code"] == "UNKNOWN_EVENT"
    assert root.put(f"{G}/admin/rules/webinar_attended", json={"label": "Attended a webinar", "points": 7, "active": True}).status_code == 200
    assert root.post(f"{G}/admin/events", json=event).json() == {"awarded": True, "result": {"event_key": "webinar_attended", "points": 7, "total_points": 7, "new_badges": []}}
    assert root.post(f"{G}/admin/events", json=event).json() == {"awarded": False, "result": None}
    assert gx.as_user(gx.people.priya).post(f"{G}/admin/events", json=event).status_code == 403


# ---------------------------------------------------------------- one flow across the modules

def test_a_customer_journey_across_bookings_feedback_reviews_the_leaderboard_and_the_provider_dashboard(gx):
    service = gx.make_service("Coaching")
    priya = gx.people.priya
    booked = book(gx, priya, service).json()
    assert booked["status"] == "confirmed"
    assert gx.as_user(priya).get(f"{G}/me").json()["total_points"] == 0               # booking is not enough

    row = booking_row(gx, booked["id"])
    row.starts_at, row.ends_at = datetime.utcnow() - timedelta(minutes=10), datetime.utcnow() + timedelta(minutes=50)
    gx.db.commit()
    admin = gx.as_user(gx.people.admin)
    assert admin.patch(f"{BOOKINGS}/{booked['id']}/status", json={"status": "in_progress"}).status_code == 200
    assert admin.patch(f"{BOOKINGS}/{booked['id']}/status", json={"status": "completed"}).status_code == 200
    me = gx.as_user(priya).get(f"{G}/me").json()
    assert me["total_points"] == 20 and [b["code"] for b in me["badges"]] == ["first_appointment"]
    assert any(n["category"] == "gamification" and "First appointment" in n["title"] for n in gx.sent)
    assert admin.patch(f"{BOOKINGS}/{booked['id']}/status", json={"status": "completed"}).status_code != 200      # replaying cannot pay twice
    assert gx.as_user(priya).get(f"{G}/me").json()["total_points"] == 20

    sent = gx.as_user(priya).post("/api/v1/feedback", json={"kind": "feedback", "rating": 5, "title": "Great coach", "description": "Booking was easy and the session helpful"})
    assert sent.status_code == 201
    review = catalog_reviews.upsert_review(gx.db, "service", service, SimpleNamespace(rating=5, comment="Very helpful"), priya, is_verified=False)
    assert review.moderation_status == "approved"
    mine = gx.as_user(priya).get(f"{G}/me").json()
    assert mine["total_points"] == 20 + 5 + 10 and mine["rank"] == 1
    assert gx.as_user(priya).get(f"{G}/me/points").json()["total"] == 3
    assert gx.as_user(gx.people.ravi).get(f"{G}/leaderboard").json()["entries"] == [{"rank": 1, "display_name": "Priya Sharma", "points": 35, "is_me": False}]

    dash = gx.as_user(gx.people.coach).get("/api/v1/providers/me/dashboard").json()
    assert dash["last_30_days"]["completed"] == 1 and dash["reviews"]["average_rating"] == 5.0 and dash["reviews"]["approved"] == 1
    assert gx.as_user(gx.people.root).get("/api/v1/feedback/admin/summary").json()["by_kind"] == {"feedback": 1}
