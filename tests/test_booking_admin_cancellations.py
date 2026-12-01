"""Revised booking document, Events and Trainings: the business cancels one attendee / learner (reason required, refund, notification),
the whole Event is cancelled (registrations, waitlist and orders closed), and manual (walk-in) registration is limited to free, physical,
in-window registrations by default."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from event_sql_support import (
    API, EventOrder, EventRegistration, EventWaitlist, client_for, customer_user, make_enterprise, make_event, make_order, make_registration,
    make_session, make_waitlist, reset_overrides, silence_side_effects, staff_user,
)
from app.models.training_model import TrainingEnrolment, TrainingOrder
from tests.test_training_backend_audit import audit  # noqa: F401


@pytest.fixture
def env(monkeypatch):
    silence_side_effects(monkeypatch)
    sent = []
    monkeypatch.setattr("app.services.notification_triggers._safe_notify", lambda db, title, msg, *a, **k: sent.append({"title": title, "message": msg, **k}))
    db = make_session()
    tenant = uuid4()
    ent = make_enterprise(db, tenant)
    event = make_event(db, tenant, ent, capacity="50")
    yield SimpleNamespace(db=db, tenant=tenant, ent=ent, event=event, owner=staff_user(tenant, "admin"), sent=sent)
    reset_overrides()
    db.close()


def fresh(env, model, row_id):
    env.db.expire_all()
    return env.db.get(model, row_id)


# ---------------------------------------------------------------- Events: one attendee

def test_the_organizer_must_give_a_reason_and_the_attendee_is_refunded_and_told(env):
    reg = make_registration(env.db, env.event, "ann@example.com")
    order = make_order(env.db, env.event, "ann@example.com", amount="500")          # paid outside the payments module (no online payment)
    other = make_registration(env.db, env.event, "bob@example.com")
    owner = client_for(env.db, env.owner)

    missing = owner.delete(f"{API}/{env.event.id}/registrations/{reg.id}")
    assert missing.status_code == 422 and missing.json()["detail"]["code"] == "CANCELLATION_REASON_REQUIRED"
    assert fresh(env, EventRegistration, reg.id).status == "confirmed"

    done = owner.post(f"{API}/{env.event.id}/registrations/{reg.id}/cancel", json={"reason": "Venue capacity reduced"})
    assert done.status_code == 200 and done.json()["cancelled_by"] == "cancelled_by_merchant" and done.json()["cancel_reason"] == "Venue capacity reduced"
    row = fresh(env, EventRegistration, reg.id)
    assert (row.status, row.cancelled_by_role, row.cancel_reason) == ("cancelled", "merchant", "Venue capacity reduced") and row.cancelled_at
    paid = fresh(env, EventOrder, order.id)
    assert paid.status == "refund_requested" and "Venue capacity reduced" in paid.refund_reason
    assert fresh(env, EventRegistration, other.id).status == "confirmed"                       # other attendees are not affected
    [note] = [n for n in env.sent if n["title"].startswith("Registration Cancelled")]
    assert "cancelled by the organizer" in note["message"] and "Reason: Venue capacity reduced" in note["message"]


def test_an_attendee_cancels_without_a_reason_and_nothing_is_refunded_by_the_system(env):
    reg = make_registration(env.db, env.event, "cat@example.com")
    order = make_order(env.db, env.event, "cat@example.com", amount="500")
    done = client_for(env.db, customer_user("cat@example.com")).delete(f"{API}/{env.event.id}/registrations/{reg.id}")
    assert done.status_code == 200 and done.json()["cancelled_by"] == "cancelled_by_customer"
    assert fresh(env, EventOrder, order.id).status == "confirmed"                              # the customer uses the refund request flow


# ---------------------------------------------------------------- Events: the whole Event

def test_cancelling_the_event_cancels_registrations_closes_the_waitlist_and_settles_orders(env):
    a = make_registration(env.db, env.event, "a@example.com")
    attended = make_registration(env.db, env.event, "b@example.com", status="attended")
    paid = make_order(env.db, env.event, "a@example.com", amount="500")
    unpaid = make_order(env.db, env.event, "c@example.com", amount="500", status="pending", payment_status="pending")
    waiting = make_waitlist(env.db, env.event, "w@example.com")

    resp = client_for(env.db, env.owner).patch(f"{API}/{env.event.id}/status", json={"status": "cancelled", "reason": "Speaker unavailable"})
    assert resp.status_code == 200, resp.text
    row = fresh(env, EventRegistration, a.id)
    assert (row.status, row.cancelled_by_role, row.cancel_reason) == ("cancelled", "merchant", "Speaker unavailable")
    assert fresh(env, EventRegistration, attended.id).status == "attended"                     # attendance already recorded is kept
    assert fresh(env, EventOrder, paid.id).status == "refund_requested"
    assert (fresh(env, EventOrder, unpaid.id).status, fresh(env, EventOrder, unpaid.id).payment_status) == ("cancelled", "cancelled")
    assert fresh(env, EventWaitlist, waiting.id).status == "cancelled"
    assert any("Reason: Speaker unavailable" in n["message"] for n in env.sent if n["title"].startswith("Event Cancelled"))


# ---------------------------------------------------------------- Events: manual registration defaults

def walk_in(env, event):
    return client_for(env.db, env.owner).post(f"{API}/{event.id}/walk-in", json={"participant_name": "Walk In", "participant_email": f"{uuid4().hex[:8]}@example.com"})


def test_manual_registration_is_free_physical_and_inside_the_window_by_default(env):
    assert walk_in(env, env.event).status_code == 201
    virtual = make_event(env.db, env.tenant, env.ent, delivery_mode="online", capacity="50")
    assert walk_in(env, virtual).json()["detail"]["code"] == "VIRTUAL_MANUAL_REGISTRATION_NOT_ALLOWED"
    hybrid = make_event(env.db, env.tenant, env.ent, delivery_mode="hybrid", capacity="50")
    assert walk_in(env, hybrid).status_code == 201                                             # registered as physical participation
    paid = make_event(env.db, env.tenant, env.ent, pricing_type="paid", price="500", capacity="50")
    assert walk_in(env, paid).json()["detail"]["code"] == "PAID_MANUAL_REGISTRATION_NOT_AVAILABLE"
    closed = make_event(env.db, env.tenant, env.ent, capacity="50", registration_close_at=datetime.utcnow() - timedelta(hours=1))
    late = walk_in(env, closed)
    assert late.status_code == 400 and "closed" in late.json()["detail"].lower()


# ---------------------------------------------------------------- Trainings: one learner

def test_the_business_cancels_a_learner_with_a_reason_and_the_order_is_settled(audit):  # noqa: F811
    sessions, client, user, tid, _ = audit
    user["role"], user["id"] = "admin", str(uuid4())
    with sessions() as db:
        paid_learner = TrainingEnrolment(training_id=tid, participant_name="Paid", participant_email="paid@example.com", status="enrolled")
        holding = TrainingEnrolment(training_id=tid, participant_name="Hold", participant_email="hold@example.com", status="pending_payment")
        db.add_all([paid_learner, holding])
        db.flush()
        db.add_all([TrainingOrder(training_id=tid, participant_name="Paid", participant_email="paid@example.com", amount="100", currency="INR",
                                  payment_status="confirmed", status="confirmed", enrolment_id=paid_learner.id),
                    TrainingOrder(training_id=tid, participant_name="Hold", participant_email="hold@example.com", amount="100", currency="INR",
                                  payment_status="pending", status="pending", enrolment_id=holding.id,
                                  hold_expires_at=datetime.utcnow() + timedelta(minutes=20))])
        db.commit()
        paid_id, hold_id = paid_learner.id, holding.id

    missing = client.delete(f"/api/v1/trainings/{tid}/enrolments/{paid_id}")
    assert missing.status_code == 422 and missing.json()["detail"]["code"] == "CANCELLATION_REASON_REQUIRED"
    done = client.post(f"/api/v1/trainings/{tid}/enrolments/{paid_id}/cancel", json={"reason": "Batch merged"})
    assert done.status_code == 200 and done.json()["cancelled_by"] == "cancelled_by_merchant" and done.json()["cancel_reason"] == "Batch merged"
    assert client.delete(f"/api/v1/trainings/{tid}/enrolments/{hold_id}", params={"reason": "Batch merged"}).status_code == 200
    with sessions() as db:
        row = db.get(TrainingEnrolment, paid_id)
        assert (row.status, row.cancelled_by_role, row.cancel_reason) == ("cancelled", "merchant", "Batch merged")
        orders = {o.enrolment_id: o for o in db.query(TrainingOrder).all()}
        assert orders[paid_id].status == "refund_requested"
        assert (orders[hold_id].status, orders[hold_id].payment_status, orders[hold_id].hold_expires_at) == ("cancelled", "cancelled", None)


def test_a_learner_cancels_their_own_enrolment_without_a_reason(audit):  # noqa: F811
    sessions, client, user, tid, _ = audit
    user["role"], user["email"] = "customer", "me@example.com"
    with sessions() as db:
        mine = TrainingEnrolment(training_id=tid, participant_name="Me", participant_email="me@example.com", status="enrolled")
        db.add(mine)
        db.commit()
        mine_id = mine.id
    done = client.delete(f"/api/v1/trainings/{tid}/enrolments/{mine_id}")
    assert done.status_code == 200 and done.json()["cancelled_by"] == "cancelled_by_customer"
