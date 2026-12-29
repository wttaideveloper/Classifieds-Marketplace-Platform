"""A cancelled event registration, product order, service booking or training enrolment stays in GET /payments and GET /invoices."""
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.db.database import Base
from app.models.cart_model import OrderStatusEvent
from app.models.event_aux_models import EventOrder, EventRegistration
from app.models.event_model import Event
from app.models.payment_model import Payment
from app.models.product_model import Product
from app.models.training_model import TrainingEnrolment
from app.services import event_holds, event_service, order_service, service_booking_service, training_service
from tests.pay_support import TENANT_A, cart_order, world  # noqa: F401
from tests.test_pay_service_training_and_alerts import pay, service_booking, training_order


@pytest.fixture(autouse=True)
def quiet(world, monkeypatch):  # noqa: F811
    Base.metadata.create_all(world.db.get_bind(), tables=[OrderStatusEvent.__table__, Product.__table__])
    monkeypatch.setattr("app.services.notification_triggers.notify_single_cancellation", lambda *a, **k: None, raising=False)
    monkeypatch.setattr("app.services.scheduling_sync.event_changed", lambda *a, **k: None, raising=False)
    monkeypatch.setattr("app.services.notification_triggers.notify_registration_confirmation", lambda *a, **k: None, raising=False)


