"""Paid event checkout paid online: a pending order and a held, unpaid registration until the payment is verified (app/services/event_holds.py)."""
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from fastapi import HTTPException

from app.core.config import settings
from app.models.event_aux_models import EventOrder, EventRegistration
from app.models.event_model import Event
from app.models.payment_model import Payment
from app.schemas.event_schema import EventCheckInRequest, EventCheckoutRequest
from app.services import event_holds, event_service
from tests.pay_support import TENANT_A, notices_of, world  # noqa: F401

BILLING = {"country": "IN", "state": "Karnataka"}


@pytest.fixture
def w(world, monkeypatch):
    monkeypatch.setattr(settings, "EVENT_CHECKOUT_REQUIRES_PAYMENT", True)
    world.invites, world.confirmations = [], []
    monkeypatch.setattr("app.services.scheduling_sync.event_changed", lambda event_id: world.invites.append(event_id))
    # recorded instead of run: the real ones write notification tables and send e-mail
    from app.services import notification_triggers

    for name in [n for n in dir(notification_triggers) if n.startswith("notify_")]:
        monkeypatch.setattr(notification_triggers, name, lambda *a, **k: None)
    monkeypatch.setattr(notification_triggers, "notify_registration_confirmation",
                        lambda _db, event, reg: world.confirmations.append(reg.participant_email))
    return world


def make_event(w, *, capacity="5", price="2000", status="published"):
    event = Event(tenant_id=TENANT_A, title="Wellness Summit", description="d", category="Wellness", organiser_name="Org", organiser_contact="o@example.test",
                  start_date=datetime.utcnow() + timedelta(days=10), end_date=datetime.utcnow() + timedelta(days=11), time_zone="UTC", delivery_mode="in_person",
                  pricing_type="paid", currency="INR", capacity=capacity, sessions=[], status=status,
                  ticket_types=[{"id": "general", "name": "General", "price": price}])
    w.db.add(event)
    w.db.commit()
    return event


def checkout(w, event, user, *, quantity=1, provider="marketplace", email=None, caller=None):
    payload = EventCheckoutRequest(participant_name=user["name"], participant_email=email or user["email"], ticket_type_id="general",
                                   quantity=quantity, payment_provider=provider)
    return event_service.create_event_checkout_service(w.db, event.id, payload, caller or user)


def registrations(w, event):
    w.db.expire_all()
    return w.db.query(EventRegistration).filter(EventRegistration.event_id == event.id).order_by(EventRegistration.created_at).all()


def start_payment(w, user, order):
    return w.as_user(user).post("/payments", json={"purchase_type": "event_order", "purchase_id": str(order.id), "billing": BILLING})


def verify(w, user, payment_id, token="tok_success"):
    return w.as_user(user).post(f"/payments/{payment_id}/verify", json={"test_token": token})


def age(w, order, minutes=45):
    """Moves a checkout into the past, as if the customer had left it."""
    past = timedelta(minutes=minutes)
    for reg in w.db.query(EventRegistration).filter(EventRegistration.event_id == order.event_id, EventRegistration.participant_email == order.participant_email):
        reg.created_at -= past
    w.db.get(EventOrder, order.id).created_at -= past
    w.db.commit()


def order_row(w, order):
    w.db.expire_all()
    return w.db.get(EventOrder, order.id)


def test_nothing_is_confirmed_until_the_payment_is_verified(w):
    event = make_event(w)
    priya = w.people.priya

    order = checkout(w, event, priya)

    assert (order.status, order.payment_status) == ("pending", "pending")
    [reg] = registrations(w, event)
    assert reg.status == "pending_payment" and reg.qr_code is None
    assert w.invites == [] and w.confirmations == [] and event_service._seats_taken(w.db, event.id) == 1
    quote = w.as_user(priya).post("/payments/quote", json={"purchase_type": "event_order", "purchase_id": str(order.id), "billing": BILLING})
    assert quote.status_code == 200 and quote.json()["gateway"] == "test", quote.text
    created = start_payment(w, priya, order)
    assert created.status_code == 201, created.text
    assert registrations(w, event)[0].status == "pending_payment"

    paid = verify(w, priya, created.json()["payment"]["id"])

    assert paid.status_code == 200 and paid.json()["status"] == "succeeded", paid.text
    row = order_row(w, order)
    assert (row.status, row.payment_status) == ("confirmed", "confirmed")
    [reg] = registrations(w, event)
    assert reg.status == "confirmed" and reg.qr_code
    assert w.invites == [event.id] and w.confirmations == [priya["email"]]
    assert w.db.get(Payment, UUID(paid.json()["id"])).needs_reconciliation is False


