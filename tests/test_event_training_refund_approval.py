"""Approving an Event or Training refund sends the money back through the shared Refund service: gateway refund, tax reversal, credit note."""
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.models.event_aux_models import EventOrder
from app.models.payment_model import Invoice, Payment, Refund, TaxTransaction
from app.models.training_model import TrainingOrder
from app.services import event_service, training_service
from app.services import refund_service
from tests.pay_support import event_order, india_gst, post_rule, world  # noqa: F401
from tests.pay_support import pay as pay_event
from tests.test_pay_service_training_and_alerts import pay as pay_any, training_order

approve = SimpleNamespace(action="approve", reason="Customer asked in time")
reject = SimpleNamespace(action="reject", reason="Too late")


def request_refund_on(world, order):
    order.status, order.payment_status, order.refund_reason = "refund_requested", "refund_requested", "Cannot attend"
    world.db.commit()


def approve_event(world, order, payload=approve):
    return event_service.approve_event_refund_service(world.db, order.event_id, order.id, payload, current_user=world.people.asha)


def test_an_online_paid_event_order_is_refunded_through_the_payments_module(world):
    post_rule(world, rate="5")
    priya = world.people.priya
    order = event_order(world, priya, amount="2000")
    paid = pay_event(world, priya, order).json()
    assert paid["status"] == "succeeded"
    world.db.expire_all()
    request_refund_on(world, world.db.get(EventOrder, order.id))

    done = approve_event(world, world.db.get(EventOrder, order.id))

    assert done["status"] == "refunded" and done["payment_status"] == "refunded" and done["manual_refund_required"] is False
    assert done["refund"]["status"] == "completed" and Decimal(done["refund"]["amount"]) == Decimal("2100.00")
    world.db.expire_all()
    refund = world.db.query(Refund).one()
    payment = world.db.get(Payment, refund.payment_id)
    assert refund.status == "completed" and refund.gateway_refund_id and Decimal(refund.tax_refunded) == Decimal("100.00")
    assert payment.status == "refunded" and Decimal(payment.refunded_amount) == Decimal("2100.00")
    assert refund.credit_note_id is not None and world.db.get(Invoice, refund.credit_note_id) is not None            # credit note issued
    reversed_tax = world.db.query(TaxTransaction).filter(TaxTransaction.refund_id == refund.id).all()
    assert reversed_tax and sum(Decimal(t.tax_amount) for t in reversed_tax) == Decimal("-100.00")                    # the tax is reversed


def test_approving_twice_never_refunds_twice(world):
    post_rule(world, rate="5")
    order = event_order(world, world.people.priya, amount="2000")
    pay_event(world, world.people.priya, order)
    world.db.expire_all()
    request_refund_on(world, world.db.get(EventOrder, order.id))
    approve_event(world, world.db.get(EventOrder, order.id))

    with pytest.raises(HTTPException) as again:
        approve_event(world, world.db.get(EventOrder, order.id))

    assert again.value.status_code == 400
    assert world.db.query(Refund).count() == 1


def test_an_event_order_paid_outside_the_payments_module_is_marked_for_a_direct_refund(world):
    order = event_order(world, world.people.priya, amount="2000", payment_status="confirmed")       # no online payment behind it
    request_refund_on(world, order)

    done = approve_event(world, order)

    assert done["status"] == "refunded" and done["refund"] is None and done["manual_refund_required"] is True
    assert "directly" in done["message"] and world.db.query(Refund).count() == 0


def test_a_gateway_refusal_leaves_the_order_waiting_and_can_be_approved_again(world, monkeypatch):
    post_rule(world, rate="5")
    order = event_order(world, world.people.priya, amount="2000")
    pay_event(world, world.people.priya, order)
    world.db.expire_all()
    request_refund_on(world, world.db.get(EventOrder, order.id))
    
    real = refund_service.process

    def refuse(db, refund, **kw):
        refund.status, refund.failure_reason = "failed", "The gateway refused the refund"
        db.commit()
        return refund

    monkeypatch.setattr(refund_service, "process", refuse)
    with pytest.raises(HTTPException) as failed:
        approve_event(world, world.db.get(EventOrder, order.id))
    assert failed.value.status_code == 502 and failed.value.detail["code"] == "REFUND_FAILED" and failed.value.detail["refund_id"]
    world.db.expire_all()
    stuck = world.db.get(EventOrder, order.id)
    assert stuck.status == "refund_requested" and stuck.payment_status == "refund_requested"                 # untouched

    monkeypatch.setattr(refund_service, "process", real)
    done = approve_event(world, world.db.get(EventOrder, order.id))
    assert done["status"] == "refunded" and done["refund"]["status"] == "completed"
    assert world.db.query(Refund).filter(Refund.status == "completed").count() == 1


def test_rejecting_an_event_refund_restores_the_order_and_moves_no_money(world):
    post_rule(world, rate="5")
    order = event_order(world, world.people.priya, amount="2000")
    pay_event(world, world.people.priya, order)
    world.db.expire_all()
    request_refund_on(world, world.db.get(EventOrder, order.id))

    done = approve_event(world, world.db.get(EventOrder, order.id), reject)

    assert done["status"] == "confirmed" and done["refund"] is None and done["manual_refund_required"] is False
    assert world.db.query(Refund).count() == 0


def test_an_online_paid_training_order_is_refunded_through_the_payments_module(world):
    priya = world.people.priya
    order = training_order(world, priya, amount="1200")
    paid = pay_any(world, priya, "training_order", order.id).json()
    assert paid["status"] == "succeeded"
    world.db.expire_all()
    stored = world.db.get(TrainingOrder, order.id)
    request_refund_on(world, stored)

    done = training_service.approve_training_refund_service(world.db, stored.training_id, stored.id, approve)

    assert done["status"] == "refunded" and done["refund"]["status"] == "completed" and done["manual_refund_required"] is False
    world.db.expire_all()
    refund = world.db.query(Refund).one()
    assert refund.status == "completed" and refund.credit_note_id is not None and world.db.get(Payment, refund.payment_id).status == "refunded"


def test_a_training_gateway_refusal_leaves_the_order_waiting(world, monkeypatch):
    priya = world.people.priya
    order = training_order(world, priya, amount="1200")
    pay_any(world, priya, "training_order", order.id)
    world.db.expire_all()
    stored = world.db.get(TrainingOrder, order.id)
    request_refund_on(world, stored)

    def refuse(db, refund, **kw):
        refund.status = "failed"
        db.commit()
        return refund

    monkeypatch.setattr(refund_service, "process", refuse)
    with pytest.raises(HTTPException) as failed:
        training_service.approve_training_refund_service(world.db, stored.training_id, stored.id, approve)

    assert failed.value.status_code == 502
    world.db.expire_all()
    assert world.db.get(TrainingOrder, order.id).status == "refund_requested"


def test_a_training_order_paid_outside_the_payments_module_is_marked_for_a_direct_refund(world):
    order = training_order(world, world.people.priya, amount="1200")
    order.status, order.payment_status = "refund_requested", "refund_requested"
    world.db.commit()

    done = training_service.approve_training_refund_service(world.db, order.training_id, order.id, approve)

    assert done["status"] == "refunded" and done["refund"] is None and done["manual_refund_required"] is True
