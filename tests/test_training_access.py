"""Who can read a Training's meeting links, checked on every route that returns them."""
import json
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.sqlite.base import SQLiteTypeCompiler
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints import training as routes
from app.core.dependencies import get_current_user, get_optional_current_user
from app.db.database import Base, get_db
from app.models.enterprise_model import Enterprise
from app.models.training_model import (Training, TrainingAssessmentSubmission, TrainingAssignmentSubmission, TrainingEnrolment, TrainingLessonAttendance, TrainingLiveSession, TrainingOrder,
                                       TrainingProgress, TrainingReview, TrainingWaitlist)
from app.services import search_service

SECRETS = ("https://zoom.test/whole", "https://zoom.test/lesson", "https://zoom.test/live", "PASS-4815", "Room password 99")


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(SQLiteTypeCompiler, "visit_JSONB", lambda *a, **kw: "JSON", raising=False)
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[m.__table__ for m in (Enterprise, Training, TrainingEnrolment, TrainingOrder, TrainingWaitlist, TrainingLiveSession,
                                                                   TrainingReview, TrainingProgress, TrainingAssessmentSubmission,
                                                                   TrainingAssignmentSubmission, TrainingLessonAttendance)])
    sessions = sessionmaker(bind=engine)
    tenant, tid = uuid4(), uuid4()
    later = (datetime.utcnow() + timedelta(days=30)).isoformat()
    with sessions() as db:
        db.add(Training(id=tid, tenant_id=tenant, enterprise_id=uuid4(), title="Calm Course", category="General", delivery_mode="online", status="published",
                        meeting_link=SECRETS[0], meeting_passcode=SECRETS[3], assessments=[], assignments=[], moderation_history=[],
                        sections=[{"id": "s1", "title": "Week 1", "type": "section", "lessons": [
                            {"id": "l1", "type": "live", "title": "Open class", "scheduled_at": later, "meeting_link": SECRETS[1], "join_meta": SECRETS[4]},
                            {"id": "l2", "type": "live", "title": "Later class", "scheduled_at": later, "meeting_link": "https://zoom.test/locked",
                             "release_rule": {"mode": "date", "date": later}}]}]))
        db.add(TrainingLiveSession(training_id=tid, title="Live Q&A", scheduled_at=datetime.utcnow() + timedelta(days=3), meeting_link=SECRETS[2]))
        for email, status, expires in (("learner@example.test", "enrolled", None), ("gone@example.test", "cancelled", None), ("waiting@example.test", "pending_approval", None),
                                       ("expired@example.test", "enrolled", datetime.utcnow() - timedelta(days=1))):
            db.add(TrainingEnrolment(training_id=tid, participant_name=email, participant_email=email, status=status, access_expires_at=expires, qr_code=uuid4().hex[:12]))
        db.commit()
    people = {
        "owner": {"role": "admin", "tenant_id": str(tenant), "email": "owner@example.test"},
        "provider": {"role": "provider", "tenant_id": str(tenant), "email": "coach@example.test"},
        "other_business": {"role": "admin", "tenant_id": str(uuid4()), "email": "rival@example.test"},
        "other_provider": {"role": "provider", "tenant_id": str(uuid4()), "email": "rival-coach@example.test"},
        "learner": {"role": "customer", "email": "learner@example.test"},
        "learner_capitals": {"role": "customer", "email": "Learner@Example.test"},
        "cancelled": {"role": "customer", "email": "gone@example.test"},
        "pending": {"role": "customer", "email": "waiting@example.test"},
        "expired": {"role": "customer", "email": "expired@example.test"},
        "stranger": {"role": "customer", "email": "nobody@example.test"},
        "anonymous": None,
    }
    current = {"user": None}
    app = FastAPI()
    app.include_router(routes.router, prefix="/api/v1/trainings")

    def database():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[get_current_user] = lambda: current["user"]
    app.dependency_overrides[get_optional_current_user] = lambda: current["user"]
    with TestClient(app) as client:
        def get(who, path=""):
            current["user"] = people[who]
            return client.get(f"/api/v1/trainings/{tid}{path}" if path is not None else "/api/v1/trainings/")

        yield get, sessions, tid
    engine.dispose()


ROUTES = ["", "/sections", "/sections/s1/lessons/l1", "/live-sessions", "/content", "/meeting-link", None]       # None: the public list
NO_ACCESS = ["other_business", "other_provider", "cancelled", "pending", "expired", "stranger"]


@pytest.mark.parametrize("who", NO_ACCESS)
@pytest.mark.parametrize("path", ROUTES)
def test_nobody_else_reads_a_link_from_any_route(world, who, path):
    get, _, _ = world

    answer = get(who, path)

    assert answer.status_code in (200, 403), answer.text
    assert not [secret for secret in (*SECRETS, "https://zoom.test/locked") if secret in answer.text]


def test_the_list_needs_no_sign_in_and_gives_no_links(world):
    get, _, _ = world

    answer = get("anonymous", None)

    assert answer.status_code == 200 and "Calm Course" in answer.text and "zoom.test" not in answer.text and SECRETS[3] not in answer.text


@pytest.mark.parametrize("who", ["owner", "provider"])
def test_the_owning_business_reads_every_link(world, who):
    get, _, _ = world

    detail = get(who).text
    assert SECRETS[0] in detail and SECRETS[1] in detail and "https://zoom.test/locked" in detail and SECRETS[3] in detail
    assert SECRETS[1] in get(who, "/sections").text and SECRETS[1] in get(who, "/sections/s1/lessons/l1").text
    assert SECRETS[2] in get(who, "/live-sessions").text and SECRETS[2] in get(who, "/meeting-link").text
    assert SECRETS[0] in get(who, None).text


def test_an_enrolled_learner_reads_open_lessons_but_not_locked_ones(world):
    get, _, _ = world

    for path in ("", "/sections", "/sections/s1/lessons/l1", "/content"):
        answer = get("learner", path)
        assert answer.status_code == 200 and SECRETS[1] in answer.text, path
        assert "zoom.test/locked" not in answer.text, path
    assert "zoom.test/locked" not in get("learner", "/sections/s1/lessons/l2").text
    assert SECRETS[2] in get("learner", "/meeting-link").text and SECRETS[2] in get("learner", "/live-sessions").text
    assert "zoom.test" not in get("learner", None).text                                 # the list is for browsing


def test_the_learners_email_is_matched_whatever_its_capitals(world):
    get, _, _ = world

    assert SECRETS[2] in get("learner_capitals", "/meeting-link").text and SECRETS[2] in get("learner_capitals", "/live-sessions").text


def test_a_learner_loses_the_links_when_the_training_is_withdrawn(world):
    get, sessions, tid = world
    with sessions() as db:
        db.get(Training, tid).status = "unpublished"
        db.commit()

    assert get("learner", "/meeting-link").status_code == 403
    assert "zoom.test" not in get("learner", "/live-sessions").text and "zoom.test" not in get("learner").text


def test_a_missing_training_is_404(world):
    get, sessions, tid = world
    with sessions() as db:
        db.get(Training, tid).is_deleted = True
        db.commit()

    assert get("owner", "/meeting-link").status_code == 404 and get("owner", "/live-sessions").status_code == 404


def test_search_results_carry_no_links(world):
    _, sessions, _ = world
    with sessions() as db:
        found = search_service.search_trainings_service(db, query="Calm")

    text = json.dumps(found.model_dump(mode="json"))
    assert "Calm Course" in text and "zoom.test" not in text and SECRETS[3] not in text