def test_the_switch_off_keeps_the_old_behaviour_and_merchant_collection_is_unchanged(w, monkeypatch):
    event = make_event(w)
    merchant = checkout(w, event, w.people.ravi, provider="merchant")
    assert (merchant.status, merchant.payment_status) == ("confirmed", "confirmed")

    monkeypatch.setattr(settings, "EVENT_CHECKOUT_REQUIRES_PAYMENT", False)
    order = checkout(w, event, w.people.priya)

    assert (order.status, order.payment_status) == ("confirmed", "confirmed")
    assert [r.status for r in registrations(w, event)] == ["confirmed", "confirmed"]


def test_a_failed_payment_leaves_the_order_waiting(w):
    event = make_event(w)
    order = checkout(w, event, w.people.priya)

    failed = verify(w, w.people.priya, start_payment(w, w.people.priya, order).json()["payment"]["id"], "tok_fail")

    assert failed.json()["status"] == "failed"
    assert order_row(w, order).status == "pending" and registrations(w, event)[0].status == "pending_payment"
    again = start_payment(w, w.people.priya, order)
    assert again.status_code == 201 and verify(w, w.people.priya, again.json()["payment"]["id"]).json()["status"] == "succeeded"
    assert registrations(w, event)[0].status == "confirmed"


def test_repeating_a_checkout_reuses_the_order_and_a_changed_one_replaces_it(w):
    event = make_event(w)
    first = checkout(w, event, w.people.priya)

    assert checkout(w, event, w.people.priya).id == first.id and len(registrations(w, event)) == 1
    with pytest.raises(HTTPException) as other:                      # someone else cannot take over or read the held order
        checkout(w, event, w.people.priya, caller=w.people.ravi)
    assert other.value.status_code == 409

    second = checkout(w, event, w.people.priya, quantity=2)

    assert second.id != first.id and order_row(w, first).status == "cancelled"
    assert [r.status for r in registrations(w, event)] == ["cancelled", "pending_payment"]
    assert event_service._seats_taken(w.db, event.id) == 2
    assert start_payment(w, w.people.priya, first).status_code == 409


def test_an_unpaid_checkout_holds_the_seat_only_for_a_while(w):
    event = make_event(w, capacity="1")
    order = checkout(w, event, w.people.priya)
    with pytest.raises(HTTPException) as full:
        checkout(w, event, w.people.ravi)
    assert full.value.status_code == 400

    age(w, order)
    taken = checkout(w, event, w.people.ravi)

    assert taken.status == "pending" and order_row(w, order).status == "expired"
    late = start_payment(w, w.people.priya, order)
    assert late.status_code == 409 and "hold ran out" in late.json()["detail"]


def test_money_that_arrives_after_the_hold_ran_out(w):
    event = make_event(w, capacity="1")
    order = checkout(w, event, w.people.priya)
    payment_id = start_payment(w, w.people.priya, order).json()["payment"]["id"]
    age(w, order)
    assert event_holds.expire_stale(w.db) == 1

    assert verify(w, w.people.priya, payment_id).json()["status"] == "succeeded"       # the seat is still free: given back

    assert order_row(w, order).status == "confirmed" and registrations(w, event)[0].status == "confirmed"


def test_money_for_a_seat_that_is_gone_is_flagged_for_refund(w):
    event = make_event(w, capacity="1")
    order = checkout(w, event, w.people.priya)
    payment_id = start_payment(w, w.people.priya, order).json()["payment"]["id"]
    age(w, order)
    checkout(w, event, w.people.ravi)                                # takes the freed seat

    verify(w, w.people.priya, payment_id)

    w.db.expire_all()
    payment = w.db.get(Payment, UUID(payment_id))
    assert payment.needs_reconciliation is True and "full" in payment.extra["fulfilment_problem"]
    assert order_row(w, order).status == "expired"
    assert w.invites == []


def test_an_unpaid_registration_is_not_a_ticket(w):
    event = make_event(w)
    order = checkout(w, event, w.people.priya)
    [reg] = registrations(w, event)

    with pytest.raises(HTTPException) as refused:
        event_service.check_in_service(w.db, event.id, EventCheckInRequest(registration_id=reg.id), w.people.asha)
    assert refused.value.status_code == 400 and "not paid" in refused.value.detail
    with pytest.raises(HTTPException) as refund:
        event_service.create_event_refund_service(w.db, event.id, order.id, None, w.people.priya)
    assert refund.value.status_code == 400
    assert event_service.get_event_attendance_service(w.db, event.id).total_registered == 0

    event_service.cancel_registration_service(w.db, event.id, reg.id, w.people.priya)

    assert order_row(w, order).status == "cancelled" and registrations(w, event)[0].status == "cancelled"
    assert event_service._seats_taken(w.db, event.id) == 0
