"""GET /api/v1/calendar returns a published, scheduled Training as a `training` entry spanning its start/end dates and times, with or without
enrolment, separate from any live sessions."""
from datetime import datetime
from uuid import UUID

from app.models.training_model import Training, TrainingEnrolment, TrainingLiveSession
from tests.test_service_bookings import w  # noqa: F401
from tests.test_unified_calendar import CAL, cal  # noqa: F401


def make_training(w, **extra):  # noqa: F811
    fields = dict(tenant_id=w.tenant, enterprise_id=w.ent.id, title="The Bioenergetic Blueprint", category="Wellness", status="published", capacity="20",
                  delivery_mode="online", time_zone="Asia/Kolkata", instructor_id=UUID(w.people.coach["id"]), instructor_name="Coach Alex",
                  start_date=datetime(2026, 11, 28), end_date=datetime(2027, 1, 30), start_time="09:00", end_time="17:00",
                  sections=[], assessments=[], assignments=[], moderation_history=[])
    fields.update(extra)
    row = Training(**fields)
    w.db.add(row)
    w.db.commit()
    return row


def get(w, user, start, end, **params):  # noqa: F811
    return w.as_user(user).get(CAL, params={"date_from": start, "date_to": end, "timezone": "Asia/Kolkata", **params})


def trainings(resp):
    assert resp.status_code == 200, resp.text
    return [item for item in resp.json()["items"] if item["kind"] == "training"]


def test_a_published_training_appears_with_its_dates_and_times_without_any_enrolment(cal):  # noqa: F811
    training = make_training(cal)
    items = trainings(get(cal, cal.people.admin, "2026-12-01", "2027-01-15"))
    assert len(items) == 1
    item = items[0]
    assert item["id"] == f"training:{training.id}" and item["module"] == "training" and item["training_id"] == str(training.id)
    assert item["title"] == "The Bioenergetic Blueprint" and item["status"] == "scheduled"
    assert item["starts_at"].startswith("2026-11-28T09:00") and item["ends_at"].startswith("2027-01-30T17:00")     # the whole multi-day period, at its times
    assert item["attendees"]["registered"] == 0 and item["attendees"]["capacity"] == 20
    assert item["meeting"] is None and item["provider_name"] == "Coach Alex"
    assert item["detail_path"] == f"/api/v1/trainings/{training.id}"


def test_it_shows_on_every_day_it_spans_and_not_outside(cal):  # noqa: F811
    make_training(cal)
    for inside in ("2026-11-28", "2026-12-25", "2027-01-30"):                    # the first, a middle and the LAST day (a date with no time still counts in full)
        assert len(trainings(get(cal, cal.people.admin, inside, inside))) == 1, inside
    for outside in ("2026-11-27", "2027-01-31"):
        assert trainings(get(cal, cal.people.admin, outside, outside)) == [], outside


def test_dates_saved_without_times_cover_whole_days(cal):  # noqa: F811
    make_training(cal, start_time=None, end_time=None)
    item = trainings(get(cal, cal.people.admin, "2027-01-30", "2027-01-30"))[0]
    assert item["starts_at"].startswith("2026-11-28T00:00") and item["ends_at"].startswith("2027-01-30T23:59")


def test_enrolment_counts_and_a_self_paced_training_with_dates_also_appear(cal):  # noqa: F811
    training = make_training(cal, delivery_mode="self_paced")
    cal.db.add_all([TrainingEnrolment(training_id=training.id, participant_name="L", participant_email="l@example.test", status="enrolled", qr_code="aaaaaaaaaaaa"),
                    TrainingEnrolment(training_id=training.id, participant_name="M", participant_email="m@example.test", status="pending_payment", qr_code="bbbbbbbbbbbb")])
    cal.db.commit()
    item = trainings(get(cal, cal.people.admin, "2026-12-01", "2026-12-01"))[0]
    assert item["delivery_mode"] == "self_paced" and item["attendees"]["registered"] == 1 and item["attendees"]["pending_payment"] == 1


def test_only_published_or_completed_trainings_and_never_undated_ones(cal):  # noqa: F811
    make_training(cal, title="Draft one", status="draft")
    make_training(cal, title="Pending one", status="pending_approval")
    make_training(cal, title="No dates", start_date=None, end_date=None)
    make_training(cal, title="Live one")
    assert [i["title"] for i in trainings(get(cal, cal.people.admin, "2026-12-01", "2026-12-01"))] == ["Live one"]


def test_live_sessions_stay_separate_entries(cal):  # noqa: F811
    training = make_training(cal)
    cal.db.add(TrainingLiveSession(training_id=training.id, title="Live Q&A", scheduled_at=datetime(2026, 12, 5, 4, 30), duration_minutes="45"))
    cal.db.commit()
    resp = get(cal, cal.people.admin, "2026-12-05", "2026-12-05")
    kinds = sorted(i["kind"] for i in resp.json()["items"] if i["module"] == "training")
    assert kinds == ["training", "training_session"]


def test_scoping_by_business_and_provider(cal):  # noqa: F811
    mine = make_training(cal)
    day = ("2026-12-01", "2026-12-01")
    assert [i["training_id"] for i in trainings(get(cal, cal.people.admin, *day))] == [str(mine.id)]
    assert [i["training_id"] for i in trainings(get(cal, cal.people.coach, *day))] == [str(mine.id)]            # the Provider who instructs it
    assert trainings(get(cal, cal.people.other_coach, *day)) == []                                              # another Provider: not theirs
    assert trainings(get(cal, cal.people.other_admin, *day)) == []                                              # another business
    assert len(trainings(get(cal, cal.people.root, *day))) == 1                                                 # Super Admin: the platform
    assert trainings(get(cal, cal.people.admin, *day, modules="service,event")) == []                           # the module filter still applies