def payments(w, user, **params):
    response = w.as_user(user).get("/payments", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def invoices(w, user):
    response = w.as_user(user).get("/invoices")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def event_registration(w, user, *, amount="750", order=True, title="Breathwork Evening", unpaid=False):
    event = Event(tenant_id=TENANT_A, title=title, status="published", currency="INR", start_date=datetime.utcnow() + timedelta(days=5),
                  end_date=datetime.utcnow() + timedelta(days=5, hours=2))
    w.db.add(event)
    w.db.flush()
    row = None
    if order:
        row = EventOrder(event_id=event.id, participant_name=user["name"], participant_email=user["email"], quantity="1", amount=amount, currency="INR",
                         status="pending" if unpaid else "confirmed", payment_status="pending" if unpaid else "confirmed")
        w.db.add(row)
    reg = EventRegistration(event_id=event.id, participant_name=user["name"], participant_email=user["email"], user_id=UUID(user["id"]),
                            status=event_holds.PENDING if unpaid else "confirmed")
    w.db.add(reg)
    w.db.commit()
    return event, reg, row


def cancel_registration(w, user, event, reg):
    return event_service.cancel_registration_service(w.db, event.id, reg.id, current_user=user)


def test_the_reported_case_a_cancelled_registration_that_never_had_a_payment_is_listed(world):  # noqa: F811
    w, me = world, world.people.priya
    event, reg, order = event_registration(w, me)
    assert payments(w, me)["total"] == 0

    assert cancel_registration(w, me, event, reg)["refund"] is None

    listed = payments(w, me)
    assert listed["total"] == 1
    row = listed["items"][0]
    assert (row["record_type"], row["status"], row["payment_status"], row["purchase_type"], row["purchase_id"]) == (
        "cancelled_purchase", "cancelled", "no_payment_record", "event_order", str(order.id))
    assert row["total_amount"] == "750.00" and row["charge_currency"] == "INR" and row["purchase_cancelled_at"] and row["created_at"]
    assert row["lines"][0]["description"] == "Breathwork Evening" and row["actions"] == [] and row["invoice_id"] is None
    assert w.as_user(me).get(f"/payments/{row['id']}").json() == row
    assert invoices(w, me) == []                                                   # nothing was billed, so there is no invoice
    assert payments(w, me, paid_only=True)["total"] == 0
    assert payments(w, me, status="cancelled")["total"] == 1 and payments(w, me, status="succeeded")["total"] == 0
    assert payments(w, w.people.ravi)["total"] == 0 and w.as_user(w.people.ravi).get(f"/payments/{row['id']}").status_code == 404
    assert payments(w, w.people.asha)["total"] == 0                               # the business's list stays real payments only


def test_a_free_registration_without_any_order_is_listed_with_a_zero_amount(world):  # noqa: F811
    w, me = world, world.people.priya
    event, reg, _ = event_registration(w, me, order=False)
    cancel_registration(w, me, event, reg)
    row = payments(w, me)["items"][0]
    assert (row["purchase_type"], row["purchase_id"], row["total_amount"]) == ("event_registration", str(reg.id), "0.00")


def test_a_paid_registration_reads_cancelled_then_refunded_and_keeps_its_invoice(world):  # noqa: F811
    w, me = world, world.people.priya
    event, reg, order = event_registration(w, me, unpaid=True)                   # as with EVENT_CHECKOUT_REQUIRES_PAYMENT on
    paid = pay(w, me, "event_order", order.id).json()
    paid = paid.get("payment", paid)
    assert paid["status"] == "succeeded" and paid["payment_status"] == "succeeded" and paid["purchase_status"] is None
    cancel_registration(w, me, event, reg)

    listed = payments(w, me)
    assert listed["total"] == 1                                                    # the payment row only, no second entry
    row = listed["items"][0]
    assert (row["record_type"], row["status"], row["status_label"], row["payment_status"], row["purchase_status"]) == (
        "payment", "cancelled", "Cancelled (paid, not refunded)", "succeeded", "cancelled")
    assert row["refundable_amount"] == row["charge_total"] and row["refunded_amount"] == "0.00"
    invoice = invoices(w, me)[0]
    assert (invoice["status"], invoice["document_status"], invoice["purchase_type"], invoice["purchase_id"]) == ("cancelled", "issued", "event_order", str(order.id))
    assert w.db.get(Payment, UUID(row["id"])).status == "succeeded"              # nothing about the money was rewritten
    assert payments(w, me, status="cancelled")["total"] == 1 and payments(w, me, status="succeeded")["total"] == 0

    refunded = w.as_user(w.people.asha).post("/refunds", json={"payment_id": row["id"], "reason": "Cancelled"})
    assert refunded.status_code in (200, 201), refunded.text
    row = payments(w, me)["items"][0]
    if row["status"] != "refunded":                                                # a refund that waits for approval
        w.as_user(w.people.root).post(f"/refunds/{refunded.json()['id']}/approve", json={})
        row = payments(w, me)["items"][0]
    assert (row["status"], row["payment_status"], row["refund_status"], row["refunded_amount"]) == ("refunded", "refunded", "completed", row["charge_total"])
    by_type = {i["doc_type"]: i for i in invoices(w, me)}
    assert by_type["invoice"]["status"] == "refunded" and by_type["invoice"]["refunded_amount"] == by_type["invoice"]["total"]
    assert by_type["credit_note"]["status"] == "issued"


def test_a_cancelled_product_order(world):  # noqa: F811
    w, me = world, world.people.priya
    paid_order, unpaid_order = cart_order(w, me), cart_order(w, me, total="300")
    assert pay(w, me, "cart_order", paid_order.id).status_code == 200
    order_service.cancel_order(w.db, UUID(me["id"]), paid_order.id, "Changed my mind")
    order_service.cancel_order(w.db, UUID(me["id"]), unpaid_order.id, "Changed my mind")
    waiting = {r["purchase_id"]: r for r in payments(w, me)["items"]}[str(paid_order.id)]
    assert (waiting["status"], waiting["purchase_status"]) == ("succeeded", None)       # paid: only a request until the store approves it
    admin = SimpleNamespace(id=UUID(w.people.root["id"]), role="super_admin", tenant_id=None, is_super_admin=True)
    order_service.decide_cancellation(w.db, admin, paid_order.id, True, None)

    rows = {r["purchase_id"]: r for r in payments(w, me)["items"]}
    assert len(rows) == 2
    assert rows[str(paid_order.id)]["status"] in ("cancelled", "refunded") and rows[str(paid_order.id)]["cancel_reason"] == "Changed my mind"
    assert rows[str(unpaid_order.id)]["record_type"] == "cancelled_purchase" and rows[str(unpaid_order.id)]["total_amount"] == "300.00"
    assert invoices(w, me)[0]["status"] in ("cancelled", "refunded")


def test_a_cancelled_service_booking(world):  # noqa: F811
    w, me = world, world.people.priya
    paid_booking, unpaid_booking = service_booking(w, me), service_booking(w, me, amount=200)
    assert pay(w, me, "service_order", paid_booking.id).status_code == 200
    actor = service_booking_service.Actor(id=UUID(me["id"]), role="customer", name=me["name"], email=me["email"])
    for booking in (paid_booking, unpaid_booking):
        service_booking_service.cancel_booking(w.db, actor, booking.id, "Cannot make it")

    rows = {r["purchase_id"]: r for r in payments(w, me)["items"]}
    assert len(rows) == 2
    assert rows[str(paid_booking.id)]["status"] in ("cancelled", "refunded", "partially_refunded") and rows[str(paid_booking.id)]["purchase_status"] == "cancelled"
    assert rows[str(unpaid_booking.id)]["record_type"] == "cancelled_purchase"
    assert rows[str(unpaid_booking.id)]["lines"][0]["description"].startswith("Wellness Consultation (SB-")


def test_a_cancelled_training_enrolment(world):  # noqa: F811
    w, me = world, world.people.priya
    paid_order, unpaid_order = training_order(w, me), training_order(w, me, amount="400")
    assert pay(w, me, "training_order", paid_order.id).status_code == 200
    for order in (paid_order, unpaid_order):
        enrolment = w.db.query(TrainingEnrolment).filter(TrainingEnrolment.training_id == order.training_id).one()
        training_service.cancel_training_enrol_service(w.db, order.training_id, enrolment.id, participant_email=me["email"], actor_id=me["id"])

    rows = {r["purchase_id"]: r for r in payments(w, me)["items"]}
    assert len(rows) == 2
    assert (rows[str(paid_order.id)]["status"], rows[str(paid_order.id)]["payment_status"]) == ("cancelled", "succeeded")
    assert rows[str(unpaid_order.id)]["record_type"] == "cancelled_purchase" and rows[str(unpaid_order.id)]["total_amount"] == "400.00"
    assert invoices(w, me)[0]["status"] == "cancelled"


def test_pages_cover_payments_and_cancelled_purchases_without_repeats(world):  # noqa: F811
    w, me = world, world.people.priya
    for n in range(3):
        assert pay(w, me, "cart_order", cart_order(w, me, total=str(100 + n)).id).status_code == 200
        event, reg, _ = event_registration(w, me, title=f"Event {n}")
        cancel_registration(w, me, event, reg)
    seen = []
    for page in (1, 2, 3, 4):
        body = payments(w, me, page=page, page_size=2)
        assert body["total"] == 6
        seen += [r["id"] for r in body["items"]]
    assert len(seen) == 6 == len(set(seen))
    created = [r["created_at"] for r in payments(w, me)["items"]]
    assert created == sorted(created, reverse=True)
